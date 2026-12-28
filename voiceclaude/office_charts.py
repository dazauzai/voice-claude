"""Charts in the files that we make: a line "图表：柱形图" at a table (office_wish.py) becomes a chart of Office's own, not a picture, so the user can go on with it in Excel, PowerPoint
or WPS: its numbers, its kind, its colours. What of the table is drawn, office_choice.py decides; here the chart is written down the way Office keeps it. Where it stands is up to
office_make.py (beside its table in a sheet, below it in a document) and office_slides.py (on a slide). A document and a slide have a small workbook with it that holds the numbers."""
from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .office import _scaled, _span_of, column_name
from .office_choice import _NAMES, NOTHING, OWN, choose, is_nothing, is_time, listed, may_be_in, only_these
from .office_make import HEAD, MOMENT, PLAIN, REL, Sheet, bare, esc, exact_book, holds, small_book, whose, width
from .office_wish import Cannot, Wish, alike, bare_name, is_unit, takes, unit_line, unit_of, wish

A = "http://schemas.openxmlformats.org/drawingml/2006/main"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
TYPE = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
BOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FEW = 12  # so many marks have their numbers beside them; with more they would stand over each other


# ---------- the chart ----------

@dataclass
class Series:
    name: str
    values: list[float | None]
    name_at: str
    values_at: str


@dataclass
class Chart:
    kind: str
    title: str
    axis: str  # what the words along it are: 店, 月份
    places: list[str]
    places_at: str
    places_look: str  # the look of their numbers; "" when they are words
    series: list[Series]
    look: str  # of the numbers; "" when some are formulas: nobody knows here what comes out
    legend: bool
    notes: list[str]
    own: list[list[str]] = field(default_factory=list)  # the table again, with nothing but what is drawn: for the workbook of its own
    title_at: str = ""  # the cell it comes from, when it is the name of the only series
    share: bool = False  # shares that formulas work out
    may_fall: bool = False  # a number may go below 0, now or when somebody changes it
    days: list[float] = field(default_factory=list)  # the numbers or dates along the axis, when they are no words

    def told(self) -> str:
        """For the model: what has become of it."""
        names = listed([s.name for s in self.series if s.name], 8)
        axis = "纵轴" if "条形" in self.kind else "横轴"
        what = (f"{self.kind}{f'「{self.title}」' if self.title else ''}，{f'一个{self.axis}一块' if self.kind == '饼图' and self.axis else '分成' if self.kind == '饼图' else f'{axis}是{self.axis}' if self.axis else axis}"
                f"：{listed(self.places, 4)}{f'；画的是{names}' if names else ''}")
        return "。".join([what, *self.notes])


def _cells(sheet: str, cells: list[tuple[int, int]], unseen: set[int] = frozenset()) -> str:
    """'销售'!$B$2:$B$5, and several areas in brackets: (row, column) counted from 0, all in one row or in one column. unseen: rows, or columns, that do not part an area."""
    down = len({r for r, _ in cells}) > 1
    areas: list[list[tuple[int, int]]] = []
    for r, c in cells:
        if areas and (last := areas[-1][-1])[down] == (c if down else r) and (a := last[not down]) < (b := r if down else c) and all(i in unseen for i in range(a + 1, b)):
            areas[-1].append((r, c))
        else:
            areas.append([(r, c)])
    quoted = "'" + sheet.replace("'", "''") + "'!"
    one = lambda r, c: f"${column_name(c)}${r + 1}"
    said = [quoted + one(*a[0]) + (":" + one(*a[-1]) if len(a) > 1 else "") for a in areas]
    return said[0] if len(said) == 1 else f"({','.join(said)})"


def _look(texts: list[str], values: list[float], percent: bool) -> str:
    """How the numbers at the marks are written: all with as many places after the point, two at most, as the table has them; with more where two numbers would look the same, or one like 0."""
    after = min(6, max((len(m[1]) for x in texts if (m := re.search(r"\.(\d+)", x))), default=0))
    for few in range(min(2, after), after):
        said = [f"{v * (100 if percent else 1):.{few}f}" for v in values]
        if len({*said}) == len({*values}) and all(float(x) or not v for x, v in zip(said, values)):
            after = few
            break
    sign = '"¥"' if texts and all(x[0] in "¥￥" for x in texts) else ""
    if not percent and not after and all(abs(v) < 1000 and v == int(v) for v in values):
        return sign + "General"  # 120, and 120.4 when somebody makes it that
    return sign + ("#,##0" if not percent and any(abs(v) >= 1000 for v in values) else "0") + ("." + "0" * after if after else "") + ("%" if percent else "")


_FALLS = re.compile(r"利润|盈|亏|净|增|减|涨|跌|同比|环比|差|变化|变动|结余|余额|偏|温度|气温|profit|loss|growth|change", re.I)  # names of what may be below 0
_STOCK = re.compile(r"(?:sheet|table|data|工作表|表格?|数据)?\s*[（(]?\d*[)）]?", re.I)  # names of sheets that say nothing
_brackets = lambda s: re.sub(r"[()]", lambda m: "（）"["()".index(m[0])], s)


def says_unit(title: str, unit: str) -> bool:
    """Is the unit in the title already? 元旦销售额 does not say 元."""
    return bool(re.search(rf"[（：:]\s*{re.escape(unit)}|{re.escape(unit)}$", _brackets(title), re.I))


