"""A chart into an Excel file that somebody else has made: the line "图表：柱形图，标题：各店销售额" finds its table on the sheets by itself, or is told which (表：一月，区域：A3:D8). Every part that is there
stays as it is, byte for byte; what has to know of the chart gets a few words more: the sheet, its drawing, their relations, the list of types. What cannot be kept so is refused."""
from __future__ import annotations

import contextlib
import json
import logging
import posixpath
import re
from typing import Any
from xml.etree import ElementTree as ET

from . import office, office_charts, office_edit
from .office import column_name
from .office_charts import Chart, Look, Placed
from .office_choice import _found, listed
from .office_make import HEAD, REL, chart_words, esc, holds
from .office_tables import LAST_COLUMN, LAST_ROW, NUMBERS, Area, Cell, Sheet, Table, anchored, corners, meets, named, second_list, table, within
from .office_wish import KINDS, Cannot, Wish, alike, bare_name, begins, wish

log = logging.getLogger(__name__)

DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
_AFTER = {"legacyDrawing", "legacyDrawingHF", "drawingHF", "picture", "oleObjects", "controls", "webPublishItems", "tableParts", "extLst"}  # what stands behind the drawing of a sheet
SCREEN = 760  # pixels: a chart that begins further to the right is out of sight
_REF = re.compile(r"(?:(?:'((?:[^']|'')+)'|([^'!，,、\s]+))\s*[!！])?\s*(\$?[A-Za-z]{1,3}\$?\d{1,7}(?:\s*[:：]\s*\$?[A-Za-z]{1,3}\$?\d{1,7})?|\$?[A-Z]{1,3}\s*列?(?:\s*(?:[:：]|到|至|-)\s*\$?[A-Z]{1,3}\s*列)|\$?[A-Z]{1,3}\s*[:：]\s*\$?[A-Z]{1,3}|[A-Za-z]{1,3}\s*列)")


# ---------- what is asked for ----------

_THEIRS = {theirs: ours for ours, words in {  # what a model may call it that is used to other tools
    "标题": "title charttitle name caption heading", "横轴": "xaxis x category categories labels xcolumn xcol xfield", "纵轴": "yaxis y value values ycolumn ycolumns ycol yfield", "数据": "data column columns datacolumns fields",
    "区域": "datarange range source datasource cells cellrange area ref", "位置": "location position anchor cell place placement", "表": "sheet sheetname worksheet", "单位": "unit units", "系列": "series legend",
    "堆积": "stacked stack", "按行": "byrow byrows", "按列": "bycolumn bycolumns", "全画": "all"}.items() for theirs in words.split()}
_NO_CHART = {"null", "none", "false", "无", "没有", "不要", "不画", "[]", "{}"}
_NEXT = re.compile(r"(?:[；;，,、。]\s*|\s+)(?:\d{1,2}\s*[.)、]\s*)?(?=图表\s*\d{0,2}\s*[:：])")  # two charts in one line


def lines_of(charts: Any) -> list[str]:
    """One line 图表：… for each chart, of whatever a model hands over: a text, a list of them, or {"类型": "柱形图", "标题": …}."""
    out: list[str] = []
    if isinstance(charts, str) and charts.lstrip()[:1] in ("[", "{"):  # a list, handed on as the text of one
        with contextlib.suppress(ValueError, RecursionError):
            charts = json.loads(charts)
    for one in charts if isinstance(charts, (list, tuple)) else [charts]:
        if isinstance(one, dict):
            key = lambda k: re.sub(r"[\s_-]", "", str(k)).lower()
            kind = next((k for k in one if key(k) in ("类型", "种类", "图表", "图表类型", "kind", "type", "charttype", "chart")), None)
            said = lambda v: "、".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
            its = [str(one[kind])] if kind is not None else []
            its += [name if v is True else f"{name}：{said(v)}" for k, v in one.items() if k != kind and v not in (None, "", False, []) for name in [_THEIRS.get(key(k), str(k))]]
            one = "，".join(its)
        first, bare = True, lambda x: re.sub(r"^\s*(?:[-*•]|\d{1,2}[.)、])\s+", "", x).strip().strip("`").strip()
        for x in (y for x in str(one or "").replace("\r\n", "\n").split("\n") for y in _NEXT.split(bare(x))):
            x = re.sub(r"^图表\s*\d{1,2}\s*[:：]", "图表：", bare(x))
            if not x or x.lower() in _NO_CHART:
                continue
            if first or chart_words(x) or begins(x):
                out.append(x if chart_words(x) else f"图表：{x}")
            else:
                out[-1] += f"，{x}"
            first = False
    return out


def _addresses(w: Wish) -> tuple[list[str], list[Area]]:
    """What the line says of cells, taken out of it: (sheets, areas). 数据：B列 stays a column to be drawn; 数据：A1:C5 is the whole table."""
    if w.title and not w.area and _REF.fullmatch(w.title):  # 图表：柱形图，A1:B4
        w.area, w.title = w.title, ""
    sheets, areas = [w.sheet], []
    for x in filter(None, re.split(r"[,，、;；]", w.area)):
        m = _REF.fullmatch(x.strip())
        a = corners(m[3]) if m else None
        if a is None:
            raise Cannot(f"「区域：{w.area}」看不懂。写成 区域：A3:D8 这样，表名写「表：…」。")
        sheets.append((m[1] or m[2] or "").replace("''", "'"))
        areas.append(a)
    return sheets, areas


