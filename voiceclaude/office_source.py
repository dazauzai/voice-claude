"""Which table of an Excel file a line 图表：… means: the one that it names (表：六月，区域：A3:D8), or the only one that it can be. For a chart that goes into the file itself (office_add.py), and for one in
a document or on a slide that takes its numbers from there."""
from __future__ import annotations

import csv
import io
import os
import re
import zipfile
from pathlib import Path
from typing import Callable

from . import native_files, office, office_make
from .office import column_name
from .office_choice import OWN, _found, listed
from .office_tables import LAST_ROW, NUMBERS, Area, Cell, Sheet, Table, corners, named, second_list, table, within
from .office_wish import Cannot, Wish, _same, alike, bare_name

_REF = re.compile(r"(?:(?:'((?:[^']|'')+)'|([^'!，,、\s]+))\s*[!！])?\s*(\$?[A-Za-z]{1,3}\$?\d{1,7}(?:\s*[:：]\s*\$?[A-Za-z]{1,3}\$?\d{1,7})?|\$?[A-Z]{1,3}\s*列?(?:\s*(?:[:：]|到|至|-)\s*\$?[A-Z]{1,3}\s*列)|\$?[A-Z]{1,3}\s*[:：]\s*\$?[A-Z]{1,3}|[A-Za-z]{1,3}\s*列)")


def _addresses(w: Wish) -> tuple[list[str], list[Area]]:
    """What the line says of cells, taken out of it: (sheets, areas). 数据：B列 stays a column to be drawn; 数据：A1:C5 is the whole table."""
    said = re.sub(r"^(?:数据)?(?:区域|范围)\s*(?=\$?[A-Za-z])", "", w.title)
    if not w.area and _REF.fullmatch(said) and not re.fullmatch(r"[A-Za-z]{1,3}\d+", said):  # 图表：柱形图，A1:B4; Q3 and FY2026 are titles
        w.area, w.title = said, ""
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

    def known(self, x: str, t: Table) -> bool:
        """Is a column of this table called so, or a row (B1, B2: buildings; Q3)? That goes before an address."""
        return bool(_found(x, t.rows[0])) or x != self.w.axis and any(_same(x) == _same(n) for r in t.rows[1:] for n in r[:2])

    def cut(self, t: Table) -> Table:
        """Without the rows that the addresses leave out: 数据：B2:B9, of a table that goes on below."""
        some = [a for x, a in self.at.items() if a[2] < LAST_ROW and not self.known(x, t) and (a[0] < a[2] or a[1] < a[3] and x != self.w.axis)]  # (one cell stands for its column)
        there = lambda r: any(a[0] <= r <= a[2] for a in some)
        rows = [i for i, r in enumerate(t.at) if i and there(r)]
        return t.only(rows or range(1, len(t.rows)), range(len(t.columns)), [r for r in t.hidden if not rows or there(r)])

    def unseen(self, what: str, said: str, a: Area, t: Table) -> None:
        if any(t.sheet.unseen(c) for c in range(max(a[1], t.area[1]), min(a[3], t.area[3]) + 1)):
            raise Cannot(f"「{what}：{said}」这一列是隐藏的，" + ("没有取。" if self.w.file else "Excel 不画隐藏的格子。") + "请用户先取消隐藏。")

    def named(self, t: Table) -> None:
        """Every address becomes the column of this table; one that a column is really called stays a name."""
        head, only = t.rows[0], []
        flat = [a for x in self.w.only if (a := self.at.get(x)) and a[0] == a[2] and a[1] < a[3]]
        self.w.by = self.w.by or "行" * (0 < len(flat) == len(self.w.only))  # B2:D2、B5:D5: two rows
        for x in self.w.only:
            a = self.at.get(x)
            if a is None or self.known(x, t):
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


class Source:
    """An Excel file and its tables."""
    broken = "文件坏了，读不出来"
    apart = f"分成几张图；或者{OWN}"  # for numbers that stand on several sheets

    def __init__(self, z: zipfile.ZipFile):
        self.z, self.pack = z, office._Pack(z)
        self.was: bytes | None = None  # the same file before some cells were changed: with that the results of all its formulas went
        self.old: Source | None = None
        self.sheets: dict[str, Sheet | None] = {}

    def opened(self) -> None:
        try:
            self.book = office._Book(self.pack)
        except office.BROKEN as e:
            raise office.Unreadable(self.broken) from e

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
                raise office.Unreadable(self.broken) from e
            if (s := self.sheets[name]) is not None:
                self.recall(s)
        return self.sheets[name]

    def recall(self, s: Sheet) -> None:
        """Formulas whose results are not there: =A2 says what A2 says, and all the others still come out as the kind of thing that they were before the change."""
        lost = [(r, c, x) for r, line in s.cells.items() for c, x in line.items() if _unknown(x)]
        if not lost:
            return
        if self.was is not None and self.old is None:
            self.old = type(self)(self.was)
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
            raise Cannot(f"一张图只能画一张工作表里的数，这里写了{listed(said)}。{self.apart.format(said[1])}。")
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