def _drawn(rows: list[list[str]], w: Wish, typed: Callable[[int, int], bool], cells: Callable[[list[tuple[int, int]]], str], there: Any = None,
           above: str = "") -> tuple[Chart, dict[tuple[int, int], None]]:
    """The chart of a table, and those cells of numbers in it that hold a word for nothing (-, 无): Excel would draw them as 0. Rows are counted with the header.
    there: the same table as it stands in a file (office_tables.Table); above: what the table is called, for a chart of several series that nobody gave a title."""
    ch = choose(rows, w, there)
    text = lambda rc: " ".join(rows[rc[0]][rc[1]].split()) if rc else ""

    def held(rc: tuple[int, int]) -> tuple[str, Any, Any]:
        """What that cell is, its number, and how that is written."""
        if there is None:
            return holds(text(rc))
        x = there.cells[rc[0]][rc[1]]
        return ("", None, "") if x is None else ("words", None, "") if is_nothing(x) else (x.what, x.value, x.code)

    def named(r: int) -> tuple[int, int]:
        """The cell with the name of a row: 合计 may stand in a column before those of the others."""
        before = [] if text((r + 1, ch.names)) else [c for c in range(ch.names) if text((r + 1, c)) and held((r + 1, c))[0] == "words"]
        return r + 1, before[0] if before else ch.names
    at = (lambda s, p: (s + 1, p)) if ch.across else (lambda s, p: (p + 1, s))
    head_at = (lambda s: named(s) if ch.names is not None else None) if ch.across else (lambda s: (0, s))
    place_at = (lambda p: (0, p)) if ch.across else named
    series, said, found, formula = [], [], [], False
    nothing: dict[tuple[int, int], None] = {}
    for s in ch.series:
        values: list[float | None] = []
        for p in ch.places:
            what, value, _ = held(at(s, p))
            values.append(float(value) if what in ("number", "percent") and value is not None else None)
            formula = formula or what == "formula" or what in ("number", "percent") and value is None
            if values[-1] is not None:
                said.append(text(at(s, p)))
                found.append(values[-1])
            elif what == "words":
                if not (NOTHING.fullmatch(text(at(s, p))) if there is None else is_nothing(there.cells[at(s, p)[0]][at(s, p)[1]])):
                    raise Cannot(f"「{text(at(s, p))[:20]}」不算数，画不了。{f'{OWN}，没有数的格子写「-」' if w.file else '格子里只写数，单位写在表头里'}。")
                nothing[at(s, p)] = None
        series.append(Series(text(head_at(s)), values, cells([head_at(s)]) if head_at(s) else "", cells([at(s, p) for p in ch.places])))
    percent = units_of(said) == "percent"
    if w.kind == "饼图" and any(v < 0 for v in found):
        raise Cannot("有负数，饼图画不了。换成柱形图。")
    if w.kind == "饼图" and (percent or ch.share) and not formula and any(found) and abs((whole := sum(found) * (100 if percent else 1)) - 100) > 3:
        raise Cannot(f"这几个百分比加起来是 {whole:.4g}%，不是一个整体的几份，画成饼图会变成别的百分比。换成条形图；少了一份就补一行「其他」。")
    if not formula and not any(found) and (w.kind == "饼图" or not found):
        raise Cannot("要画的数都是 0，或者都空着，画不成图。")
    along = [held(place_at(p)) if typed(*place_at(p)) else ("words", "", PLAIN) for p in ch.places]
    kinds, looks = {what for what, _, _ in along}, {how for _, _, how in along}
    look = "General" if kinds == {"number"} else "yyyy\\-mm\\-dd" + "\\ hh:mm" * (MOMENT in looks) if kinds == {"day"} else ""
    if there is not None and look and len(looks) == 1:
        look = next(iter(looks)) or look  # as the cells have them: 3月1日
    fits = lambda unit: all(may_be_in(s.name, percent or bool(ch.share), unit) for s in series)
    above = there.title if there is not None else above
    of_all = unit_of(above)
    above = bare_name(above) if of_all and not fits(of_all) else above
    given = w.title or (above if w.file and not w.untitled and re.search(r"[^\W\d]", above) else "")  # (2026 年 6 月费用, above a table in another file: nobody sees that here; a mere 2026 says nothing)
    if not given and there is not None and w.file and not w.untitled and len(series) > 1 and len(there.sheet.book.sheets) > 1 and not _STOCK.fullmatch(there.sheet.name) and not alike(there.sheet.name, w.under):
        given = there.sheet.name  # 六月 and 七月 look the same otherwise
    title = given or ("" if w.untitled else series[0].name if len(series) == 1 else above)
    legend = len(series) > 1 or w.untitled and w.kind != "饼图"  # what is counted has to stand somewhere
    name, _, unit = _brackets(series[0].name).removesuffix("）").partition("（")
    if given and w.kind == "饼图":
        title += f"（{name}）" if ch.one_of and name and not alike(name, title) else ""
    elif given and not legend and name:  # what is counted, and in what, has to stand somewhere
        legend = not alike(name, title)
        title += f"（{unit}）" if unit and not legend and not says_unit(title, unit) else ""
    counted = w.unit or next((x for x in (w.near, of_all if w.file else "") if x and fits(x)), "")
    if counted and w.kind != "饼图" and not says_unit(title, counted) and not any(unit_of(s.name) for s in series):
        title = f"{title}（{counted}）" if title else f"单位：{counted}"
    notes = ch.notes + ([f"{'、'.join(f'「{x}」' for x in w.lost)}没有用上：能写的有 标题、{'文件、表、区域、' * bool(w.file)}数据、横轴、单位、按行、按列、全画、带表格"] if w.lost else [])
    if w.kind == "饼图" and len(ch.places) > 8:
        notes.append(f"有 {len(ch.places)} 块，太碎，换成条形图更清楚")
    elif len(series) > 6:
        notes.append(f"有 {len(series)} 组，颜色不好分，只画要比的几组更清楚")
    tops = [max((abs(v) for v in s.values if v is not None), default=0) for s in series]
    if 0 < min(tops) < max(tops) / 100:
        notes.append(f"「{series[tops.index(min(tops))].name}」比「{series[tops.index(max(tops))].name}」小太多，图里几乎看不见，分成两张图更清楚")
    axis = "" if ch.across or ch.names is None else text((0, ch.names))
    chart = Chart(w.kind, title, axis, [text(place_at(p)) for p in ch.places], cells([place_at(p) for p in ch.places]), look, series, "" if formula else _look(said, found, percent), legend, notes)
    spans = {x.code for s in ch.series for p in ch.places if there is not None and (x := there.cells[at(s, p)[0]][at(s, p)[1]]) is not None and x.what in ("number", "formula")}
    if spans and (all(map(_span_of, spans)) or all(map(_scaled, spans))):  # 41:30, and not 1.7 days; 123.5 under 万元, and not 1234567
        chart.look = min(spans, key=lambda x: (len(x), x))
    if w.kind == "饼图" and ch.share == "%" and chart.look == "General":
        chart.look = 'General"%"'  # (its names say %, its cells do not)
    chart.days = [float(value) if value is not None else None for _, value, _ in along] if look else []
    chart.title_at = series[0].name_at if not legend and title == series[0].name else ""
    chart.share = ch.share == "percent" and not found
    written = [text(at(s, p)) if there is None else (x := there.cells[at(s, p)[0]][at(s, p)[1]]) and x.formula or "" for s in ch.series for p in ch.places] if formula or there is not None else []
    chart.may_fall = bool(_FALLS.search(" ".join([title, *(s.name for s in series), *chart.places[:50]]))) or any(x[:1] == "=" and "-" in x for x in written)
    chart.own = [[axis, *(s.name for s in series)], *([x, *("" if at(s, p) in nothing else text(at(s, p)) for s in ch.series)] for x, p in zip(chart.places, ch.places))]
    return chart, nothing