class _Columns:
    """数据：B列、C列 and 横轴：A2:A5: names of columns that a table does not know, by their letters."""

    def __init__(self, w: Wish):
        self.w, self.sheets, self.at = w, [], {}
        for x in [*w.only, *([w.axis] if w.axis else [])]:
            m = _REF.fullmatch(x.strip()) or (re.fullmatch(r"()()([A-Z]{1,2})", x.strip()))
            if m and (a := corners(m[3])):
                self.at[x] = a
                self.sheets.append((m[1] or m[2] or "").replace("''", "'"))

    def area(self) -> Area | None:
        """Several columns with their rows, in one address: that is the table."""
        whole = [a for x, a in self.at.items() if a[1] < a[3] and a[2] < LAST_ROW and x != self.w.axis]
        return whole[0] if len(whole) == 1 == len(self.w.only) else None

    def cut(self, t: Table) -> Table:
        """Without the rows that the addresses leave out: 数据：B2:B9, of a table that goes on below."""
        head = t.rows[0]
        some = [a for x, a in self.at.items() if a[2] < LAST_ROW and not _found(x, head) and (a[0] < a[2] or a[1] < a[3] and x != self.w.axis)]  # (one cell stands for its column)
        there = lambda r: any(a[0] <= r <= a[2] for a in some)
        rows = [i for i, r in enumerate(t.at) if i and there(r)]
        return t.only(rows or range(1, len(t.rows)), range(len(t.columns)), [r for r in t.hidden if not rows or there(r)])

    def unseen(self, what: str, said: str, a: Area, t: Table) -> None:
        if any(t.sheet.unseen(c) for c in range(max(a[1], t.area[1]), min(a[3], t.area[3]) + 1)):
            raise Cannot(f"「{what}：{said}」这一列是隐藏的，Excel 不画隐藏的格子。请用户先取消隐藏。")

    def named(self, t: Table) -> None:
        """Every address becomes the column of this table; one that a column is really called stays a name."""
        head, only = t.rows[0], []
        flat = [a for x in self.w.only if (a := self.at.get(x)) and a[0] == a[2] and a[1] < a[3]]
        self.w.by = self.w.by or "行" * (0 < len(flat) == len(self.w.only))  # B2:D2、B5:D5: two rows
        for x in self.w.only:
            a = self.at.get(x)
            if a is None or _found(x, head):
                only.append(x)
                continue
            its = [i for i, c in enumerate(t.columns) if a[1] <= c <= a[3]]
            if not its:
                self.unseen("数据", x, a, t)
                raise Cannot(f"「数据：{x}」不在这张表里：表在 {named(t.area)}。")
            only += its
        self.w.only = only
        a = self.at.get(self.w.axis)
        if a is not None and not _found(self.w.axis, head) and a[0] == a[2] and a[1] < a[3]:  # the names of the columns
            if a[0] not in t.head:
                raise Cannot(f"「横轴：{self.w.axis}」不是表头那一行。横轴写一列名字，或者表头：{f'第 {t.head[-1] + 1} 行' if t.head else '这张表没有'}。")
            its = [i for i, c in enumerate(t.columns) if a[1] <= c <= a[3]]
            self.w.axis, self.w.by, self.w.only = "", self.w.by or "行", [*only, *(i for i in its if i not in only)] if not any(isinstance(x, int) for x in only) else only
        elif a is not None and not _found(self.w.axis, head):
            i = next((i for i, c in enumerate(t.columns) if a[1] <= c <= a[3]), None)
            if i is None:
                self.unseen("横轴", self.w.axis, a, t)
                raise Cannot(f"「横轴：{self.w.axis}」不在这张表里：表在 {named(t.area)}。要把它也包进来，写「区域：{named((t.area[0], min(t.area[1], a[1]), t.area[2], max(t.area[3], a[3])))}」。")
            head[i] = head[i] if head[i] and head.count(head[i]) == 1 else f"{column_name(t.columns[i])}列"
            self.w.axis = head[i]


# ---------- the file ----------

_REFERS = re.compile(r"=\s*\+?\s*(?:(?:'((?:[^']|'')+)'|([^'!\s()+*/&<>=,:-]+))!)?\$?([A-Z]{1,3})\$?(\d{1,7})\s*", re.I)
_unknown = lambda x: bool(x.formula) and x.text == x.formula and x.value is None


class _Drawn:
    """What is new on one sheet."""

    def __init__(self, sheet: Sheet, taken: list[Area]):
        self.sheet, self.taken, self.charts = sheet, taken, []


