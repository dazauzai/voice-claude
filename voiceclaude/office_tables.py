"""The tables on a sheet that somebody else has made, for a chart of one of them (office_add.py): where each begins and ends, which of its rows are the header, what every cell holds. The title
over it, a line with the unit, what is remarked below it and hidden columns are none of it; a name that stands over several columns goes with each of them."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Iterator
from xml.etree import ElementTree as ET

from . import office
from .office import column_name
from .office_choice import _LIKE as _NUMBERED
from .office_choice import _SUM, _SUMS, CLOCK, NOTHING, REMARK, is_time
from .office_wish import Cannot, bare_name, is_unit, unit_line, with_unit

Area = tuple[int, int, int, int]  # first row, first column, last row, last column, all counted from 0
NUMBERS = ("number", "percent", "formula")
_LIKE = re.compile(r"[-+¥￥$]?\s?\d[\d,]*(?:\.\d+)?\s?[%％]?")  # 1,200 kept as words
_MEANT = re.compile(r"约?\s?[-+¥￥$]?\s?\d[\d,]*(?:\.\d+)?\s?\D{0,3}")  # 1200元
_NAMED = re.compile(r"[年月日季周号级班岁龄时点度期轮次第]|序|名|编|码|id|no", re.I)  # the header of numbers that say which row it is
_CORNER = re.compile(r"(?:\w{0,4}(?:名称|名字|姓名|类别|类型|分类|编号|序号|代码|日期|月份|年份|年度|季度|时间)|[门分商]?店[铺名]?|班级|年级|项目|科目|款[式号]|部门|科室|产品|品名|商品|品类|品牌|地区|区域|城市|省份|星期|周次|尺码|规格|型号|渠道|平台|客户|供应商|车间"
                     r"|产线|线路|站点|岗位|职务|人员|员工|老师|教师|学生|指标|内容|事项|行标签|机台|楼层|组别|[月年日周人省市区县组班])(?:\s*[/／\\].+)?")  # what stands over the names of the rows
_NONE_YET = re.compile(r"[（(]\s*[-−]?\d[\d,]*(?:\.\d+)?\s*%?\s*[)）]|(?:未|已|暂|停|无|没|缺|待|不|休|请|关|闭|装修|筹|放假|免|新开|新店|刚).{0,6}|\*+|\.{2,}|…+|[xX×?？]+")  # in the place of a number: 停业, 未开业, (350)
_DAYS = re.compile(r"(?:[1-9]|1[0-2])\.(?:[1-9]|[12]\d|3[01])")  # 6.1, 6.15
_AND_ONE = re.compile(r"=(?:\s*\$?[A-Z]{1,3}\$?\d+\s*\+\s*\d{1,2})?")  # 2025, worked out of the 2024 beside it
_PIVOT = re.compile(r"^(?:求和|计数|数值计数|平均值|最大值|最小值|乘积|(?:总体)?(?:标准偏差|方差))项\s*[:：]")  # the names of a pivot table: 求和项:销售额
MOST_CELLS = 400_000
LAST_ROW, LAST_COLUMN = 1_048_575, 16_383


@dataclass(slots=True)
class Cell:
    text: str  # nearly as it is shown
    what: str  # as office_make.holds says it: number, percent, day, formula (nobody knows here what comes out), words; and wrong: #DIV/0!
    value: float | None = None
    code: str = ""  # how its number is written
    formula: str = ""  # =SUM(B2:B5); only "=" when the file keeps it with another cell
    was: float | None = None  # what the formula came out as before something in the file was changed

    def counts(self, loose: bool) -> bool:
        """Is it a number, or one that is kept as words? loose: also one with its unit."""
        return self.what in NUMBERS or loose and self.what in ("words", "day") and bool(CLOCK.fullmatch(self.text)) or self.what == "words" and bool(_MEANT.fullmatch(self.text) and not is_time(self.text) if loose else _LIKE.fullmatch(self.text))


def _shown(v: float, code: str) -> str:
    """A number as its cell shows it, as far as a chart has to know: its places after the point, its commas, its sign of money."""
    first = code.split(";")[0]
    digits = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.', "", first)
    percent, after = "%" in digits, re.search(r"\.([0#?]+)", digits)
    if its := office._scaled(code):  # 123.5, or 123.5万, for 1234567
        said = "".join(a or b for a, b in re.findall(r'"([^"]*)"|([十百千万亿元])', re.sub(r'"\."', "", first)))
        return f"{v / its[0]:{',' if re.search(r'[0#?],[0#?]', digits) else ''}.{its[1]}f}" + (said if re.fullmatch(r"[十百千万亿]{1,2}元?|[KkMm]", said) else "")
    if not re.search(r"[0#?]", digits) or re.search(r"[eE/]", digits):  # General, 1.2E+05, 1/2
        return (f"{v:.10g}" if not v or 1e-4 < abs(v) < 1e10 else f"{v:.10f}".rstrip("0").rstrip(".")) + "%" * percent
    commas, places = "," if re.search(r"[0#?],[0#?]", digits) else "", len(after[1]) if after else 0
    text = f"{v * (100 if percent else 1):{commas}.{places}f}"
    if after and "#" in after[1]:
        whole, _, rest = text.partition(".")
        least = after[1].count("0")
        text = f"{whole}.{rest[:least]}{rest[least:].rstrip('0')}".rstrip(".")
    money = re.sub(r"\[\$([^\]-]*)[^\]]*\]", r"\1", first)
    return next(("¥" if x in "¥￥" else x for x in "¥￥$€£" if x in money), "") + text + "%" * percent


def _split(s: str, at: str) -> list[str]:
    """Parted at this sign, wherever it stands in no brackets and no quotes."""
    out, deep, quoted, begin = [], 0, False, 0
    for i, x in enumerate(s):
        if x == '"':
            quoted = not quoted
        elif not quoted:
            deep += (x in "({") - (x in ")}")
            if x == at and not deep:
                out.append(s[begin:i])
                begin = i + 1
    return [*out, s[begin:]]


_WORDED = {"TEXT", "CONCAT", "CONCATENATE", "TEXTJOIN", "LEFT", "RIGHT", "MID", "UPPER", "LOWER", "PROPER", "TRIM", "CLEAN", "SUBSTITUTE", "REPLACE", "REPT", "NUMBERSTRING", "DATESTRING"}


def _speaks(x: str) -> bool | None:
    """Does this piece of a formula come out as words: B2&"月", IF(B2>=60,"达标","未达标")? None: as nothing, ""."""
    x = x.strip()
    if m := re.fullmatch(r'"((?:[^"]|"")*)"', x):
        said = m[1].strip()
        return None if not said or NOTHING.fullmatch(said) else not _NUMBERED.fullmatch(said)
    if len(_split(x, "&")) > 1:
        return True
    m = re.fullmatch(r"(?:_xlfn\.)?([A-Z]+)\((.*)\)", x, re.I | re.S)
    if not m or m[1].upper() in _WORDED:
        return bool(m)
    args = _split(m[2], ",")
    its = {"IF": args[1:], "IFS": args[1::2], "SWITCH": [*args[2::2], *args[-1:]], "CHOOSE": args[1:], "IFERROR": args[:1], "IFNA": args[:1]}.get(m[1].upper(), [])
    some = [s for a in its if (s := _speaks(a)) is not None]
    return bool(some) and all(some)


def _unworked(formula: str, how: str, code: str) -> Cell:
    """A formula with no result kept beside it: what kind of thing comes out, as far as that can be told."""
    return Cell(formula, "day" if how == "date" else "percent" if how.endswith("percent") else "words" if _speaks(formula[1:]) else "formula", None, code, formula)


def _cell(book: office._Book, c: ET.Element) -> Cell | None:
    """What it holds; None when that is nothing."""
    kind, v, f, style = office._get(c, "t", "n"), book.result(c), office._kid(c, "f"), office._get(c, "s", "0")
    formula = "=" + (f.text or "").strip() if f is not None else ""
    how, code = (book.formats[int(style)], book.codes[int(style)]) if style.isdigit() and int(style) < len(book.formats) else ("", "")
    if kind == "n":
        raw = (v.text or "").strip() if v is not None else ""
        if not raw:
            return _unworked(formula, how, code) if formula else None
        try:
            n = float(raw)
        except ValueError:
            return Cell(raw, "words", formula=formula)
        if how == "date":
            return Cell(office._day(n, book.since_1904, code), "day", n, code, formula)
        return Cell(office._span(n, how[5:]) if how.startswith("span") else _shown(n, code), "percent" if how.endswith("percent") else "number", n, code, formula)
    if v is None and formula:
        return _unworked(formula, how, code)
    text = " ".join(book.value(c).split()) if v is None or v.text else ""  # =IF(A2="","",…) comes out as nothing
    return Cell(text, "wrong" if kind == "e" else "words", code=code, formula=formula) if text or formula else None


def corners(ref: str) -> Area | None:
    """B2:D9 -> (1, 1, 8, 3); B:D and B列 are open below; None for what is no area."""
    s = re.sub(r"\s*(?:[:：]|到|至|[-~—–](?=\s*\$?[A-Za-z]))\s*", ":", ref.strip().replace("$", ""))
    if m := re.fullmatch(r"([A-Za-z]{1,3})(\d{1,7})(?::([A-Za-z]{1,3})(\d{1,7}))?", s):
        rows, cols = sorted((int(m[2]) - 1, int(m[4] or m[2]) - 1)), sorted((office.column_number(m[1]), office.column_number(m[3] or m[1])))
        return (rows[0], cols[0], rows[1], cols[1]) if rows[0] >= 0 and rows[1] <= LAST_ROW and cols[1] <= LAST_COLUMN else None
    if m := re.fullmatch(r"([A-Za-z]{1,3})\s*列?(?::([A-Za-z]{1,3})\s*列?)?", s):
        cols = sorted((office.column_number(m[1]), office.column_number(m[2] or m[1])))
        return (0, cols[0], LAST_ROW, cols[1]) if cols[1] <= LAST_COLUMN else None
    return None


def named(a: Area) -> str:
    return f"{column_name(a[1])}{a[0] + 1}:{column_name(a[3])}{a[2] + 1}"


def meets(a: Area, b: Area) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def within(a: Area, b: Area) -> bool:
    return b[0] <= a[0] and a[2] <= b[2] and b[1] <= a[1] and a[3] <= b[3]


class Sheet:
    """What is on it."""

    def __init__(self, book: office._Book, name: str, part: str):
        self.book, self.name, self.part = book, name, part
        self.cells: dict[int, dict[int, Cell]] = {}
        self.hidden: set[int] = set()  # rows
        self.folded: set[int] = set()  # those of them that are the details of a sum, put away under it
        self.folded_columns: set[int] = set()
        self.columns: list[tuple[int, int, float, bool]] = []  # first, last, how wide in letters, hidden
        self.heights: dict[int, float] = {}  # in points
        self.wide, self.high, self.rest_hidden = 8.43, 13.5, False
        self.merged: list[Area] = []
        self.things: list[Area] = []  # buttons and the like, of which the sheet itself says where they are
        self.locked = False  # nothing may be put on it
        self.drawing: str | None = None  # the id of what is drawn on it
        self.loose = False  # what is only meant as a number makes a table as well: to say what is wrong with it
        self._found: tuple[bool, list[Table]] | None = None  # its tables, and whether they were looked for loosely
        self._read()
        self._seen: dict[int, tuple[float, bool]] = {}  # column -> how wide, hidden
        for a, b, wide, off in reversed(self.columns):
            self._seen |= dict.fromkeys(range(a, min(b, LAST_COLUMN) + 1), (wide, off or not wide))
        right = max((c for line in self.cells.values() for c in line), default=0) + 1
        self.last = max(self.cells, default=-1)
        self.over: dict[tuple[int, int], tuple[int, int]] = {}  # a cell that is merged into another -> that one
        for a in self.merged:
            if a[1] in self.cells.get(a[0], ()):
                self.over |= {(r, c): (a[0], a[1]) for r in range(a[0], min(a[2], self.last + 1) + 1) for c in range(a[1], min(a[3], right) + 1) if (r, c) != (a[0], a[1])}
        self.far = [a for a in self.merged if (a[2] > self.last + 1 or a[3] > right) and a[1] in self.cells.get(a[0], ())]  # those that reach beyond all that is written: a remark over the whole width of a page
        self._covered: dict[int, list[int]] = {}  # row -> its columns that belong to a merged cell
        for r, c in self.over:
            self._covered.setdefault(r, []).append(c)
        self.lists: list[tuple[Area, int, int]] = []  # tables of Excel's own (Ctrl+T): the area, how many rows of it are the header, how many the sums
        self.pivots: list[Area] = []
        for kind, target in book.pack.rels(part).values():
            if kind in ("table", "pivotTable") and target in book.pack.names:
                try:
                    root = book.pack.xml(target)
                except office.BROKEN:
                    continue
                count = lambda name, other: int(x) if (x := office._get(root, name)) in ("0", "1") else other
                if kind == "table" and (a := corners(office._get(root, "ref"))):
                    self.lists.append((a, count("headerRowCount", 1), count("totalsRowCount", 0)))
                elif kind == "pivotTable" and (a := corners(office._get(office._kid(root, "location"), "ref"))):
                    self.pivots.append(a)

    def _read(self) -> None:
        last, many = -1, 0
        number = lambda e, name, other: float(x) if re.fullmatch(r"\d{1,9}(?:\.\d+)?", x := office._get(e, name)) else other
        if self.book.pack.z.getinfo(self.part).file_size > 6 * office.MAX_PART:
            raise office.Unreadable("太大了，读不了")
        yes = lambda e, name: office._get(e, name) in ("1", "true")
        with self.book.pack.z.open(self.part) as f:
            for _, e in ET.iterparse(f):
                n = office._name(e)
                if "spreadsheetDrawing" in e.tag:  # <xdr:row> says where a button stands, and is no row of the sheet
                    continue
                if n == "row":
                    last = int(office._get(e, "r") or last + 2) - 1
                    if yes(e, "hidden"):
                        self.hidden.add(last)
                        if number(e, "outlineLevel", 0):
                            self.folded.add(last)
                    if office._get(e, "ht"):
                        self.heights[last] = number(e, "ht", self.high)
                    col = -1
                    for c in office._kids(e, "c"):
                        col = office.column_number(office._get(c, "r")) if office._get(c, "r") else col + 1
                        if (x := _cell(self.book, c)) is not None:
                            self.cells.setdefault(last, {})[col] = x
                            many += 1
                    e.clear()
                    if many > MOST_CELLS:
                        raise Cannot(f"表「{self.name}」太大了，画出来看不清。先另做一张小的汇总表再画。")
                elif n == "col":
                    self.columns.append((int(number(e, "min", 1)) - 1, int(number(e, "max", 1)) - 1, number(e, "width", self.wide), yes(e, "hidden")))
                    if yes(e, "hidden") and number(e, "outlineLevel", 0):
                        self.folded_columns |= {*range(self.columns[-1][0], min(self.columns[-1][1], LAST_COLUMN) + 1)}
                elif n == "sheetFormatPr":
                    self.wide, self.high, self.rest_hidden = number(e, "defaultColWidth", self.wide), number(e, "defaultRowHeight", self.high), yes(e, "zeroHeight")
                elif n == "mergeCell" and (a := corners(office._get(e, "ref"))):
                    self.merged.append(a)
                elif n == "drawing":
                    self.drawing = office._get(e, "id")
                elif n == "sheetProtection":
                    self.locked = yes(e, "sheet") and yes(e, "objects")
                elif n == "anchor" and (a := anchored(e)):
                    self.things.append(a)

    def unseen(self, column: int) -> bool:
        return column in self._seen and self._seen[column][1]

    def width(self, column: int) -> float:
        """In letters."""
        wide, off = self._seen.get(column, (self.wide, False))
        return 0.0 if off else wide

    def height(self, row: int) -> float:
        return 0.0 if row in self.hidden or self.rest_hidden and row not in self.heights and row not in self.cells else self.heights.get(row, self.high)

    def home(self, row: int, column: int) -> tuple[int, int]:
        """The cell itself, or the one that it is merged into."""
        return self.over.get((row, column), (row, column))

    def get(self, row: int, column: int) -> Cell | None:
        """What is to be seen there, also from a merged cell."""
        r, c = self.home(row, column)
        return self.cells.get(r, {}).get(c)

    def filled(self, a: Area) -> tuple[int, int] | None:
        """The last row and the last column of these cells with something in them."""
        rows = range(a[0], a[2] + 1) if a[2] - a[0] < len(self.cells) + len(self._covered) else {*self.cells, *self._covered}
        some = [(r, c) for r in rows if a[0] <= r <= a[2] for c in (*self.cells.get(r, ()), *self._covered.get(r, ())) if a[1] <= c <= a[3]]
        some += [(min(m[2], a[2]), min(m[3], a[3])) for m in self.far if meets(m, a)]
        return (max(r for r, _ in some), max(c for _, c in some)) if some else None

    # ---------- where a table begins and ends ----------

    def _row(self, r: int) -> list[int] | None:
        """Its columns with something in them. [] for a title, one cell over several columns and nothing else; None when there is nothing."""
        at = sorted({*self.cells.get(r, ()), *self._covered.get(r, ())})
        return ([] if len(at) > 1 and {self.home(r, c) for c in at} == {(r, at[0])} else at) if at else None

    def _blocks(self) -> list[Area]:
        """The used cells, parted wherever a whole row or column between them is empty."""
        listed = [a for a, _, _ in self.lists]
        rows = []
        for r in sorted({*self.cells, *self._covered}):
            its = self._row(r)
            if its and (near := [a for a in listed if a[0] <= r <= a[2]]):
                its = [c for c in its if not any(a[1] <= c <= a[3] for a in near)] or None
            if its is not None:
                rows.append((r, its))
        return sorted([*listed, *_cut(rows)])

    def _joined(self, blocks: list[Area]) -> list[Area]:
        """Numbers without names belong to what stands left of them in the same rows, with an empty column between for the looks."""
        listed = [a for a, _, _ in self.lists]
        out: list[Area] = []
        for a in sorted(blocks, key=lambda a: (a[1], a[0])):
            t = table(self, a) if a not in listed and a[1] else None
            if t is not None and not t.names():
                rows = [r for r in t.at[1:] if r >= 0]
                near = [b for b in out if b not in listed and a[1] - b[3] in (2, 3) and 5 * sum(any(b[1] <= c <= b[3] for c in self.cells[r]) for r in rows) >= 4 * len(rows)]
                if near:
                    out.remove(near[0])
                    a = min(a[0], near[0][0]), near[0][1], max(a[2], near[0][2]), a[3]
            out.append(a)
        return sorted(out)

    def _parted(self, a: Area) -> list[Area]:
        """Two lists that stand side by side without a column between them are two tables."""
        t = table(self, a) if all(a != x for x, _, _ in self.lists) else None
        cut = second_list(t) if t is not None else None
        if cut is None:
            return [a]
        ends = [(p, self.filled(p)) for p in ((a[0], a[1], a[2], cut - 1), (a[0], cut, a[2], a[3]))]
        left, right = ((*p[:2], *end) for p, end in ends)
        return [left, *self._parted(right)]

    def tables(self) -> list["Table"]:
        """Those that have numbers in them, from the top to the bottom."""
        if self._found and self._found[0] == self.loose:
            return self._found[1]
        out: list[Table] = []
        grown: set[int] = set()
        blocks = [p for a in self._joined(self._blocks()) for p in self._parted(a)]
        for a in blocks:
            own = next((x for x in self.lists if x[0] == a), None)
            t = table(self, a, *(own[1:] if own else ()))
            if t is None:
                continue
            if not t.head and not own and (up := next((b for b in blocks if b[2] == a[0] - 2 and b[1] <= a[3] and a[1] <= b[3] and table(self, b) is None), None)):  # its header, with an empty line below
                more = table(self, (up[0], min(up[1], a[1]), a[2], max(up[3], a[3])))
                t = more if more and more.head else t
            above = next((i for i in range(len(out) - 1, -1, -1) if meets(out[i].area, (0, a[1], a[0], a[3]))), None)
            if not t.head and not own and above is not None and out[above].head and a[0] - out[above].area[2] == 2 and a[1] >= out[above].area[1] and a[3] <= out[above].area[3]:  # it goes on after an empty line
                name = next((x for x in t.rows[1] if x), "")
                if len(t.rows) > 2 and (a[1] == out[above].area[1] or t.names()) or _SUM.fullmatch(name) or _SUMS.fullmatch(name) or is_time(name) and is_time(out[above].rows[-1][0]):
                    out[above].area = *out[above].area[:2], a[2], out[above].area[3]
                    grown.add(above)
                else:  # 汇率 | 7.1 is none of the months above it
                    out[above].rest.append(f"第 {a[0] + 1} 行" + (f"「{name}」" if name else ""))
                    out.append(t)
            else:
                out.append(t)
        for i in grown:
            rest, out[i] = out[i].rest, table(self, out[i].area) or out[i]
            out[i].rest = rest
        self._found = self.loose, out
        return out


def anchored(e: ET.Element) -> Area | None:
    """From which cell to which one a thing on the sheet reaches."""
    at = [office._kid(e, x, y) for x in ("from", "to") for y in ("row", "col")]
    its = [int(x.text) if x is not None and (x.text or "").strip().isdecimal() else -1 for x in at]
    return tuple(its) if min(its) >= 0 else None


def _cut(rows: list[tuple[int, list[int]]]) -> Iterator[Area]:
    """rows: [(a row, its columns with something in them; none for a title)]"""
    pieces: list[list[tuple[int, list[int]]]] = []
    for x in rows:
        if not pieces or x[0] > pieces[-1][-1][0] + 1:
            pieces.append([])
        pieces[-1].append(x)
    for piece in pieces:
        while piece and not piece[0][1]:
            piece.pop(0)
        while piece and not piece[-1][1]:
            piece.pop()
        columns = sorted({c for _, its in piece for c in its})
        spans: list[list[int]] = []
        for c in columns:
            if spans and c == spans[-1][1] + 1:
                spans[-1][1] = c
            else:
                spans.append([c, c])
        if len(spans) == 1:
            yield piece[0][0], columns[0], piece[-1][0], columns[-1]
        else:
            for a, b in spans:
                yield from _cut([(r, [c for c in its if a <= c <= b]) for r, its in piece if not its or any(a <= c <= b for c in its)])


# ---------- one table ----------

@dataclass
class Table:
    """rows and cells: the header first, then what stands below it; both know only what is to be seen."""
    sheet: Sheet
    area: Area
    head: list[int]  # the rows of its header; none when it begins with numbers
    names_at: list[tuple[int, int] | None]  # the cell with the name of each column; None for one that is put together of several
    rows: list[list[str]]
    cells: list[list[Cell | None]]
    at: list[int]  # which row of the sheet each is (the first: the last one of the header)
    columns: list[int]
    hidden: list[int]  # rows of it that are not to be seen
    unseen: list[str]  # the names of hidden columns
    unit: str  # 单位：万元, above it
    title: str = ""  # what stands above it all
    rest: list[str] = field(default_factory=list)  # lines below it that are not taken as its own

    def names(self) -> bool:
        """Is there a column that says what each row is: words, days, 2023 and 2024, 1 2 3?"""
        for i, name in enumerate(self.rows[0]):
            its = [x for r in self.cells[1:] if (x := r[i]) is not None and x.text]
            if its and (2 * sum(x.what in ("words", "day") and not x.counts(True) for x in its) > len(its)
                        or not i and (not is_time(name) and _NAMED.search(name) or _count([y if (y := x.value if x.value is not None else x.was) is not None else .5 for x in its]))):
                return True
        return False

    def where(self, r: int, c: int) -> str:
        """The address of a cell as edit_sheet takes it: with its sheet, unless that is the first one."""
        first = next((n for n, part, _ in self.sheet.book.sheets if "/worksheets/" in "/" + part), "")
        return f"{self.sheet.name}!" * (self.sheet.name != first) + f"{column_name(self.columns[c])}{self.at[r] + 1}"

    def only(self, rows: Iterable[int], columns: Iterable[int], hidden: list[int]) -> "Table":
        """These rows (without the header) and columns, as they are counted here."""
        rows, columns = [0, *rows], [*columns]
        pick = lambda its: [its[c] for c in columns]
        return Table(self.sheet, self.area, self.head, pick(self.names_at), [pick(self.rows[r]) for r in rows], [pick(self.cells[r]) for r in rows], [self.at[r] for r in rows], pick(self.columns),
                     hidden, self.unseen, self.unit, self.title, self.rest)

    def said(self) -> str:
        """For a list of several: A3:D8（门店、一月、二月）"""
        names = [x for x in self.rows[0] if x]
        return named(self.area) + (f"（{'、'.join(x[:12] for x in names[:4])}{'……' if len(names) > 4 else ''}）" if names else "（没有表头）")


def _count(values: list[float]) -> bool:
    """2023, 2024, 2025, or 1, 2, 3 …: such numbers in the first row are names."""
    if len(values) < 2 or any(v != int(v) for v in values):
        return False
    return all(1950 <= v <= 2100 for v in values) and len({*values}) == len(values) or len(values) > 2 and all(b - a == 1 for a, b in zip(values, values[1:]))


def _remarks(s: Sheet, r: int, left: int, right: int) -> bool:
    """单位：万元, or 编制：张三 beside 日期：3月: said about the table, and no names of columns: 销售额（单位：元）."""
    words = [x.text for c, x in s.cells.get(r, {}).items() if left <= c <= right and x.text]
    bare = lambda x: _PIVOT.sub("", re.sub(r"[（(][^()（）]*[)）]", "", x)) or x
    return bool(words) and 2 * sum(bool(re.search(r"[:：](?!\d\d)", bare(x)) or REMARK.fullmatch(x)) for x in words) >= len(words)


def _row_alone(s: Sheet, r: int, left: int, right: int) -> bool:
    """Is there only the name of the row, and nothing over several columns?"""
    return [c for c in s.cells.get(r, {}) if left <= c <= right] == [left] and s._row(r) != []


def _header(s: Sheet, a: Area) -> tuple[list[int], int] | None:
    """Its rows, and the first one below it. None: there is no number in all this."""
    top, left, bottom, right = a
    rows = [r for r in range(top, bottom + 1) if r in s.cells]
    line = lambda r: {c: x for c, x in s.cells.get(r, {}).items() if left <= c <= right}
    numbers = lambda r: [c for c, x in line(r).items() if x.counts(s.loose)]
    value = lambda x: x.was if x.value is None and x.formula else x.value if x.what in NUMBERS or not _LIKE.fullmatch(x.text) else float(re.sub(r"[^\d.]", "", x.text))
    worded = lambda r, some: {s.home(r, c) for c in some if (x := s.get(r, c)) is not None and x.what in ("words", "day") and x.text}

    def heads(i: int, at: list[int]) -> bool:
        """Is this first row with numbers the header all the same: 店 | 2024 | 2025, 尺码 | 160 | 165 | 170, 姓名 | 1 … 31 over ticks?"""
        its, below = line(rows[i]), [line(q) for q in rows[i + 1:i + 5]]
        own = [v for c in at if (v := value(its[c])) is not None]
        if not below or not own or any(x.formula and not _AND_ONE.fullmatch(x.formula) for x in its.values()):
            return False
        corner, under = its.get(left), [x for b in below if (x := b.get(left)) is not None and x.text]
        known = corner is not None and bool(_CORNER.fullmatch(bare_name(corner.text))) and bool(under) and not any(_CORNER.fullmatch(bare_name(x.text)) for x in under)
        if any(v != int(v) for v in own):  # 6.1, 6.2, 6.3 are days
            steps = [round(b - a, 6) for a, b in zip(own, own[1:])]
            return known and bool(steps) and min(steps) > 0 and all(_DAYS.fullmatch(f"{v:g}") for v in own) and ({*steps} == {0.1} or len(own) > 2 and len({int(v) for v in own}) == 1)
        columns = [[v for b in below if (x := b.get(c)) is not None and (v := value(x)) is not None] for c in at]
        for kind in (lambda v: 1950 <= v <= 2100, lambda v: bool(re.fullmatch(r"(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:[0-2]\d|3[01])?", str(int(v))))):  # 2024; 202401 and 20240131
            if all(map(kind, own)) and len({*own}) == len(own):
                return known or not (any(columns) and all(kind(v) for x in columns for v in x)) and (
                    len(own) > 1 or own[0] < 2101 and (corner is None or corner.what == "words") and any(x.what == "words" for x in under))
        if _count(own):
            return known or not any(map(_count, columns))
        return known and len({*own}) == len(own) > 1
    first, once = None, True
    for i, r in enumerate(rows):
        at = numbers(r)
        if not at or len(line(r)) == 1 and right > left and i + 1 < len(rows) and len(line(rows[i + 1])) > 1:  # (2026, over it all)
            continue
        if once and len(worded(r - 1, at) if r > top else ()) < len(at) and heads(i, at):
            once = False
            continue
        first = r
        break
    if first is None:
        return None
    counted = sorted({c for r in [r for r in rows if r >= first][:30] for c in numbers(r)})
    says = lambda r: worded(r, counted) | {(r, c) for c in counted if (x := s.cells.get(r, {}).get(c)) is not None and x.counts(s.loose)}
    wide = lambda r: len({s.home(r, c) for c in range(left, right + 1) if s.get(r, c) is not None})
    above = lambda r, far: next((q for q in range(r - 1, max(top - 1, r - far), -1) if says(q) and (wide(q) > 1 or right == left) and not _remarks(s, q, left, right)), None)

    def is_row(r: int, up: int | None) -> bool:
        """东店 | - and 东店 | 停业 below 门店 | 销售额: the first of the rows already, and no names of columns."""
        its = {c: x.text for c in counted if (x := s.cells.get(r, {}).get(c)) is not None and x.text}
        if its and all(map(NOTHING.fullmatch, its.values())):
            return True
        if up is None or not its or len({s.home(up, c) for c in its}) < len(its) or any(s.home(r, c) == s.home(up, c) or (x := s.get(up, c)) is None or not x.text for c in its):
            return False  # 2025年 over 销售额 and 成本
        name, corner = (x.text if (x := s.cells.get(q, {}).get(left)) is not None else "" for q in (r, up))
        if not name or name == corner or _CORNER.fullmatch(bare_name(name)):
            return False
        return all(NOTHING.fullmatch(x) or _NONE_YET.fullmatch(x) for x in its.values()) or bool(_CORNER.fullmatch(bare_name(corner))) and not any(re.fullmatch(r"[\x00-\x7f]+|[（(].*[)）]|[必选]填", x) or is_unit(x) for x in its.values())
    last = above(first, 5)
    while last is not None and is_row(last, up := above(last, 4)):
        first, last = last, up
    if last is None:
        return [], first
    while first - 1 > last and (x := s.cells.get(first - 1, {}).get(left)) is not None and is_time(x.text) and _row_alone(s, first - 1, left, right):  # 1月, and no number yet
        first -= 1
    head = [last]
    for r in range(last - 1, max(top - 1, last - 3), -1):
        joined = any(s.home(last, c) == s.home(r, c) for c in range(left, right + 1)) or any(s.home(r, c) == s.home(r, c - 1) for c in range(left + 1, right + 1) if s.get(r, c) is not None)
        if wide(r) < 2 or not worded(r, range(left, right + 1)) or _remarks(s, r, left, right) or not (joined or any(s.get(last, c) is None and s.get(r, c) is not None for c in range(left, right + 1))):
            break
        head.insert(0, r)
    return head, first


def _names(s: Sheet, head: list[int], columns: list[int]) -> tuple[list[str], list[tuple[int, int] | None], list[Cell | None]]:
    """What each column is called, and where that stands. Two with the same name get the one above it as well: 2024年 销售额, 2025年 销售额."""
    lowest = lambda c, rows: next((s.home(r, c) for r in reversed(rows) if (x := s.get(r, c)) is not None and x.text), None)
    own = [lowest(c, head) for c in columns]
    units = {}
    if len(head) > 1 and (its := [(c, x.text) for c in columns if (x := s.cells.get(head[-1], {}).get(c)) is not None and x.text]) and all(is_unit(x) for _, x in its):  # 万元 and 人, below 销售额 and 客流
        units = dict(its)
        own = [lowest(c, head[:-1]) or at for c, at in zip(columns, own)]
    names = [s.get(*at).text if at else "" for at in own]
    many, out, places = Counter(names), [], []
    for c, at, name in zip(columns, own, names):
        group = ""
        if at and many[name] > 1:
            for r in (r for r in head if r < at[0]):
                k = next((k for k in range(c, min(columns) - 1, -1) if (x := s.get(r, k)) is not None and x.text), None)  # it holds until the next one
                group = f"{group} {s.get(r, k).text}".strip() if k is not None else group
        unit = units.get(c, "")
        out.append(f"{group} {name}".strip() + (f"（{unit}）" if unit and unit != name else ""))
        places.append(at if at and out[-1] == name else None)
    return out, places, [s.get(*at) if at else None for at in places]


def table(s: Sheet, a: Area, heads: int | None = None, sums: int = 0) -> Table | None:
    """The table in these cells; None: there are no numbers. heads, sums: how many rows of it are the header and the sums, when the file says so."""
    top, left, bottom, right = a
    found = _header(s, a) if heads is None else ([top + i for i in range(heads)], top + heads)
    if found is None:
        return None
    head, first = found
    numbers = lambda r: any(left <= c <= right and (x.what in NUMBERS or s.loose and x.counts(True)) for c, x in s.cells[r].items())
    body = [r for r in range(first, bottom + 1 - sums) if any(left <= c <= right for c in s.cells.get(r, ())) and s._row(r) != []]  # (without 一、华东区 over all the columns)
    alone = lambda r: [x.text for c, x in s.cells[r].items() if left <= c <= right]
    while len(body) > 1 and not numbers(body[-1]) and (_remarks(s, body[-1], left, right) or len(words := alone(body[-1])) == 1 and len(words[0]) > 12 and not is_time(words[0])):
        body.pop()
    if not any(map(numbers, body)):
        return None
    empty = {r for r in body if all(x.formula and x.text == x.formula and x.value is x.was is None for c, x in s.cells[r].items() if left <= c <= right)}  # the lines of a form that wait to be filled in
    body = [r for r in body if r not in empty] or body
    titles = {c: x.text for c, x in s.cells.get(head[-1], {}).items() if left <= c <= right and x.text} if head else {}
    body = [r for r in body if len(titles) < 2 or any((x := s.cells[r].get(c)) is None or x.text != t for c, t in titles.items())] or body  # (the header once more, on every page)
    every = [c for c in range(left, right + 1) if any(c in s.cells[r] for r in body)]
    columns, off = [c for c in every if not s.unseen(c)], [c for c in every if s.unseen(c)]
    seen = [r for r in body if s.height(r)]
    if not columns or not seen:
        return None
    names, places, cells = _names(s, head, columns)

    def one(r: int, c: int) -> Cell | None:
        x = s.cells.get(r, {}).get(c)
        if x is None and (up := s.home(r, c))[1] == c and up[0] in body and (y := s.get(r, c)) is not None and y.what in ("words", "day"):  # 华东 beside three shops
            return y
        return x
    lines = [[one(r, c) for c in columns] for r in seen]
    top = head[0] if head else first
    alone = [(r, [x.text for c, x in sorted(s.cells.get(r, {}).items()) if x.text and (x.text != x.formula or x.value is not None)]) for r in range(top - 1, max(-1, top - 4), -1)]
    bare = lambda x: with_unit(re.sub(r"^(?:[（(]?[一二三四五六七八九十]{1,3}[)）、.．]|\d{1,2}[、.．](?!\d))\s*", "", x))  # 一、各店销售
    title = next((t for r, x in alone if len(x) == 1 and s.get(r, left) is not None and 1 < len(t := bare(x[0])) <= 40 and not re.search(r"[:：]", t) and not REMARK.fullmatch(t) and not unit_line(t)), "")
    unit = next((u for r in range(first - 1, max(-1, (head[0] if head else first) - 4), -1) for c, x in sorted(s.cells.get(r, {}).items()) if left <= c <= right and (u := unit_line(x.text))), "")
    return Table(s, a, head, places, [names, *([x.text if x else "" for x in line] for line in lines)], [cells, *lines], [head[-1] if head else first - 1, *seen], columns,
                 [r for r in body if not s.height(r)], [x for x in _names(s, head, off)[0] if x] if off else [], unit, title)


def second_list(t: Table) -> int | None:
    """Where a second list begins that stands beside the first one without a column between: 姓名 | 成绩 | 姓名 | 成绩, 资产 | 期末 | 年初 | 负债 | 期末 | 年初. None: there is none."""
    if not t.head or len(t.columns) < 4:
        return None
    names = [x.text if (x := t.sheet.get(t.head[-1], c)) is not None else "" for c in t.columns]
    held = [[x for r in t.cells[1:] if (x := r[i]) is not None and x.text] for i in range(len(names))]
    worded = [2 * sum(x.what in ("words", "day") and not x.counts(True) for x in its) > len(its) for its in held]
    texts = lambda i: [r[i] for r in t.rows[1:]]
    for i in range(2, len(names)):
        if not worded[i] or not names[i] or not any(held[j] and not worded[j] for j in range(i)):
            continue
        j = names.index(names[i])
        if j < i:  # the same names once more, for other people
            if worded[j] and texts(i) != texts(j) and names[i + 1:i + 2] == names[j + 1:j + 2]:
                while j and names[j - 1] == names[i - 1]:  # 序号 before both
                    i, j = i - 1, j - 1
                return t.columns[i]
            continue
        rest, its = names[i + 1:], [x for x in texts(i) if x]
        first = next((k for k, x in enumerate(worded) if x), i)
        if len(rest) > 1 and all(rest) and rest == names[first + 1:first + 1 + len(rest)] and names[i] not in rest and len({*its}) == len(its) > 1:
            return t.columns[i]
    return None