def units_of(texts: list[str]) -> str:
    return "percent" if sum(x[-1:] in ("%", "％") for x in texts) * 2 > len(texts) else "number"


def _empty(rows: list[list[str]], cells: dict[tuple[int, int], None]) -> str:
    """Which words stand there for nothing."""
    words = [*dict.fromkeys(rows[r][c].strip() for r, c in cells)]
    return f"{len(cells)} 个格子里写着{''.join(f'「{x}」' for x in words[:3])}{'等' * (len(words) > 3)}，不是数"


@dataclass
class Placed:
    """A chart in a sheet."""
    chart: Chart
    look: Look
    column: int  # its upper left corner, from 0
    row: int
    where: str


def crowd(tables: list, drawn: list) -> str:
    """A word when several charts are of one table and one above it has none: perhaps not all were meant for that. tables: all, in their order; drawn: that of each chart."""
    last = max(map(tables.index, drawn), default=0)
    return "几张图画的是同一张表格，上面有表格没画：要画它，把那一行「图表：…」放在它下面" if drawn.count(tables[last]) > 1 and {*tables[:last]} - {*drawn} else ""


def beside(s: Sheet, header: bool, wide: int) -> tuple[list[Placed], set[tuple[int, int]]]:
    """The charts of a sheet: to the right of its tables with a column between, each at the height of its own table and none over another; under it all when the sheet is wider than
    a screen. With them the cells to be left empty: Excel draws words as 0. header: the first row always stays in sight; wide: all columns together, in letters."""
    out: list[Placed] = []
    empty: set[tuple[int, int]] = set()
    columns, under = max(map(len, s.rows), default=0), wide > 100 and len(s.rows) <= 40
    free = len(s.rows) + 1 if under else int(header)
    for line, t in s.charts:
        try:
            w = wish(line)
            if w.file and not w.remark:
                raise Cannot(f"新做的 Excel 里只能画它自己的表。要给「{w.file}」加图，用 edit_sheet 的 charts；要画在这里，先把数写成表格。")
            w.by_its_table()
            if t < 0:
                raise Cannot("这张工作表里没有表格，没有数可以画。图表和它的表格写在同一个“# 名字”下面，这一行放在表格下面。")
            first, count = s.tables[t]
            w.near = next((unit_line(r[0]) for r in reversed(s.rows[max(0, first - 2):first]) if len(r) == 1), "")
            rows = [r + [""] * (len(s.rows[first]) - len(r)) for r in s.rows[first:first + count]]
            chart, nothing = _drawn(rows, w, lambda r, c: not header or r + first > 0, lambda some: _cells(s.name, [(r + first, c) for r, c in some]))
        except Cannot as e:
            raise Cannot(f"「{line.strip()}」：{e}") from None
        if nothing:
            chart.notes.append(f"{_empty(rows, nothing)}：格子留空了，图里也空着")
        empty |= {(r + first, c) for r, c in nothing}
        look = sheet_look(chart)
        chart.notes += crowded(chart, look)
        column, row = 0 if under else columns + 1, free if under else max(free, first)
        free = row + math.ceil(look.down * 72 / 13.5) + 1  # (a row is 13.5 points high, or more)
        out.append(Placed(chart, look, column, row, f"，表格{'下面' if under else '右边'}，从 {column_name(column)}{row + 1} 起"))
    return out, empty


SPACES = f'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" xmlns:a="{A}"'


def anchor(p: Placed, n: int, rid: str, own: bool = False) -> str:
    """Where one of them stands. n: its number in the drawing; own: the names of its elements are not known there."""
    emu = lambda inches: round(inches * 914400)
    return (f'<xdr:oneCellAnchor{f" {SPACES}" if own else ""}><xdr:from><xdr:col>{p.column}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{p.row}</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>'
            f'<xdr:ext cx="{emu(p.look.across)}" cy="{emu(p.look.down)}"/><xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="{n}" name="图表 {n - 1}" descr="{esc(said(p.chart))}"/>'
            f'<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr><xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>{frame(rid)}</xdr:graphicFrame><xdr:clientData/></xdr:oneCellAnchor>')


def drawing(some: list[Placed]) -> str:
    """The part of a workbook that says where the charts of a sheet stand."""
    return f"{HEAD}<xdr:wsDr {SPACES}>{''.join(anchor(p, i + 1, f'rId{i}') for i, p in enumerate(some, 1))}</xdr:wsDr>"


_WITH_UNIT = re.compile(r"([-+＋−]?\d[\d,]*(?:\.\d+)?)\s*([^\d\s%％.,，。、/:：年月日号季周点时分期~～-][^\d\s]{0,4})")  # 120万元, 30 人


_WHICH = re.compile(r".*(?:规格|型号|尺寸|尺码|码数|大小|容量|含量|内存|口径|包装|版本|套餐|档位?)")  # what says which one it is, 500ml, and is seldom what a chart is for