class _File:
    def __init__(self, data: bytes, before: bytes | None = None):
        self.was = before  # the same file before some cells were changed: with that the results of all its formulas went
        self.old: _File | None = None
        self.z, _ = office_edit._opened(data, ("xlsx",))
        names = self.z.namelist()
        self.pack = office._Pack(self.z)
        if b"purl.oclc.org/ooxml" in self.z.read(self.pack.main)[:4000]:
            raise office.Unreadable("是「严格 Open XML」格式，加不了图表。请用户在 Excel 里另存为普通的 .xlsx")
        if any(n.startswith("xl/revisions/") for n in names):
            raise office.Unreadable("是共享工作簿，加不了图表。请用户先在 Excel 里取消共享")
        try:
            self.book = office._Book(self.pack)
        except office.BROKEN as e:
            raise office.Unreadable("文件坏了，改不了") from e
        types = self.pack.xml("[Content_Types].xml")
        self.taken_names = {*self.pack.known, *(office._get(e, "PartName").lstrip("/").lower() for e in (types if types is not None else ()))}  # also those of which only a trace is left
        self.untyped = not any(office._name(e) == "Default" and office._get(e, "Extension").lower() == "rels" for e in (types if types is not None else ()))
        self.sheets: dict[str, Sheet | None] = {}
        self.new: dict[str, _Drawn] = {}
        self.theme = any(kind == "theme" and part in self.pack.names for kind, part in self.pack.rels(self.pack.main).values())
        self.papers = {}  # 打印区域, of each sheet that has one
        for d in office._kids(office._kid(self.book.root, "definedNames"), "definedName"):
            i = office._get(d, "localSheetId")
            if office._get(d, "name") == "_xlnm.Print_Area" and i.isdigit() and int(i) < len(self.book.sheets):
                self.papers[self.book.sheets[int(i)][0]] = [a for x in (d.text or "").split(",") if (a := corners(x.rpartition("!")[2]))]

    def sheet(self, name: str) -> Sheet | None:
        """None for one that is no sheet with cells."""
        if name not in self.sheets:
            part = next(p for n, p, _ in self.book.sheets if n == name)
            try:
                self.sheets[name] = None
                self.sheets[name] = Sheet(self.book, name, part) if part in self.pack.names and "/chartsheets/" not in f"/{part}" and "/macrosheets/" not in f"/{part}" else None
            except (Cannot, office.Unreadable):
                del self.sheets[name]
                raise
            except office.BROKEN as e:
                raise office.Unreadable("文件坏了，改不了") from e
            if (s := self.sheets[name]) is not None:
                self.recall(s)
        return self.sheets[name]

    def recall(self, s: Sheet) -> None:
        """Formulas whose results are not there: =A2 says what A2 says, and all the others still come out as the kind of thing that they were before the change."""
        lost = [(r, c, x) for r, line in s.cells.items() for c, x in line.items() if _unknown(x)]
        if not lost:
            return
        if self.was is not None and self.old is None:
            self.old = _File(self.was)
        old = self.old.sheet(s.name) if self.old else None
        plain = lambda line: {c: (x.text, x.what) for c, x in line.items() if not x.formula}
        same: dict[int, bool] = {}
        for r, c, x in lost:
            own = self.followed(s, x)
            was = old.cells.get(r, {}).get(c) if old is not None else None
            if own is None and was is not None and was.formula == x.formula and not _unknown(was):
                if r not in same:
                    same[r] = plain(s.cells[r]) == plain(old.cells[r])
                if was.what in ("day", "percent") or was.what == "words" and was.text:
                    own = Cell(was.text, was.what, was.value, was.code, x.formula) if was.what != "percent" else Cell(x.text, "percent", None, was.code, x.formula, was.value)
                elif was.what in NUMBERS:
                    own = Cell(x.text, "formula", None, was.code, x.formula, was.value)
                elif same[r]:  # nothing, or an error, as before
                    own = was
            if own is not None:
                s.cells[r][c] = own

    def followed(self, s: Sheet, x: Cell, deep: int = 0) -> Cell | None:
        """=A2 and =一月!B3: the cell that is meant; None for all other formulas."""
        m = _REFERS.fullmatch(x.formula)
        if not m or deep > 5:
            return None
        name = (m[1] or m[2] or s.name).replace("''", "'")
        other = s if name == s.name else self.sheet(name) if any(n == name for n, _, _ in self.book.sheets) else None
        y = other.cells.get(int(m[4]) - 1, {}).get(office.column_number(m[3])) if other is not None else None
        y = self.followed(other, y, deep + 1) if y is not None and _unknown(y) else y
        return Cell(y.text, y.what, y.value, x.code if x.code not in ("", "General") else y.code, x.formula) if y is not None else None

    def which(self, said: str) -> str:
        """The sheet that is meant."""
        names = [n for n, _, _ in self.book.sheets]
        bare = lambda s: re.sub(r"[\s「」“”\"]", "", s).lower()
        if said in names:
            return said
        said = re.sub(r"^(?:工作)?表\s*(?=[「“\"])|[「」“”\"]", "", said).strip()
        some = [n for n in names if bare(n) == bare(said)] or [n for n in names if _speaks_of(n, said) or bare(n) == bare(said).removesuffix("表")]
        if not some and (m := re.fullmatch(r"第?\s*(\d+)\s*[张个]?(?:工作)?表?", said)) and 0 < int(m[1]) <= len(names):
            some = [names[int(m[1]) - 1]]
        if len(some) != 1:
            raise Cannot(f"{'有好几张' if some else '没有叫'}「{said}」的工作表。{'对得上的' if some else '文件里'}有：{listed(some or names, 20)}。")
        return some[0]

    # ---------- which table ----------

    def table(self, w: Wish) -> Table:
        said, areas = _addresses(w)
        columns = _Columns(w)
        said = [*dict.fromkeys(self.which(x) for x in (*said, *columns.sheets) if x)]
        if len(said) > 1:
            raise Cannot(f"一张图只能画一张工作表里的数，这里写了{listed(said)}。先用 cells 把数列到一块（例如 ={said[1]}!B2），再写「区域：…」画那一块；或者分成几张图。")
        areas = areas or ([a] if (a := columns.area()) else [])
        if areas and columns.area():
            w.only = []
        states = {n: state for n, _, state in self.book.sheets}
        names = said or [n for n, state in states.items() if "idden" not in state]
        if said and self.sheet(names[0]) is None:
            raise Cannot(f"「{names[0]}」不是普通的工作表，里面没有格子。")
        sheets, large = [], None
        for n in names:
            try:
                sheets += [s] if (s := self.sheet(n)) is not None else []
            except Cannot as e:
                large = e
        if large and (said or not any(s.tables() for s in sheets)):
            raise large
        if areas:
            sheets = [s for s in sheets if s.filled(_hull(areas))]
            if len(sheets) != 1:
                raise Cannot(f"「区域：{w.area or '、'.join(map(str, w.only))}」" + (f"在几张表里都有内容，写清楚是哪一张：表：{listed([s.name for s in sheets])}。" if sheets else "里没有内容。" + self.listing(names)))
            t = _in_area(sheets[0], areas)
            if t is None:
                raise Cannot(f"「{'、'.join(map(named, areas))}」这块区域里没有数，画不成图。" + self.listing(names))
        else:
            some = [t for s in sheets for t in s.tables()]
            if not some:  # numbers that are kept as words
                for s in sheets:
                    s.loose = True
                some = [t for s in sheets for t in s.tables()]
            t = self.meant(w, columns, some, names)
        t = columns.cut(t)
        columns.named(t)
        return t

    def meant(self, w: Wish, columns: _Columns, some: list[Table], names: list[str]) -> Table:
        """The only table, the only one with a header, or the only one that has what the line names."""
        if not some:
            raise Cannot(("这张工作表" if len(names) == 1 else "这个文件") + "里没有数，画不成图。")
        for better in (lambda t: t.head, lambda t: len(t.columns) > 1 and sum(x is not None and x.what in NUMBERS for r in t.cells[1:] for x in r) > 1):  # (汇率 | 7.1, beside the table)
            some = [t for t in some if better(t)] or some
        cells = [a for a in columns.at.values()]
        only = [x for x in (*w.only, w.axis) if x and x not in columns.at]
        if len(some) > 1 and cells:
            its = [t for t in some if all(any(a[1] <= c <= a[3] for c in t.columns) and a[0] <= t.area[2] and t.area[0] <= a[2] for a in cells)]
            if not its and len(cells) > 1 and len({id(t.sheet) for t in some}) == 1 and all(a[2] < LAST_ROW for a in cells) and (t := _in_area(some[0].sheet, cells)) is not None:
                return t  # the names of one and the numbers of another
            some = its or some
        if len(some) > 1 and only:
            some = [t for t in some if all(_found(x, t.rows[0]) or _found(x, [n for r in t.rows[1:] for n in r[:2]]) for x in only)] or some
        if len(some) > 1 and w.title:
            named_ = [t for t in some if any(alike(bare_name(x), w.title) for x in t.rows[0][1:])]
            some = named_ if len(named_) == 1 else [t for t in some if _speaks_of(w.title, t.sheet.name)] or some
        if len(some) > 1:
            t = some[0]
            how = f"表：{t.sheet.name}" if sum(x.sheet is t.sheet for x in some) == 1 else f"表：{t.sheet.name}，区域：{named(t.area)}" if len({id(x.sheet) for x in some}) > 1 else f"区域：{named(t.area)}"
            raise Cannot(f"有 {len(some)} 块数据，不知道画哪一块：{_list(some)}。在「图表：…」后面写清楚，例如「，{how}」。")
        return some[0]

    def listing(self, names: list[str]) -> str:
        some = [t for n in names if (s := self.sheet(n)) is not None for t in s.tables()]
        return f"有数的有：{_list(some)}。" if some else ""

    # ---------- where it goes ----------

    def stands(self, place: str, s: Sheet) -> tuple[Sheet, str]:
        """On which sheet it goes, that of its table or another, and what is said of the place there: a cell, 右边, 下面, or nothing."""
        bare = lambda x: re.sub(r"^(?:放[在到]?|在|从)|[\s「」“”\"']|(?:工作)?表?(?:[里上中]面?)?$", "", x).lower()
        said = place.replace("！", "!")
        name, _, rest = said.rpartition("!")
        beside = None if name else re.search(r"(?:表?[里中上]?的?(?:表格?|内容|数据|图表?)?的?)?[右下旁]{1,2}[边侧面方角]?$", said)  # 汇总表的下面
        other = [n for n, _, _ in self.book.sheets if bare(n) == bare(name or said) or n == said or beside and beside.start() and bare(n) == bare(said[:beside.start()])]
        if name and not other:
            self.which(name)  # says which there are
        if not name and not other and not re.search(r"[右下旁]|(?<![A-Za-z])\$?[A-Za-z]{1,3}\$?\d{1,7}(?!\d)", said):
            raise Cannot(f"「位置：{place}」看不懂。能写一个格子（H2；别的工作表写 {self.book.sheets[-1][0]}!H2）、表格右边、表格下面，或者不写。")
        if not other or other[0] == s.name:
            return s, rest if other else said
        if (on := self.sheet(other[0])) is None:
            raise Cannot(f"「{other[0]}」不是普通的工作表，放不了图。")
        return on, rest if name else beside[0] if beside else ""

    def drawing(self, s: Sheet) -> str:
        """The part with all that is drawn on this sheet: the one that the sheet itself names. "" when there is none."""
        kind, part = self.pack.rels(s.part).get(s.drawing or "", ("", ""))
        return part if kind == "drawing" and part in self.pack.names else ""

    def drawn(self, s: Sheet) -> _Drawn:
        if s.name not in self.new:
            if s.locked:
                raise Cannot(f"「{s.name}」这张表设了保护，加不了图：请用户先在 Excel 或 WPS 里取消工作表保护。")
            taken = list(s.things)
            root = self.pack.xml(self.drawing(s))
            if root is not None and office._name(root) != "wsDr":
                raise office.Unreadable("里面的图形信息坏了，加不了图表。请用户在 Excel 里打开，另存一份")
            for e in root.iter() if root is not None else ():
                if office._name(e) in ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor") and (a := _reach(s, e)):
                    taken.append(a)
            self.new[s.name] = _Drawn(s, taken)
        return self.new[s.name]

    def add(self, line: str) -> str:
        """One chart; what has become of it, for the model."""
        w = wish(line, True)
        if w is None or not w.kind:
            raise Cannot(f"没看出要画哪种图。写成「图表：柱形图，标题：各店销售额」，能画的有{KINDS}。")
        place, t = w.place, self.table(w)
        s = t.sheet
        w.unit = w.unit or t.unit
        try:
            chart, nothing = office_charts._drawn(t.rows, w, lambda r, c: True, lambda some: _refs(t, some), t)
        except Cannot as e:
            if not t.unseen or "隐藏" in str(e):
                raise
            raise Cannot(f"{e}隐藏的列画不出来：{listed(t.unseen)}。") from None
        chart.notes = [x.replace("能写的有 标题、数据、", "能写的有 标题、表、区域、位置、数据、") for x in chart.notes]
        chart.notes += _said_of(t, chart, nothing)
        look = office_charts.sheet_look(chart, self.theme)
        chart.notes += office_charts.crowded(chart, look)
        s, place = self.stands(place, s) if place else (s, "")
        new = self.drawn(s)
        area = t.area
        if s is not t.sheet:  # beside all that is there
            area = (0, 0, *end) if (end := s.filled((0, 0, LAST_ROW, LAST_COLUMN))) else (0, -2, -2, -2)
        row, column, where = _room(s, new.taken, area, look, place)
        if s is not t.sheet:
            where = where.replace("表格", "原有内容") if area[2] >= 0 else ""
        a = _covers(s, row, column, look)
        new.taken.append(a)
        new.charts.append(Placed(chart, look, column, row, f"，在表「{s.name}」里，{where}从 {column_name(column)}{row + 1} 起"))
        if (paper := self.papers.get(s.name)) and not any(within(a, x) for x in paper):
            chart.notes.append(f"这张表设了打印区域（{'、'.join(map(named, paper))}），图不在里面，打印不出来")
        return f"加了图表{new.charts[-1].where}：{chart.told()}。"

    # ---------- the parts ----------

    def free(self, form: str) -> str:
        """xl/charts/chart{}.xml with the first number that nobody has."""
        name = next(x for i in range(1, 100_000) if (x := form.format(i)).lower() not in self.taken_names and rels_part(x).lower() not in self.taken_names)
        self.taken_names.add(name.lower())
        return name

    def text(self, part: str) -> str:
        try:
            return self.z.read(part).decode("utf-8")
        except UnicodeDecodeError as e:
            raise office.Unreadable("编码少见，改不了") from e

    def written(self) -> dict[str, str]:
        """The parts that are new, and those that say more than before."""
        out: dict[str, str] = {}
        types = []
        folder = posixpath.dirname(self.pack.main)
        for new in self.new.values():
            if not new.charts:
                continue
            s = new.sheet
            part = self.drawing(s)
            old = out.get(part) or self.text(part) if part else ""  # (two sheets may share one)
            if not part:
                part = self.free(posixpath.join(folder, "drawings/drawing{}.xml"))
                types.append((part, DRAWING))
                rid, out[self.pack.real(rels_part(s.part))] = _related(self, s.part, "drawing", part)
                out[s.part] = _with_drawing(self.text(s.part), rid)
            ids, points = [], []
            for p in new.charts:
                name = self.free(posixpath.join(folder, "charts/chart{}.xml"))
                types.append((name, office_charts.TYPE))
                out[name] = office_charts.xml(p.chart, p.look, True, since_1904=self.book.since_1904)
                points.append(name)
            own = self.pack.real(rels_part(part))
            rels = out.get(own)
            for name in points:
                rid, rels = _related(self, part, "chart", name, rels)
                ids.append(rid)
            out[own] = rels
            top = max([1, *(int(x) for x in re.findall(r"<(?:[\w.-]+:)?cNvPr\b[^>]*?\sid\s*=\s*[\"'](\d{1,9})[\"']", old))])
            out[part] = _inside(old, "".join(office_charts.anchor(p, top + i, rid, own=True) for i, (p, rid) in enumerate(zip(new.charts, ids), 1))) if old else office_charts.drawing(new.charts)
        if types:
            listed_ = self.text("[Content_Types].xml")
            prefix = re.search(r"<([\w.-]+:)?Types\b", listed_)[1] or ""
            types += [(n, "application/vnd.openxmlformats-package.relationships+xml") for n in out if self.untyped and n.endswith(".rels") and n not in self.pack.names]
            out["[Content_Types].xml"] = _inside(listed_, "".join(f'<{prefix}Override PartName="/{esc(n)}" ContentType="{t}"/>' for n, t in types))
        for n, x in out.items():
            if n not in {new.sheet.part for new in self.new.values()}:
                ET.fromstring(x)
        return out