class Files:
    """The Excel files that the charts of one document, or of one deck, take their numbers from. They are only read, each of them once."""
    KINDS = (".xlsx", ".xlsm", ".xltx", ".xltm", ".csv", ".tsv")

    def __init__(self, folder: Path, find: Callable[[str], Path] | None = None):
        """folder: that of the new document. find: where a name leads to for the one who writes it (from the folder that it works in); that goes first."""
        self.folder, self.find, self.read = folder, find, {}

    def ways(self, name: str) -> list[Path]:
        """Where a file of this name may lie, whether it says its kind or not."""
        plain = Path(os.path.expandvars(os.path.expanduser(name)))
        try:
            some = [self.find(name)] if self.find else []
        except ValueError as e:
            raise Cannot(f"{e}。" if str(e)[-1:] != "。" else str(e)) from None
        some += [plain if plain.is_absolute() else self.folder / plain]
        return [*dict.fromkeys(p.with_name(p.name + ext) for p in some if p.name for ext in ("", *self.KINDS))]  # (费用.xlsx.xlsx is shown as 费用.xlsx where endings are hidden)

    def path(self, name: str) -> Path:
        ways = self.ways(name.removeprefix("file:///"))
        some = [p for p in ways if p.is_file()]
        if not some:
            near = [n for d in dict.fromkeys(p.parent for p in ways) if d.is_dir() for n in _names(d) if Path(n).suffix.lower() in self.KINDS and not n.startswith(("~$", ".~"))]
            raise Cannot(f"没有找到「{name}」。" + (f"旁边有：{listed([*dict.fromkeys(near)], 10)}。" if near else "") + "写它的完整路径，或者先找到它在哪。")
        return some[0]

    def source(self, p: Path) -> Source:
        if p not in self.read:
            if why := native_files.refuse_read(p):
                raise Cannot(f"「{p.name}」不能读：{why}")
            try:
                raw = _of_words(p) if p.suffix.lower() in (".csv", ".tsv") else p.read_bytes()
                if office.readable(raw if p.suffix.lower() in (".csv", ".tsv") else p) != "xlsx":
                    raise Cannot(f"「{p.name}」不是 Excel 文件，没有表格可以取数。")
                self.read[p] = Source(zipfile.ZipFile(io.BytesIO(raw)))
                self.read[p].opened()
            except Cannot:
                raise
            except (office.Unreadable, native_files.NotText) as e:
                if p.suffix.lower() in (".xls", ".xlsx", ".xlsm", ".et") and raw.strip() and raw[:2] != b"PK" and (b"\0" not in raw[:4096] or raw[:2] in (b"\xff\xfe", b"\xfe\xff")):
                    raise Cannot(f"「{p.name}」里面是网页或者文字，不是 Excel 的格式（有的系统导出来就是这样）。请用户用 Excel 或 WPS 打开它，另存为 .xlsx。") from None
                raise Cannot(f"「{p.name}」{e}。") from None
            except OSError as e:
                raise Cannot(f"「{p.name}」读不出来（{e.strerror or type(e).__name__}）。") from None
            except office.BROKEN:
                raise Cannot(f"「{p.name}」{Source.broken}。") from None
        return self.read[p]

    def table(self, w: Wish) -> tuple[Table, str]:
        """The table that the line means, and where it stands, in words."""
        p = self.path(w.file)
        s = self.source(p)
        others = {str(x).lower() for x in self.ways(w.file) if x.is_file()}
        name = w.file = str(p) if len(others) > 1 else p.name  # (two of that name: which one it was)
        for x in [] if w.sheet else w.lost:  # 费用.xlsx 的六月
            if len(its := [n for n, _, _ in s.book.sheets if _speaks_of(x, n)]) == 1:
                w.sheet, w.lost = its[0], [y for y in w.lost if y is not x]
                break
        try:
            t = s.table(w)
        except office.Unreadable as e:
            raise Cannot(f"「{name}」{e}。") from None
        rows, columns = [*t.head, *t.at[1:]], t.columns
        area = named((min(rows), min(columns), max(rows), max(columns)))
        return t, f"「{name}」" + (f"的表「{t.sheet.name}」{area}" if p.suffix.lower() not in (".csv", ".tsv") else "") + "（它正开着，没保存的改动不在图里）" * native_files.open_in_office(p)


def _names(folder: Path) -> list[str]:
    try:
        return sorted(os.listdir(folder))[:20_000]
    except OSError:  # nobody may look into it
        return []


def _short(x: str) -> str:
    """0.30000000000000004, as programs write it, with ten places after the point."""
    if not re.fullmatch(r"-?\d{1,10}\.\d{11,30}", x.strip(), re.A):
        return x
    v = float(x)
    return f"{v:.10e}" if 0 < abs(v) < 1e-4 else f"{v:.10f}".rstrip("0").rstrip(".")


def _of_words(p: Path) -> bytes:
    """A .csv or .tsv as a workbook."""
    text = native_files.read_text(p).text.lstrip("\ufeff")
    first = text.partition("\n")[0]
    rows = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=max(",\t;", key=first.count) if p.suffix.lower() == ".csv" else "\t")]
    if re.search(r"\d\.\d{11}", text):
        rows = [[_short(x) for x in r] for r in rows]
    return office_make._book([p.stem], [office_make._sheet(rows, False, True)], still=True)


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
