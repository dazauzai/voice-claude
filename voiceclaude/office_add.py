"""A chart into an Excel file that somebody else has made: the line "图表：柱形图，标题：各店销售额" finds its table on the sheets by itself, or is told which (office_source.py). Every part that is there
stays as it is, byte for byte; what has to know of the chart gets a few words more: the sheet, its drawing, their relations, the list of types. What cannot be kept so is refused."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import posixpath
import re
from typing import Any, Iterable
from xml.etree import ElementTree as ET

from . import office, office_charts, office_edit
from .office import column_name
from .office_charts import Chart, Look, Placed
from .office_choice import listed
from .office_make import HEAD, REL, chart_words, esc, holds
from .office_order import about, apart, of_dict
from .office_source import Source
from .office_tables import LAST_COLUMN, LAST_ROW, Area, Sheet, Table, anchored, corners, meets, named, table, within
from .office_wish import KINDS, Cannot, begins, wish

log = logging.getLogger(__name__)

DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
_AFTER = {"legacyDrawing", "legacyDrawingHF", "drawingHF", "picture", "oleObjects", "controls", "webPublishItems", "tableParts", "extLst"}  # what stands behind the drawing of a sheet
SCREEN = 760  # pixels: a chart that begins further to the right is out of sight


# ---------- what is asked for ----------

_THEIRS = {theirs: ours for ours, words in {  # what a model may call it that is used to other tools
    "标题": "title charttitle name caption heading", "横轴": "xaxis x category categories labels xcolumn xcol xfield", "纵轴": "yaxis y value values ycolumn ycolumns ycol yfield", "数据": "data column columns datacolumns fields",
    "区域": "datarange range source datasource cells cellrange area ref", "位置": "location position anchor cell place placement", "表": "sheet sheetname worksheet table tableindex tablenumber", "单位": "unit units", "系列": "series legend",
    "柱子": "bar bars columnseries barseries leftaxis primaryaxis y1 y1axis", "折线": "line lines lineseries", "右轴": "rightaxis secondaryaxis secondary y2 y2axis secondaryyaxis", "标签": "labelcolumn pointlabels textcolumn",
    "趋势线": "trendline trend regression", "堆积": "stacked stack", "按行": "byrow byrows", "按列": "bycolumn bycolumns", "全画": "all"}.items() for theirs in words.split()}
_NO_CHART = {"null", "none", "false", "无", "没有", "不要", "不画", "[]", "{}"}
_NEXT = re.compile(r"(?:[；;，,、。]\s*|\s+)(?:\d{1,2}\s*[.)、]\s*)?(?=图表\s*\d{0,2}\s*[:：])")  # two charts in one line


def _is_both(line: str) -> bool:
    with contextlib.suppress(Cannot):
        return "＋" in ((w := wish(line)) and w.kind or "")
    return False


def lines_of(charts: Any) -> list[str]:
    """One line 图表：… for each chart, of whatever a model hands over: a text, a list of them, or {"类型": "柱形图", "标题": …}. What is to become of one that is there stays 改图：… or 删图：…"""
    out: list[str] = []
    if isinstance(charts, str) and charts.lstrip()[:1] in ("[", "{"):  # a list, handed on as the text of one
        with contextlib.suppress(ValueError, RecursionError):
            charts = json.loads(charts)
    for one in charts if isinstance(charts, (list, tuple)) else [charts]:
        if isinstance(one, dict):
            to, one = of_dict(one) or ("", one)
            key = lambda k: re.sub(r"[\s_-]", "", str(k)).lower()
            kind = next((k for k in one if key(k) in ("类型", "种类", "图表", "图表类型", "kind", "type", "charttype", "chart")), None)
            said = lambda v: "、".join(map(str, v)) if isinstance(v, (list, tuple)) else str(v)
            its = [to] * bool(to) + ([f"{'类型：' * bool(to)}{one[kind]}"] if kind is not None and one[kind] else [])
            along = lambda k: key(k) not in ("labels", "categories", "category") and _THEIRS.get(key(k), str(k)) == "横轴"  # {"x": "广告费", "labels": "城市"}: names of points
            its += [name if v is True else f"{name}：{said(v)}" for k, v in one.items() if k != kind and v not in (None, "", False, []) for name in ["标签" if key(k) == "labels" and any(map(along, one)) else _THEIRS.get(key(k), str(k))]]
            one = "，".join(its)
        first, bare = True, lambda x: re.sub(r"^\s*(?:[-*•]|\d{1,2}[.)、])\s+", "", x).strip().strip("`").strip()
        for x in (z for x in re.sub(r"[^\S\n]{2,}", " ", str(one or "").replace("\r\n", "\n")).split("\n") for y in _NEXT.split(bare(x)) for z in apart(y)):  # (many spaces in a row took it long)
            x = re.sub(r"^图表\s*\d{1,2}\s*[:：]", "图表：", bare(x))
            if not x or x.lower() in _NO_CHART:
                continue
            if about(x):
                out.append(x)
            elif first or chart_words(x) or begins(x) and not (re.match(r"(?:柱[形状]图?|折线图?|曲线图?)\s?[:：]", x) and _is_both(out[-1])):  # 组合图, and 柱形图：销售额 under it
                out.append(x if chart_words(x) else f"图表：{x}")
            else:
                out[-1] += f"，{x}"
            first = False
    return out


# ---------- the file ----------

class Parts:
    """The parts of a file that is there (self.z, self.pack), for one who puts more of them into it."""

    def counted(self) -> None:
        types = self.pack.xml("[Content_Types].xml")
        its = [*types] if types is not None else []
        self.taken_names = {*self.pack.known, *(office._get(e, "PartName").lstrip("/").lower() for e in its)}  # also those of which only a trace is left
        self.known_types = {office._get(e, "Extension").lower(): office._get(e, "ContentType") for e in its if office._name(e) == "Default"}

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

    def related(self, part: str, kind: str, target: str, so_far: str | None = None) -> tuple[str, str]:
        """(the id of a new relation of this part, all its relations)"""
        name = self.pack.real(rels_part(part))
        text = so_far if so_far is not None else self.text(name) if name in self.pack.names else HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>'
        used = {x.lower() for x in re.findall(r"\sId\s*=\s*[\"']([^\"']*)", text)}
        rid = next(x for i in range(1, 100_000) if (x := f"rId{i}").lower() not in used)
        prefix = re.search(r"<([\w.-]+:)?Relationships\b", text)[1] or ""
        path = posixpath.relpath(target, posixpath.dirname(part))
        return rid, inside(text, f'<{prefix}Relationship Id="{rid}" Type="{REL}/{kind}" Target="{esc(path)}"/>')

    def typed(self, types: list[tuple[str, str]], new: Iterable[str]) -> str:
        """The list of types with these parts in it. new: all parts that are written."""
        listed_ = self.text("[Content_Types].xml")
        prefix = re.search(r"<([\w.-]+:)?Types\b", listed_)[1] or ""
        types = types + [(n, "application/vnd.openxmlformats-package.relationships+xml") for n in new if "rels" not in self.known_types and n.endswith(".rels") and n not in self.pack.names]
        return inside(listed_, "".join(f'<{prefix}Override PartName="/{esc(n)}" ContentType="{t}"/>' for n, t in types))


class _Drawn:
    """What is new on one sheet."""

    def __init__(self, sheet: Sheet, taken: list[Area]):
        self.sheet, self.taken, self.charts = sheet, taken, []


class _File(Source, Parts):
    broken = "文件坏了，改不了"
    apart = "先用 cells 把数列到一块（例如 ={}!B2），再写「区域：…」画那一块；或者分成几张图"

    def __init__(self, data: bytes, before: bytes | None = None):
        super().__init__(office_edit._opened(data, ("xlsx",))[0])
        self.was, names = before, self.z.namelist()
        if b"purl.oclc.org/ooxml" in self.z.read(self.pack.main)[:4000]:
            raise office.Unreadable("是「严格 Open XML」格式，加不了图表。请用户在 Excel 里另存为普通的 .xlsx")
        if any(n.startswith("xl/revisions/") for n in names):
            raise office.Unreadable("是共享工作簿，加不了图表。请用户先在 Excel 里取消共享")
        self.opened()
        self.name = ""
        self.counted()
        self.new: dict[str, _Drawn] = {}
        self.theme = any(kind == "theme" and part in self.pack.names for kind, part in self.pack.rels(self.pack.main).values())
        self.papers = {}  # 打印区域, of each sheet that has one
        for d in office._kids(office._kid(self.book.root, "definedNames"), "definedName"):
            i = office._get(d, "localSheetId")
            if office._get(d, "name") == "_xlnm.Print_Area" and i.isdigit() and int(i) < len(self.book.sheets):
                self.papers[self.book.sheets[int(i)][0]] = [a for x in (d.text or "").split(",") if (a := corners(x.rpartition("!")[2]))]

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
        if w.file and not w.remark and not _itself(w.file, self.name):
            raise Cannot(f"加在 Excel 里的图只能画这份文件自己的表，不能从「{w.file}」取数。先用 cells 把数写到这份文件里，再画。")
        w.by_its_table() if w.remark else setattr(w, "file", "")
        place, t = w.place, self.table(w)
        s = t.sheet
        w.near = t.unit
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
                rid, out[self.pack.real(rels_part(s.part))] = self.related(s.part, "drawing", part)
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
                rid, rels = self.related(part, "chart", name, rels)
                ids.append(rid)
            out[own] = rels
            top = max([1, *(int(x) for x in re.findall(r"<(?:[\w.-]+:)?cNvPr\b[^>]*?\sid\s*=\s*[\"'](\d{1,9})[\"']", old))])
            out[part] = inside(old, "".join(office_charts.anchor(p, top + i, rid, own=True) for i, (p, rid) in enumerate(zip(new.charts, ids), 1))) if old else office_charts.drawing(new.charts)
        if types:
            out["[Content_Types].xml"] = self.typed(types, out)
        for n, x in out.items():
            if n not in {new.sheet.part for new in self.new.values()}:
                ET.fromstring(x)
        return out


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
        if chart.kind == "折线图" or chart.along or any(s.line and s.empty for s in chart.series):
            raise Cannot(f"{listed(at, 8)} 里是{words}，不是数，Excel 会画成 0，{'点' if chart.along else '折线'}会掉到底。{'' if chart.along else '换成柱形图；或者'}同一次里用 cells 清空这些格子（{json.dumps(dict.fromkeys(at[:8], ''), ensure_ascii=False)}），那里就空着。")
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


def inside(xml: str, more: str) -> str:
    """The part with this at its end, inside the element that holds it all. In ASCII: it may say that it is written in something else than UTF-8."""
    more, rest = more.encode("ascii", "xmlcharrefreplace").decode(), r"(?=(?:\s|<!--(?:(?!-->).)*-->|<\?(?:(?!\?>).)*\?>)*\Z)"
    if m := re.search(r"</[\w:.-]+\s*>" + rest, xml, re.S):
        return xml[:m.start()] + more + xml[m.start():]
    m = re.search(r"<([\w:.-]+)(?:\s[^<>]*)?(/>)" + rest, xml, re.S)
    if m is None:
        raise office.Unreadable("文件坏了，改不了")
    return f"{xml[:m.start(2)]}>{more}</{m[1]}>{xml[m.end():]}"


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


def _itself(said: str, path: str) -> bool:
    """Is it this file that the line names, with its folder or without, with its ending or without? 去年/销售.xlsx is another one than 销售.xlsx."""
    a, b = ([x for x in re.split(r"[\\/]+", s.lower()) if x not in ("", ".")] for s in (os.path.expandvars(os.path.expanduser(said)), path))
    return bool(a and b) and a[:-1] == b[max(0, len(b) - len(a)):-1] and a[-1] in (b[-1], b[-1].rpartition(".")[0])


def charts_into(data: bytes, charts: Any, before: bytes | None = None, name: str = "") -> tuple[bytes, list[str]]:
    """The workbook with these charts in it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed. before: what it was before its cells were changed.
    name: where the file lies."""
    lines, told = lines_of(charts), []
    if not lines:
        raise Cannot("要画什么图？写一行「图表：柱形图，标题：各店销售额」。")
    if there := [x for x in lines if about(x)]:
        from . import office_change
        data, told = office_change.changed(data, [(x, None) for x in there], before=before, name=name, more=before is not None or len(there) < len(lines))
        lines = [x for x in lines if x not in there]
        if not lines:
            return data, told
    try:
        f = _File(data, before)
        f.name = name
        with f.z:
            notes = []
            for line in lines:
                try:
                    notes.append(f.add(line))
                except Cannot as e:
                    raise Cannot(f"「{line.strip()}」：{e}") from None
            return office_edit.rezipped(data, f.written()), told + notes
    except (Cannot, office.Unreadable):
        raise
    except (*office.BROKEN, LookupError, AttributeError, TypeError, RecursionError) as e:
        log.info("no chart into this file", exc_info=True)
        raise office.Unreadable("文件坏了，改不了") from e