def _speaks_of(text: str, name: str) -> bool:
    """Does it speak of this one? Not of 2月 when it says 12月."""
    own, said = (re.sub(r"\s", "", x).lower() for x in (name, text))
    return bool(own) and bool(re.search((r"(?<![\d十])" if re.match(r"[\d一二三四五六七八九十]", own) else "") + re.escape(own) + (r"(?!\d)" if own[-1].isdigit() else ""), said))


def _list(some: list[Table]) -> str:
    return "；".join(f"表「{t.sheet.name}」{t.said()}" for t in some[:8]) + (f"；还有 {len(some) - 8} 块" if len(some) > 8 else "")


def _hull(areas: list[Area]) -> Area:
    return min(a[0] for a in areas), min(a[1] for a in areas), max(a[2] for a in areas), max(a[3] for a in areas)


def _in_area(s: Sheet, areas: list[Area]) -> Table | None:
    """The table in these cells: a part of one that is there keeps its header and the names of its rows, even when they are not named."""
    whole = _hull(areas)
    end = s.filled(whole)
    whole = whole[0], whole[1], min(whole[2], end[0]), min(whole[3], end[1])
    if whole[0] == whole[2] and whole[1] == whole[3]:  # one cell of it is all that is said
        return next((t for t in s.tables() if within(whole, t.area)), None)
    inside = lambda r, c: any(a[0] <= r <= a[2] and a[1] <= c <= a[3] for a in areas)
    level = len(areas) > 1 and len({(a[0], min(a[2], whole[2])) for a in areas}) == 1  # names here and numbers further on, in the same rows
    for t in [*s.tables(), *([t] if level and (t := table(s, whole)) is not None else [])]:
        if t.head and within((max(whole[0], t.area[0]), *whole[1:]), t.area):
            rows = [i for i, r in enumerate(t.at) if i and any(a[0] <= r <= a[2] for a in areas)]
            columns = [i for i, c in enumerate(t.columns) if any(a[1] <= c <= a[3] for a in areas)]
            if not rows or not columns:
                break
            worded = lambda i: any((x := t.cells[r][i]) is not None and x.what in ("words", "day") for r in rows)
            if not any(map(worded, columns)):
                columns = [*(i for i in range(columns[0]) if worded(i)), *columns]
            return t.only(rows, columns, [r for r in t.hidden if any(a[0] <= r <= a[2] for a in areas)])
    if len(areas) > 1:
        raise Cannot(f"这几块区域（{'、'.join(map(named, areas))}）拼不成一张表。写连着的一块，例如「区域：{named(whole)}」，要画哪几列另写「数据：C列」。")
    t = table(s, whole)
    if t is not None and (cut := second_list(t)) is not None:
        left, right = named((*whole[:3], cut - 1)), named((whole[0], cut, *whole[2:]))
        raise Cannot(f"{named(whole)} 里并排着两块（{left} 和 {right}），各有各的名字，画在一起会对错人。一张图画一块，分别写「区域：{left}」「区域：{right}」。")
    return t