def _is_amount(name: str, unit: str, values: list[str]) -> bool | None:
    """Do 120万元 and 30人 under this name count something? 1车间, 38码 and 3栋 are names. None: only when nothing else there does."""
    own = bare_name(name)
    if re.search(r"(?:[数额价费]|人次)$", own) or own[-1:] == "量" and not _WHICH.fullmatch(own):
        return True
    steps = [float(v.replace(",", "").replace("−", "-").replace("＋", "+")) for v in values]
    if unit in own and (not is_unit(unit) or unit == "栋" or len(steps) > 1 and all(b - a == 1 for a, b in zip(steps, steps[1:]))):
        return False
    return True if is_unit(unit) and not _WHICH.fullmatch(own) else None


def _bare_numbers(rows: list[list[str]]) -> tuple[list[list[str]], str]:
    """Columns in which every number has the same unit, without it: it goes to the name of the column; or is handed back, when all have the same one and the names are times."""
    units, sure, others = {}, {}, False
    for c in range(1, len(rows[0])):
        filled = [r[c] for r in rows[1:] if r[c] and not NOTHING.fullmatch(r[c])]
        its = [_WITH_UNIT.fullmatch(x) for x in filled]
        if its and all(its) and len({m[2] for m in its}) == 1:
            sure[c] = _is_amount(rows[0][c], its[0][2], [m[1] for m in its])
            units[c] = its[0][2]
        others = others or 2 * sum(holds(x)[0] in ("number", "percent", "formula") for x in filled) > len(filled) and not _NAMES.fullmatch(rows[0][c])
    others = others or any(sure.values())
    units = {c: u for c, u in units.items() if sure[c] or sure[c] is None and not others}
    one = next(iter(units.values()), "") if len(set(units.values())) == 1 and all(is_time(rows[0][c]) for c in units) else ""
    named = lambda x, u: x if one or u in x else f"{x}（{u}）"
    return [[named(x, units[c]) if c in units else x for c, x in enumerate(rows[0])],
            *([m[1] if c in units and (m := _WITH_UNIT.fullmatch(x)) else x for c, x in enumerate(r)] for r in rows[1:])], one


def alone(rows: list[list[str]], w: Wish, above: str = "") -> tuple[Chart, bytes]:
    """The chart of a table for a file that has no sheets, and the workbook that goes with it: what is drawn, every series a column. above: what the table is called."""
    rows, unit = _bare_numbers([[" ".join(bare(re.sub(r"<br\s*/?>", " ", x)).split()) for x in r] for r in rows])
    first, nothing = _drawn(rows, dataclasses.replace(w, unit=w.unit or unit), lambda r, c: False, lambda some: "", above=above)
    if nothing:
        first.notes.append(f"{_empty(rows, nothing)}，图里空着")
    if any(holds(x)[0] == "formula" for r in first.own[1:] for x in r[1:]):
        raise Cannot("这张图里的数是公式，Word 和 PPT 不会算。把算好的数写进去。")
    _in_its_book(first)
    first.places_look = ""
    return first, small_book(first.own, OWN_SHEET)


OWN_SHEET = "Sheet1"


def _in_its_book(c: Chart) -> None:
    """Where the workbook that goes with it holds what: the names of the rows in the first column, every series in one of its own."""
    down = range(1, len(c.places) + 1)
    for i, s in enumerate(c.series, 1):
        s.name_at, s.values_at = _cells(OWN_SHEET, [(0, i)]), _cells(OWN_SHEET, [(r, i) for r in down])
    c.places_at, c.title_at = _cells(OWN_SHEET, [(r, 0) for r in down]), ""


def _numbers(t: Any) -> tuple[Any, str]:
    """The table of a file with the numbers that it keeps as words, "1,200" and "30 元", as numbers: Excel would draw them as 0, a copy need not. And the unit of them all, if names are times."""
    rows, unit = _bare_numbers(t.rows)
    cells = [[*r] for r in t.cells]
    elsewhere = lambda c: any(k != c and not _NAMES.fullmatch(rows[0][k]) and any(x is not None and x.what in ("number", "percent", "formula") for x in (r[k] for r in t.cells[1:])) for k in range(1, len(rows[0])))
    for c in range(1, len(rows[0])):
        held = {r: holds(re.sub(r"(?<=\d) (?=\d{3}(?:\D|$))", "", rows[r][c]) if re.fullmatch(r"-?\d{1,3}(?: \d{3})+(?:\.\d+)?", rows[r][c]) else rows[r][c]) for r in range(1, len(rows)) if (x := t.cells[r][c]) is not None and x.what == "words" and not is_nothing(x)}
        meant = {r: x for r, x in held.items() if x[0] in ("number", "percent")}
        others = sum(x is not None and x.what in ("number", "percent") for x in (r[c] for r in t.cells[1:]))
        if meant and not _NAMES.fullmatch(rows[0][c]) and not (_WHICH.fullmatch(bare_name(rows[0][c])) and elsewhere(c)) and len(meant) + others > len(held) - len(meant):
            for r, (what, value, _) in meant.items():
                cells[r][c] = dataclasses.replace(t.cells[r][c], text=rows[r][c], what=what, value=float(value), code="")
        elif rows[0][c] != t.rows[0][c]:
            rows = [r[:c] + old[c:c + 1] + r[c + 1:] for r, old in zip(rows, t.rows)]
    return dataclasses.replace(t, rows=rows, cells=cells), unit