def _refs(t: Table, some: list[tuple[int, int]]) -> str:
    """The cells of a chart, as Excel names them. Rows that are hidden now, by a filter, belong to it: the chart goes with the filter. Not the details that are folded away under their sum."""
    if any(r == 0 and t.names_at[c] is None for r, c in some):
        return ""
    at = [t.names_at[c] if r == 0 else (t.at[r], t.columns[c]) for r, c in some]
    s = t.sheet
    hidden = {*t.hidden} - s.folded
    if len(some) == len(t.rows) - 1 > 1 and hidden and all(r for r, _ in some):  # all its rows: those at the ends as well
        c = at[0][1]
        at = [*((r, c) for r in t.hidden if r in hidden and r < at[0][0]), *at, *((r, c) for r in t.hidden if r in hidden and r > at[-1][0])]
    if len({r for r, _ in at}) == 1:
        hidden = {c for c in range(t.columns[0], t.columns[-1]) if s.unseen(c)} - s.folded_columns
    said = office_charts._cells(s.name, at, hidden)
    if len(said) > 6000:
        raise Cannot("要画的格子分得太散了，Excel 放不下。写「区域：…」画连着的一块，或者先做一张汇总表。")
    return said


def _said_of(t: Table, chart: Chart, nothing: dict[tuple[int, int], None]) -> list[str]:
    """What the user should know of the cells that it is made of."""
    out, s = [], t.sheet
    if nothing:
        at = [t.where(r, c) for r, c in nothing]
        words = "、".join(dict.fromkeys(f"「{t.rows[r][c]}」" if t.rows[r][c] else "空的" for r, c in nothing))
        if chart.kind == "折线图":
            raise Cannot(f"{listed(at, 8)} 里是{words}，不是数，Excel 会画成 0，折线会掉到底。换成柱形图；或者同一次里用 cells 清空这些格子（{json.dumps(dict.fromkeys(at[:8], ''), ensure_ascii=False)}），那里就空着。")
        out.append(f"{listed(at, 8)} 里是{words}，不是数，Excel 会当成 0")
    folded = len({*t.hidden} & s.folded)
    if folded:
        out.append(f"折叠起来的 {folded} 行明细没有画")
    if len(t.hidden) > folded:
        out.append(f"有 {len(t.hidden) - folded} 行现在是隐藏的，没有画；取消隐藏或筛选后，图里就有")
    if t.rest:
        out.append(f"隔着空行的{'、'.join(t.rest)}没有算进来")
    if not t.head and len(chart.series) > 1:
        out.append("这张表没有表头，图例里只有「系列1」「系列2」：先用 cells 在上面写一行名字更清楚")
    if t.unseen:
        out.append(f"隐藏的列没有画：{listed(t.unseen)}")
    if any(meets(t.area, a) for a in s.pivots):
        out.append("数来自透视表：透视表变大、变小以后，图的范围不会跟着变")
    return out


# ---------- room on the sheet ----------

def _pixels(s: Sheet, column: int) -> int:
    wide = s.width(column)
    return 64 if wide == 8.43 else round(wide * 7)  # (what the file says has the edge of the cell in it)


def _covers(s: Sheet, row: int, column: int, look: Look) -> Area:
    """The cells below a chart whose upper left corner is there: rather one too many."""
    across, down, c, r = look.across * 96, look.down * 72, column, row
    while across > _pixels(s, c) and c < LAST_COLUMN:
        across -= _pixels(s, c)
        c += 1
    while down > s.height(r) and r < LAST_ROW:
        down -= s.height(r)
        r += 1
    return row, column, r, c


def _reach(s: Sheet, e: ET.Element) -> Area | None:
    """Which cells a picture or a chart lies over."""
    if a := anchored(e):
        return a
    size, at, start = office._kid(e, "ext"), office._kid(e, "from"), office._kid(e, "pos")
    number = lambda x, name: int(v) if (v := office._get(x, name)).lstrip("-").isdigit() else 0
    row = column = 0
    if at is not None:
        row, column = (int(x.text) if (x := office._kid(at, n)) is not None and (x.text or "").isdigit() else 0 for n in ("row", "col"))
    elif start is None:
        return None
    if size is None:
        return row, column, row, column
    right, down = number(start, "x") + number(size, "cx"), number(start, "y") + number(size, "cy")
    whole = _covers(s, row, column, Look((), "", "", "", "", 0, right / 914400, down / 914400))
    return whole