def copied(t: Any, w: Wish, where: str) -> tuple[Chart, bytes]:
    """The chart of a table in an Excel file (office_tables.Table) for a document or a slide, and the workbook that goes with it: a copy of the numbers, as exact as they are there and each
    written the way its cell writes it. where: file, sheet and area, in words."""
    t, unit = _numbers(t)
    at: list[list[tuple[int, int]]] = []

    def cells(some: list[tuple[int, int]]) -> str:
        at.append(some)
        return str(len(at) - 1)
    held = lambda key: [t.cells[r][c] for r, c in at[int(key)]] if key else []
    w.unit, w.near = w.unit or unit, t.unit
    c, nothing = _drawn(t.rows, w, lambda r, c: True, cells, t)
    unknown = lambda its: any(x is not None and x.formula and x.value is None and x.text == x.formula for x in its)
    lost = [f"「{s.name}」" if s.name[:1] not in ("", "=") else "表头" for s in c.series if unknown(held(s.values_at)) or unknown(held(s.name_at))] + [f"「{c.axis}」" if c.axis else "横轴的名字"] * unknown(held(c.places_at))
    if lost:
        raise Cannot(f"{listed(lost)}是公式，「{w.file}」里没有存算好的结果。请用户用 Excel 或 WPS 打开它，保存一次；或者把算好的数写成一张表格，这一行放在它下面。")
    along = held(c.places_at)
    if t.sheet.book.since_1904:  # a Mac's: its days are counted from another one
        c.days = [d + 1462 if d is not None and x is not None and x.what == "day" else d for d, x in zip(c.days, along)]
    notes = [f"数取自{where}"]
    if nothing:
        notes.append(f"{_empty(t.rows, nothing)}，图里空着")
    folded = len({*t.hidden} & t.sheet.folded)
    notes += [f"折叠起来的 {folded} 行明细没有画"] if folded else []
    notes += [f"有 {len(t.hidden) - folded} 行在 Excel 里是隐藏的，没有画"] if len(t.hidden) > folded else []
    notes += [f"隐藏的列没有画：{listed(t.unseen)}"] if t.unseen else []
    notes += [f"隔着空行的{'、'.join(t.rest)}没有算进来"] if t.rest else []
    notes += ["那张表没有表头，图例里只有「系列1」「系列2」"] if not t.head and len(c.series) > 1 else []
    c.notes = [*notes, *c.notes]
    _in_its_book(c)
    days = c.days if c.places_look else c.places
    return c, exact_book([[c.axis, *(s.name for s in c.series)], *([x, *(s.values[i] for s in c.series)] for i, x in enumerate(days))], (c.places_look, c.look), OWN_SHEET)


# ---------- in a document ----------

_NUMBER = re.compile(r"^(?:第[一二三四五六七八九十\d]{1,3}(?:[章节篇]|部分)|[（(][一二三四五六七八九十\d]{1,3}[)）]|[一二三四五六七八九十]{1,3}[、.．]|\d{1,2}(?:\.\d{1,2})+[、.．]?(?=\s)|\d{1,2}[)）、.．](?!\d))\s*")
_CAPTION = re.compile(r"表\s*[\d一二三四五六七八九十]{1,3}(?:\s?[-.–—]\s?\d{1,2})*(?:\s*[:：、.．]\s*|\s+)([^。；;！？]{2,40})")  # 表 1-2：各店的收支
_SAYS_NOTHING = re.compile(r"附?(?:原始)?(?:数据|明细|附[表件录]|表格?|图表?|图示|可视化|概况|总体|内容|正文)(?:分析|展示|对比|如下|一览|汇总|情况)?")


def _called(marks: dict[int, tuple[str, Any]], table: int) -> tuple[str, str]:
    """(what the table at this place of a document is called, by the line right above it or the heading that it begins; 万元, when 单位：万元 stands there)"""
    unit, above = "", table - 1
    while marks.get(above, ("",))[0] == "asked":  # a line 图表：… right above its table
        above -= 1
    for i in (above, above - 1):
        what, words = marks.get(i, ("", ""))
        if what == "head":
            title = _NUMBER.sub("", bare(words)).strip()
            return "" if _SAYS_NOTHING.fullmatch(title) else title[:40], unit
        line = bare(words[-1]).strip() if what == "words" else ""
        if not unit and (unit := unit_line(line)):
            line = bare(words[-2]).strip() if len(words) > 1 else ""
        if line or not unit:
            return m[1].strip() if (m := _CAPTION.fullmatch(line)) else "", unit
    return "", unit


Copy = Callable[[Wish], tuple[Chart, bytes]]  # the chart of a line that names an Excel file


def in_text(marks: dict[int, tuple[str, Any]], end: int, copy: Copy) -> tuple[dict[int, tuple[Chart, bytes, bool]], set[int], list[str]]:
    """The charts of a document. marks: what stands at some of its places: ("head", the words), ("words", the lines), ("table", the rows), ("asked", the line 图表：…); end: how many places it has.
    Back: the chart at each place, its workbook, and whether its numbers are to stand there as a table; the places that are empty now; what has become of each, for the model. A line belongs to a table under the same heading: another one is of
    something else, and a chart of that would say under this title what is not so."""
    drawn: dict[int, tuple[Chart, bytes, bool]] = {}
    gone, told = set(), []
    heads = [i for i in sorted(marks) if marks[i][0] == "head"]
    for start, stop in zip([-1, *heads], [*heads, end]):
        its = {what: [i for i in range(start + 1, stop) if marks.get(i, ("",))[0] == what] for what in ("table", "asked")}
        head = bare(marks[start][1]).strip() if start >= 0 else ""
        ways: dict[int, list[bool | None]] = {}
        own = {i for i in its["asked"] if takes(marks[i][1], bool(its["table"]))}  # those that take their numbers from a file
        belongs = dict(zip((i for i in its["asked"] if i not in own), whose([None if i in its["table"] else marks[i][1] if i in its["asked"] else "" for i in range(start + 1, stop) if i not in own],
                                                                             [marks[i][1] for i in its["table"]])))
        for i in its["asked"]:
            line = marks[i][1]
            try:
                w = wish(line)
                if i in own:
                    w.under = head
                    chart, book = copy(w)
                elif belongs[i] < 0:
                    raise Cannot(("这一节" if head else "这份文件") + "里没有表格，没有数可以画。把这一行放在它的表格下面；还没有表格，就先把数写成表格；数在 Excel 里的，写「文件：费用.xlsx，表：六月」。")
                else:
                    w.by_its_table()
                    at = its["table"][belongs[i]]
                    name, w.near = _called(marks, at)
                    chart, book = alone(marks[at][1], w, name)
                    ways.setdefault(at, []).append(w.table)
            except Cannot as e:
                raise Cannot(f"{f'「{head}」下面的' if head else ''}「{line.strip()}」：{e}") from None
            chart.notes += crowded(chart, paper_look(chart))
            drawn[i] = chart, book, i in own and bool(w.table)
            told.append(f"图 {len(drawn)}{f'（「{head}」下面）' if head else ''}：{chart.told()}")
        if ways and (more := crowd(its["table"], [at for at, how in ways.items() for _ in how])):
            told[-1] += f"。{more}"
        for at in (at for at, how in ways.items() if False in how and True not in how):
            over = max((i for i in range(at) if marks.get(i, ("",))[0] != "asked"), default=-1)
            gone |= {at} | {i for i in [over] if marks.get(i, ("",))[0] == "words" and len(marks[i][1]) == 1 and unit_line(bare(marks[i][1][0]))}
    return drawn, gone, told