def _room(s: Sheet, taken: list[Area], t: Area, look: Look, place: str) -> tuple[int, int, str]:
    """(row, column, in words): beside the table with a column between, or below it when there it would be out of sight; never over anything, never where nobody sees it."""
    ends = lambda over: over[2] >= LAST_ROW or over[3] >= LAST_COLUMN  # also when all that comes then is hidden
    m = re.search(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})", place)
    if m and (a := corners(m[0])):
        over = _covers(s, a[0], a[1], look)
        if ends(over) or s.filled(over) or any(meets(over, x) for x in taken):
            row, column, where = _room(s, taken, t, look, "")
            raise Cannot((f"图放在 {m[0].upper()} 放不下，那里靠着表的尽头，或者都是隐藏的。" if ends(over) else f"图放在 {m[0].upper()} 会盖住 {named(over)} 里已有的内容。")
                         + f"换个位置，或者不写位置：会放在{where}{column_name(column)}{row + 1}。")
        return a[0], a[1], ""

    def below() -> tuple[int, int, str] | None:
        row, column = t[2] + 2, next((c for c in range(t[1], t[3]) if not s.unseen(c)), t[1])
        while True:
            row = next((r for r in range(row, min(row + 5000, LAST_ROW)) if s.height(r)), LAST_ROW)
            over = _covers(s, row, column, look)
            if ends(over):
                return None
            end = s.filled(over)
            hits = [x[2] for x in taken if meets(x, over)] + ([end[0]] if end else [])
            if not hits:
                return row, column, "表格下面，"
            row = max(hits) + 2

    def right() -> tuple[int, int, str] | None:
        row, column = t[0], t[3] + 2
        while True:
            column = next((c for c in range(column, LAST_COLUMN) if not s.unseen(c)), LAST_COLUMN)
            over = _covers(s, row, column, look)
            if ends(over):
                return None
            if end := s.filled(over):
                row, column = t[0], end[1] + 2
            elif hits := [x[2] for x in taken if meets(x, over)]:
                row = max(hits) + 2  # under the chart that stands there
            else:
                return row, column, "表格右边，"
    beside = None if "下" in place else right()
    far = beside is not None and not re.search(r"右|旁", place) and sum(_pixels(s, c) for c in range(beside[1])) > SCREEN and t[2] - t[0] <= 40
    best = (below() or beside) if far else beside or below() or right()
    if best is None:
        raise Cannot(f"「{s.name}」这张表里没有空地方放图：右边和下面不是满的，就是隐藏的。请用户腾出一块地方，或者取消隐藏。")
    return best


# ---------- a few words more in a part ----------

rels_part = lambda part: posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")


def _inside(xml: str, more: str) -> str:
    """The part with this at its end, inside the element that holds it all. In ASCII: it may say that it is written in something else than UTF-8."""
    more, rest = more.encode("ascii", "xmlcharrefreplace").decode(), r"(?=(?:\s|<!--(?:(?!-->).)*-->|<\?(?:(?!\?>).)*\?>)*\Z)"
    if m := re.search(r"</[\w:.-]+\s*>" + rest, xml, re.S):
        return xml[:m.start()] + more + xml[m.start():]
    m = re.search(r"<([\w:.-]+)(?:\s[^<>]*)?(/>)" + rest, xml, re.S)
    if m is None:
        raise office.Unreadable("文件坏了，改不了")
    return f"{xml[:m.start(2)]}>{more}</{m[1]}>{xml[m.end():]}"


def _related(f: _File, part: str, kind: str, target: str, so_far: str | None = None) -> tuple[str, str]:
    """(the id of a new relation of this part, all its relations)"""
    name = f.pack.real(rels_part(part))
    text = so_far if so_far is not None else f.text(name) if name in f.pack.names else HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>'
    used = {x.lower() for x in re.findall(r"\sId\s*=\s*[\"']([^\"']*)", text)}
    rid = next(x for i in range(1, 100_000) if (x := f"rId{i}").lower() not in used)
    prefix = re.search(r"<([\w.-]+:)?Relationships\b", text)[1] or ""
    path = posixpath.relpath(target, posixpath.dirname(part))
    return rid, _inside(text, f'<{prefix}Relationship Id="{rid}" Type="{REL}/{kind}" Target="{esc(path)}"/>')


_CELLS_END = re.compile(r"</(?:([\w.-]+):)?sheetData\s*>|<(?:([\w.-]+):)?sheetData(?:\s[^<>]*)?/>")


def _with_drawing(xml: str, rid: str) -> str:
    """The sheet, which had no drawing, with one at the place that the standard gives it."""
    m = _CELLS_END.search(xml)
    if m is None:
        raise office.Unreadable("工作表的结构认不出来，加不了图表")
    rest = xml[m.end():]
    tree = office_edit._tree("<x>" + rest).kids[0]
    if any(k.name == "drawing" for k in tree.kids):  # it points to nothing: a second one would not do
        raise office.Unreadable("里面的图形信息坏了，加不了图表。请用户在 Excel 里打开，另存一份")
    at = next((k.start for k in tree.kids if k.name in _AFTER or k.name == "AlternateContent" and any(any(True for _ in k.all(x)) for x in ("oleObjects", "controls", "legacyDrawing"))), tree.close) - len("<x>")
    prefix = m[1] or m[2]
    return xml[:m.end() + at] + f'<{prefix + ":" if prefix else ""}drawing xmlns:r="{REL}" r:id="{rid}"/>' + xml[m.end() + at:]


def charts_into(data: bytes, charts: Any, before: bytes | None = None) -> tuple[bytes, list[str]]:
    """The workbook with these charts in it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed. before: what it was before its cells were changed."""
    lines = lines_of(charts)
    if not lines:
        raise Cannot("要画什么图？写一行「图表：柱形图，标题：各店销售额」。")
    try:
        f = _File(data, before)
        with f.z:
            notes = []
            for line in lines:
                try:
                    notes.append(f.add(line))
                except Cannot as e:
                    raise Cannot(f"「{line.strip()}」：{e}") from None
            return office_edit.rezipped(data, f.written()), notes
    except (Cannot, office.Unreadable):
        raise
    except (*office.BROKEN, LookupError, AttributeError, TypeError, RecursionError) as e:
        log.info("no chart into this file", exc_info=True)
        raise office.Unreadable("文件坏了，改不了") from e