def again_from(kind: str, title: str, table: list[list[str]], rows: list[list[str]]) -> str:
    """The line that makes this chart (table: its numbers, every series a column) of these rows, a table that stands above it in a document. "": they do not say the same."""
    number = lambda x: (float(x[:-1]) / 100 if x.endswith("%") else float(x)) if re.fullmatch(r"-?[\d.]+(?:e[-+]?\d+)?%?", x) else None
    near = lambda a, b: a is b is None or None not in (a, b) and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    names, places = table[0][1:] if table else [], [r[0] for r in table[1:]]
    values = [[number(r[i]) for r in table[1:]] for i in range(1, len(names) + 1)]
    for only in ("", "，全画", only_these(names)) if names else ():
        for way in ("", "，按列", "，按行", *(() if title else ("，标题：无", "，按列，标题：无", "，按行，标题：无"))):
            line = f"图表：{kind}" + (f"，标题：{title}" if title else "") + only + way
            try:
                c, _ = alone(rows, wish(line) or Wish())
            except Cannot:
                continue
            if c.kind == kind and c.title == title and [s.name for s in c.series] == names and c.places[:len(places)] == places and (len(c.places) == len(places) or len(places) > 100) \
                    and all(near(a, b) for s, its in zip(c.series, values) for a, b in zip(s.values, its)):
                return line
    return ""


# ---------- how Office keeps it ----------

@dataclass(frozen=True)
class Look:
    colours: tuple[str, ...]  # of the series, in their order
    ink: str  # the letters
    faint: str  # the lines behind
    paper: str  # what is behind it all
    font: str  # "" for that of the slides
    size: float  # of the letters, in points
    across: float  # of the chart, in inches
    down: float


def _hex(c: str) -> str:
    return f'<a:srgbClr val="{c}"/>'


def _of_theme(c: str) -> str:
    return f'<a:schemeClr val="{c}"/>'


def _fill(colour: str) -> str:
    return f"<a:solidFill>{colour}</a:solidFill>"


def sheet_look(c: Chart, themed: bool = False) -> Look:
    """In a sheet, as large as it needs: a line of bars or a point of a line has its own room. themed: in the colours and letters of the workbook."""
    n, m = len(c.places), 1 if "堆积" in c.kind else len(c.series)
    across, down = 6.2, 3.3
    if c.kind == "饼图":
        across, down = 5.2, 3.4 if n < 7 else 4.0
    elif "条形" in c.kind:
        down = min(24.0, max(down, 0.9 + n * (0.19 * m + 0.13)))
    else:
        across = min(14.0, max(across, 0.8 + n * (0.4 if c.kind == "折线图" else 0.17 * m + 0.25)))
    if themed:
        of_ink = lambda much: f'<a:schemeClr val="tx1"><a:lumMod val="{much}000"/><a:lumOff val="{100 - much}000"/></a:schemeClr>'
        return Look(tuple(_of_theme(f"accent{i}") for i in range(1, 7)), of_ink(65), of_ink(15), _of_theme("bg1"), "", 9, across, down)
    return Look(tuple(map(_hex, ("2F6DB5", "E07B39", "2C9FC9", "B0418B", "3F9C78", "B3261E"))), _hex("595959"), _hex("D9D9D9"), _hex("FFFFFF"), '<a:latin typeface="等线"/><a:ea typeface="等线"/>',
                9, across, down)


def paper_look(c: Chart, wide: float = 5.76, high: float = 8.7, font: str = '<a:latin typeface="Times New Roman"/><a:ea typeface="宋体"/>', themed: bool = False) -> Look:
    """In a document: at most as wide as its text, which is 14.65 cm, and as high as a page; in the letters of the text. themed: in the colours of the document."""
    look = sheet_look(c, themed)
    across = min(wide, look.across)
    return dataclasses.replace(look, font=font, across=across, down=min(high, look.down if "条形" in c.kind else min(look.down, max(2.2, across * 0.8))))


def slide_look(across: float, down: float) -> Look:
    """The colours of the slides, and letters as large as there is room: in inches."""
    return Look(tuple(_of_theme(f"accent{i}") for i in range(1, 7)), '<a:schemeClr val="tx1"><a:lumMod val="75000"/><a:lumOff val="25000"/></a:schemeClr>', _hex("D9DEE5"), _of_theme("bg1"), "",
                14 if across > 8 and down > 3.5 else 12 if across > 5 and down > 2.8 else 10.5, across, down)


def _fits(c: Chart, look: Look, gap: float) -> bool:
    """Is there room for the number at every mark?"""
    n, m = len(c.places), len(c.series)
    after, its = len(c.look.partition(".")[2].rstrip("%")), _scaled(c.look)
    said = ["00:00" if _span_of(c.look) else f"{v / its[0]:,.{its[1]}f}" if its else f"{v * 100:.{after}f}%" if c.look.endswith("%") else f"{v:,.{after}f}" for s in c.series for v in s.values if v is not None]
    if "条形" in c.kind:
        return (look.down - 0.9) / n / (m + gap * (m > 1)) >= look.size * 1.15 / 72
    return (look.across - 0.4) / n / (m + gap * (m > 1)) >= max(map(len, said), default=6) * look.size * 0.55 / 72


def _names_size(c: Chart, look: Look) -> float:
    """How large the names along the axis are. Bars that lie have theirs under each other: as large as there is room, and none is left out."""
    return max(7, min(look.size, int((look.down - 0.9) * 72 / len(c.places) / 1.35 * 2) / 2)) if "条形" in c.kind else look.size


def crowded(c: Chart, look: Look) -> list[str]:
    """For the model: too much for this place."""
    if c.kind.endswith("柱形图") and (n := len(c.places) * (1 if "堆积" in c.kind else len(c.series))) > 60:
        return [f"有 {n} 根柱子，挤在一起看不清：随时间变的换折线图，别的只画一部分"]
    return [f"有 {len(c.places)} 条，名字只能用很小的字，只画一部分更清楚"] if _names_size(c, look) < 8 else []


def xml(c: Chart, look: Look, boxed: bool = False, book: str = "", since_1904: bool = False) -> str:
    """The part of the file that holds the chart. boxed: on paper of its own, with an edge. book: the relation to its workbook."""
    pie, line, flat, stacked = c.kind == "饼图", c.kind == "折线图", "条形" in c.kind, "堆积" in c.kind
    n, m = len(c.places), len(c.series)
    known = [v for s in c.series for v in s.values if v is not None]
    gap = 180 if n <= 3 else 110 if n <= 6 else 70
    gap = gap if m == 1 or stacked else min(gap, 100)
    named = pie or bool(c.look) and m * n <= FEW and not stacked and (m == 1 or not line) and _fits(c, look, gap / 100)  # the numbers stand at the marks: then the axis with its numbers says nothing more

    def letters(size: float, bold: bool = False) -> str:
        return f'sz="{round(size * 100)}" b="{int(bold)}">{_fill(look.ink)}{look.font}'

    def words(size: float) -> str:
        return f'<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr {letters(size)}</a:defRPr></a:pPr><a:endParaRPr lang="zh-CN"/></a:p></c:txPr>'

    def colour(i: int) -> str:
        own = look.colours[i % len(look.colours)]
        return own if i < len(look.colours) else re.sub(r"<a:(\w+) (val=\"\w+\")/>", r'<a:\1 \2><a:lumMod val="60000"/></a:\1>', own)
    edge = f'<a:ln w="9525">{_fill(look.paper)}</a:ln>'

    def cached(texts: list[Any], how: str = "") -> str:
        return (f"<c:formatCode>{esc(how)}</c:formatCode>" if how else "") + f'<c:ptCount val="{len(texts)}"/>' + "".join(
            f'<c:pt idx="{i}"><c:v>{esc(x if isinstance(x, str) else f"{x:.15g}")}</c:v></c:pt>' for i, x in enumerate(texts) if x is not None and x != "")

    def labels(of: list[float | None]) -> str:
        if not named:
            return ""
        shares = [v / sum(known) for v in known] if pie and sum(known) else []
        own = "%" in c.look  # shares already: as they stand in the table, not worked out again
        how = ("0.0%" if any(0 < x < 0.05 for x in shares) else "0%") if pie and not own else c.look
        where = ("bestFit" if any(x < 0.05 for x in shares) else "outEnd") if pie else "t" if line else "outEnd"
        one = lambda where: (f'<c:numFmt formatCode="{esc(how or "General")}" sourceLinked="{int(not how)}"/><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>{words(look.size)}<c:dLblPos val="{where}"/>'
                             f'<c:showLegendKey val="0"/><c:showVal val="{int(not pie or own)}"/><c:showCatName val="{int(pie)}"/><c:showSerName val="0"/><c:showPercent val="{int(pie and not own)}"/><c:showBubbleSize val="0"/>')
        low = [i for i in range(n) if line and of[i] is not None and all(of[k] is None or of[i] < of[k] for k in (i - 1, i + 1) if 0 <= k < n)]  # there the line runs up on both sides
        return ("<c:dLbls>" + "".join(f'<c:dLbl><c:idx val="{i}"/>{one("b")}</c:dLbl>' for i in low) + one(where)
                + ('<c:separator>\n</c:separator><c:showLeaderLines val="1"/>' if pie else "") + "</c:dLbls>")
    bare = lambda x: "" if x[:1] == "=" else x  # what a formula says nobody knows here
    if c.places_look and c.places_at:
        cat = f"<c:cat><c:numRef><c:f>{esc(c.places_at)}</c:f><c:numCache>{cached(c.days, c.places_look)}</c:numCache></c:numRef></c:cat>"
    elif c.places_at:
        cat = f"<c:cat><c:strRef><c:f>{esc(c.places_at)}</c:f><c:strCache>{cached([*map(bare, c.places)])}</c:strCache></c:strRef></c:cat>"
    else:  # names that no cell holds as they are: 2024年 一季度, of two rows
        cat = f"<c:cat><c:strLit>{cached(c.places)}</c:strLit></c:cat>" if any(c.places) else ""
    series = ""
    for i, s in enumerate(c.series):
        tx = (f"<c:tx><c:strRef><c:f>{esc(s.name_at)}</c:f><c:strCache>{cached([bare(s.name)])}</c:strCache></c:strRef></c:tx>" if s.name_at else f"<c:tx><c:v>{esc(s.name)}</c:v></c:tx>") if s.name else ""
        val = f"<c:val><c:numRef><c:f>{esc(s.values_at)}</c:f><c:numCache>{cached(s.values, c.look or 'General')}</c:numCache></c:numRef></c:val>"
        if line:
            mark = (f'<c:marker><c:symbol val="circle"/><c:size val="7"/><c:spPr>{_fill(colour(i))}{edge}</c:spPr></c:marker>' if n <= 24 else '<c:marker><c:symbol val="none"/></c:marker>')
            how = f'<c:spPr><a:ln w="28575" cap="rnd">{_fill(colour(i))}<a:round/></a:ln></c:spPr>{mark}{labels(s.values)}{cat}{val}<c:smooth val="0"/>'
        elif pie:
            how = "".join(f'<c:dPt><c:idx val="{k}"/><c:bubble3D val="0"/><c:spPr>{_fill(colour(k))}<a:ln w="19050">{_fill(look.paper)}</a:ln></c:spPr></c:dPt>' for k in range(n)) + labels(s.values) + cat + val
        else:
            how = f'<c:spPr>{_fill(colour(i))}{edge if stacked else ""}</c:spPr><c:invertIfNegative val="0"/>{labels(s.values)}{cat}{val}'
        series += f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/>{tx}{how}</c:ser>'
    ids = '<c:axId val="111111111"/><c:axId val="222222222"/>'
    if pie:
        plot = f'<c:pieChart><c:varyColors val="1"/>{series}<c:firstSliceAng val="0"/></c:pieChart>'
    else:
        if line:
            plot = f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{series}<c:marker val="1"/>{ids}</c:lineChart>'
        else:
            plot = (f'<c:barChart><c:barDir val="{"bar" if flat else "col"}"/><c:grouping val="{"stacked" if stacked else "clustered"}"/><c:varyColors val="0"/>{series}'
                    f'<c:gapWidth val="{gap}"/><c:overlap val="{100 if stacked else -6 if m > 1 else 0}"/>{ids}</c:barChart>')
        none, thin, all_names = "<a:ln><a:noFill/></a:ln>", f'<a:ln w="9525">{_fill(look.faint)}</a:ln>', '<c:tickLblSkip val="1"/>' if flat else ""
        ends = [sum(s.values[k] or 0 for s in c.series[:i + 1]) for k in range(n) for i in range(m)] if stacked else known
        low, top = min(ends, default=0), max(ends, default=0)
        span = top - low if line and low > 0 and top - low < top / 6 else max(top, 0) - min(low, 0)  # Office lets the axis of a line begin near the numbers when they lie so close together
        places = min(4, max(0, -math.floor(math.log10(span * 100 / 8) + 1e-9))) if 0 < span < 1e300 else 0  # Office marks about eight steps
        steps = esc(c.look) if _span_of(c.look) or _scaled(c.look) else "0" + "." * bool(places) + "0" * places + "%" if c.look.endswith("%") else "0%" if c.share else "#,##0" if c.look and max(top, -low) >= 1000 and span >= 10 else "General"
        # a column that does not begin at 0 lies, and Office begins above it when all are nearly alike, now or after somebody has changed one. What may fall below 0 is held there only when it has to be
        together = min(map(abs, ends), default=0) > 0.75 * max(map(abs, ends), default=0)
        held = not line and (low >= 0 and (together or not c.may_fall) or top <= 0 and together)
        lowest = f'<c:{"max" if low < 0 else "min"} val="0"/>' if held else ""
        plot += (f'<c:catAx><c:axId val="111111111"/><c:scaling><c:orientation val="{"maxMin" if flat else "minMax"}"/></c:scaling><c:delete val="0"/><c:axPos val="{"l" if flat else "b"}"/>'
                 f'<c:numFmt formatCode="{esc(c.places_look or "General")}" sourceLinked="1"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="low"/><c:spPr>{thin}</c:spPr>{words(_names_size(c, look))}'
                 f'<c:crossAx val="222222222"/><c:crosses val="autoZero"/><c:auto val="{int(not c.places_look)}"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/>{all_names}<c:noMultiLvlLbl val="0"/></c:catAx>'
                 f'<c:valAx><c:axId val="222222222"/><c:scaling><c:orientation val="minMax"/>{lowest}</c:scaling><c:delete val="{int(named)}"/><c:axPos val="{"b" if flat else "l"}"/>'
                 + ("" if named else f"<c:majorGridlines><c:spPr>{thin}</c:spPr></c:majorGridlines>")
                 + f'<c:numFmt formatCode="{steps}" sourceLinked="{int(not c.look)}"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/><c:spPr>{none}</c:spPr>{words(look.size)}'
                 f'<c:crossAx val="111111111"/><c:crosses val="{"max" if flat else "autoZero"}"/><c:crossBetween val="between"/></c:valAx>')
    how = f"<a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr {letters(look.size + 2, True)}</a:defRPr></a:pPr>"
    title = "" if not c.title else (  # in a sheet it goes with the cell; a slide's workbook cannot be seen
        f'<c:title><c:tx><c:strRef><c:f>{esc(c.title_at)}</c:f><c:strCache>{cached([bare(c.title)])}</c:strCache></c:strRef></c:tx><c:overlay val="0"/><c:txPr>{how}<a:endParaRPr lang="zh-CN"/></a:p></c:txPr></c:title>' if c.title_at and not book
        else f'<c:title><c:tx><c:rich>{how}<a:r><a:rPr lang="zh-CN" {letters(look.size + 2, True)}</a:rPr><a:t>{esc(c.title)}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>')
    legend = f'<c:legend><c:legendPos val="b"/><c:overlay val="0"/>{words(look.size)}</c:legend>' if c.legend else ""
    paper = f'<c:spPr>{_fill(look.paper)}<a:ln w="9525">{_fill(look.faint)}</a:ln></c:spPr>' if boxed else "<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>"
    return (HEAD + f'<c:chartSpace xmlns:c="{C}" xmlns:a="{A}" xmlns:r="{REL}"><c:date1904 val="{int(since_1904)}"/><c:lang val="zh-CN"/><c:roundedCorners val="0"/>'
            f'<c:chart>{title}<c:autoTitleDeleted val="{int(not c.title)}"/><c:plotArea><c:layout/>{plot}<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr></c:plotArea>{legend}'
            f'<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>{paper}{words(look.size)}'
            + (f'<c:externalData r:id="{book}"><c:autoUpdate val="0"/></c:externalData>' if book else "") + "</c:chartSpace>")


def said(c: Chart) -> str:
    """The same in words, for those who cannot see it."""
    one = lambda i, s: f"{s.name}：" * (len(c.series) > 1) + "，".join(f"{r[0]} {r[i]}" for r in c.own[1:] if r[i] and r[i][0] != "=")
    words = f"{c.kind}{f'：{c.title}' if c.title else ''}。" + "；".join(one(i, s) for i, s in enumerate(c.series, 1))
    return words[:300] + ("…" if len(words) > 300 else "")


def frame(rid: str) -> str:
    """What stands in a drawing or on a slide, and points to the chart."""
    return f'<a:graphic xmlns:a="{A}"><a:graphicData uri="{C}"><c:chart xmlns:c="{C}" xmlns:r="{REL}" r:id="{rid}"/></a:graphicData></a:graphic>'
