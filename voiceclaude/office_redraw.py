"""A chart that is in a file already, with another title, of another kind, or with other numbers. One that this program has drawn, and nobody has touched since, is drawn anew. In one that somebody
else made, or has worked on, only the places are changed that have to be: its colours, its letters, its axes stay as they are. office_change.py says which chart, and what."""
from __future__ import annotations

import collections
import dataclasses
import itertools
import re
from dataclasses import dataclass, field
from typing import Callable, Iterator
from xml.etree import ElementTree as ET

from . import office, office_charts
from .office_charts import A, C, Chart, Look, Series
from .office_choice import choose, comparable, listed
from .office_edit import _attr, _Node, _plain, _put, _tree
from .office_make import HEAD, REL, esc
from .office_tables import corners
from .office_wish import ROUND, Cannot, Wish, alike

Edits = list[tuple[int, int, str]]
_OURS = re.compile(re.escape(f'{HEAD}<c:chartSpace xmlns:c="{C}" xmlns:a="{A}" xmlns:r="{REL}"><c:date1904 val="') + r'[01]"/><c:lang val="zh-CN"/><c:roundedCorners val="0"/><c:chart>')  # how office_charts.py begins: LibreOffice does it nearly so
_OUR_PLOTS = ('<c:axId val="111111111"/><c:axId val="222222222"/>', '<c:firstSliceAng val="0"/></c:pieChart><c:spPr><a:noFill/>', '<c:holeSize val="58"/></c:doughnutChart><c:spPr><a:noFill/>')
_ROUND = {"pieChart", "pie3DChart", "doughnutChart", "ofPieChart"}
_ALONG = {"barChart", "bar3DChart", "lineChart", "line3DChart", "areaChart", "area3DChart"}  # these have names along one axis and numbers along the other
# what a chart is made of, in the order that the standard gives it
_GROUP = {"bar": "barDir grouping varyColors ser dLbls gapWidth overlap serLines axId extLst", "line": "grouping varyColors ser dLbls dropLines hiLowLines upDownBars marker smooth axId extLst",
          "area": "grouping varyColors ser dLbls dropLines axId extLst"}
_SER = {"bar": "idx order tx spPr invertIfNegative pictureOptions dPt dLbls trendline errBars cat val shape extLst", "line": "idx order tx spPr marker dPt dLbls trendline errBars cat val smooth extLst",
        "area": "idx order tx spPr pictureOptions dPt dLbls trendline errBars cat val extLst"}
_PLACES = {"piled": {"outEnd": "ctr", "t": "ctr", "b": "inBase", "l": "ctr", "r": "ctr", "bestFit": "ctr"}, "bar": {"t": "outEnd", "b": "outEnd", "l": "outEnd", "r": "outEnd", "bestFit": "outEnd"},
           "line": {"outEnd": "t", "inEnd": "t", "inBase": "b", "bestFit": "t"}}  # where the number of a mark may stand: a file with another place is called broken


@dataclass
class Points:
    """The names or the numbers of a series, as the chart keeps them."""
    at: str = ""  # the cells that they come from
    code: str = ""  # how the numbers are written
    texts: list[str] = field(default_factory=list)
    numbers: bool = False
    kept: bool = False  # some programs leave it to Excel to fill them in


@dataclass
class Data:
    """What a chart shows."""
    names: list[str]
    names_at: list[str]
    places: list[str]
    places_at: str
    places_code: str  # when they are numbers or dates
    days: list[float]
    values: list[list[float | None]]
    values_at: list[str]
    code: str
    codes: list[str]  # of each series

    def low(self) -> float:
        return min((v for s in self.values for v in s if v is not None), default=0)

    def high(self) -> float:
        return max((v for s in self.values for v in s if v is not None), default=0)


HELD = ("tx", "cat", "val", "xVal", "yVal")  # what of a series stands in cells


def ours(xml: str) -> bool:
    """Did this program draw it, and has nobody saved it since? Office and WPS write it down in their own way."""
    return bool(_OURS.match(xml)) and any(x in xml for x in _OUR_PLOTS)


def _float(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        return None


class Drawn:
    """The part that holds a chart: its text, and its elements by where they stand in it."""

    def __init__(self, xml: str):
        self.xml = xml
        root = next((k for k in _tree(xml).kids if k.name == "chartSpace"), None)
        self.chart = root.kid("chart") if root else None
        self.area = self.chart.kid("plotArea") if self.chart else None
        if self.area is None:
            raise office.Unreadable("里面的图坏了，改不了")
        self.space = root
        self.p = re.match(r"<((?:[\w.-]+:)?)", xml[root.start:])[1]
        self.groups = [k for k in self.area.kids if k.name.endswith("Chart")]
        self.sers = [s for g in self.groups for s in g.kids if s.name == "ser"]
        self.ours = ours(xml)

    def raw(self, n: _Node | None) -> str:
        return self.xml[n.start:n.end] if n is not None else ""

    def words(self, n: _Node | None) -> str:
        return _plain(self.xml[n.inner:n.close]) if n is not None else ""

    def said(self, n: _Node) -> str:
        """The words of a title."""
        return "".join(self.words(t) for name in ("t", "v") for t in n.all(name))

    def val(self, n: _Node | None, default: str = "") -> str:
        return _attr(self.xml, n, "val", default) if n is not None else default

    def set(self, n: _Node, value: str, name: str = "val") -> tuple[int, int, str]:
        """The change that gives this element another val="…"."""
        tag = self.xml[n.start:n.inner]
        new, some = re.subn(rf"(\s{name}\s*=\s*)(?:\"[^\"]*\"|'[^']*')", lambda m: f'{m[1]}"{value}"', tag, count=1)
        return n.start, n.inner, new if some else re.sub(r"\s*(/?>)$", rf' {name}="{value}"\1', tag)

    def one(self, name: str, val: str) -> str:
        return f'<{self.p}{name} val="{val}"/>'

    def fit(self, xml: str) -> str:
        """An element that office_charts has written, under the names that this part uses."""
        xml = re.sub(r"(</?)c:", rf"\g<1>{self.p}", xml)
        return xml if f'xmlns:a="{A}"' in self.xml[self.space.start:self.space.inner] else re.sub(r"^<([\w.:-]+)", rf'<\1 xmlns:a="{A}"', xml, count=1)

    def again(self, n: _Node) -> str:
        """An element of a drawing, a colour, as we write it."""
        said = "".join(f' {k}="{v or w}"' for k, v, w in re.findall(r"\s(?!xmlns)([\w.-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", self.xml[n.start:n.inner]))
        return f"<a:{n.name}{said}>{''.join(map(self.again, n.kids))}</a:{n.name}>" if n.kids else f"<a:{n.name}{said}/>"

    # ---------- what it shows ----------

    def points(self, n: _Node | None) -> Points:
        ref = next((k for k in n.kids if k.name in ("strRef", "numRef", "multiLvlStrRef", "strLit", "numLit")), None) if n else None
        if ref is None:
            return Points(texts=[x] if n is not None and (x := self.words(n.kid("v"))) else [])
        kept = next((k for k in ref.kids if k.name.endswith("Cache")), ref if ref.name.endswith("Lit") else None)
        out = Points(self.words(ref.kid("f")), numbers=ref.name.startswith("num"), kept=kept is not None and any(True for _ in kept.all("pt")))
        if kept is None:
            return out
        out.code = self.words(kept.kid("formatCode"))
        levels = [{int(_attr(self.xml, p, "idx", "0")): " ".join(self.words(p.kid("v")).split()) for p in level.kids if p.name == "pt"} for level in [k for k in kept.kids if k.name == "lvl"] or [kept]]
        count = max([int(x) if (x := self.val(kept.kid("ptCount"))).isdigit() else 0, *(i + 1 for i in levels[0])])
        if count > 100_000:
            raise office.Unreadable("里面的图坏了，改不了")
        out.texts = [levels[0].get(i, "") for i in range(count)]
        for over in levels[1:]:
            now = ""
            for i, x in enumerate(out.texts):
                now = over.get(i, now)
                out.texts[i] = f"{now} {x}".strip()
        return out

    def data(self, cells: Callable[[str], Points | None] | None = None) -> Data:
        """cells: what stands in these cells now, for a chart in a workbook."""
        def of(n: _Node | None) -> Points:
            its = self.points(n)
            return cells(its.at) or its if cells and its.at and not its.kept else its
        names = [of(s.kid("tx")) for s in self.sers]
        values = [of(s.kid("val")) for s in self.sers]
        places = next((x for s in self.sers if (x := of(s.kid("cat"))).texts), Points())
        size = max((len(x.texts) for x in values), default=0)
        texts = places.texts or [str(i + 1) for i in range(size)]
        days = [_float(x) or 0.0 for x in texts] if places.numbers and all(_float(x) is not None for x in texts) else []
        if days:
            texts = office._points(ET.fromstring(f'<x xmlns:c="{C}"><c:numLit><c:formatCode>{esc(places.code or "General")}</c:formatCode><c:ptCount val="{len(texts)}"/>'
                                                 + "".join(f'<c:pt idx="{i}"><c:v>{esc(x)}</c:v></c:pt>' for i, x in enumerate(texts)) + "</c:numLit></x>"))[0][:len(texts)] if len(texts) <= office.MAX_PLACES else texts
        return Data([" ".join(x.texts) for x in names], [x.at for x in names], texts, places.at, (places.code or "General") if days else "", days,
                    [[_float(x.texts[i]) if i < len(x.texts) else None for i in range(max(size, len(texts)))] for x in values], [x.at for x in values], next((x.code for x in values if x.code), ""),
                    [x.code for x in values])

    def kind(self) -> str:
        return office._chart(ET.fromstring(self.xml))[0]

    def colour(self, n: _Node | None) -> str:
        """Of a line, or of what is filled with one; "" when Office chooses it."""
        fill = next((k for k in (n.kids if n else ()) if k.name in ("solidFill", "gradFill", "pattFill")), None)
        its = next((c for c in fill.kids if c.name.endswith("Clr")), None) if fill and fill.name == "solidFill" else next((c for x in ("gs", "fgClr") for g in fill.all(x) for c in g.kids if c.name.endswith("Clr")), None) if fill else None
        return self.again(its) if its is not None else ""

    def letters(self, look: Look) -> Look:
        """The look of what is written anew: in the letters that the chart has. Office leaves those of the whole chart empty often enough, and says at the legend and at the axes how they are."""
        some = [how for n in (self.space, self.chart.kid("legend"), *(k for k in self.area.kids if k.name.endswith("Ax"))) if n is not None and n.kid("txPr") and (how := next(n.kid("txPr").all("defRPr"), None)) is not None]
        if not some:
            return look
        size = next((x for how in some if (x := _attr(self.xml, how, "sz")).isdigit() and int(x)), "")
        ink = next((x for how in some if (x := self.colour(how))), "")
        fonts = next((x for how in some if (x := "".join(self.again(k) for k in how.kids if k.name in ("latin", "ea")))), "")
        return dataclasses.replace(look, size=int(size) / 100 if size else look.size, ink=ink or look.ink, font=fonts)


# ---------- its title ----------

def titled(xml: str, title: str) -> str:
    """The chart with this title, in the letters that its title has had; "": without one."""
    d = Drawn(xml)
    old, off, edits = d.chart.kid("title"), d.chart.kid("autoTitleDeleted"), []
    first = d.chart.kids[0].start
    behind = old.end if old is not None else first
    edits.append(d.set(off, str(int(not title))) if off is not None else (behind, behind, d.one("autoTitleDeleted", str(int(not title)))))
    if not title:
        return _put(xml, edits + ([(old.start, old.end, "")] if old is not None else []))

    def new(style: str, inner: str, body: str = "<a:bodyPr/>") -> str:
        """style: the attributes of its letters; inner: their colour and font."""
        return d.fit(f'<c:tx><c:rich>{body}<a:lstStyle/><a:p><a:pPr><a:defRPr{style}>{inner}</a:defRPr></a:pPr><a:r><a:rPr lang="zh-CN"{style}>{inner}</a:rPr><a:t>{esc(title)}</a:t></a:r></a:p></c:rich></c:tx>')
    rich = old.kid("tx", "rich") if old is not None else None
    runs = [(p, r) for p in (rich.kids if rich else ()) if p.name == "p" for r in p.kids if r.name in ("r", "fld")]
    if runs:  # the first words of it are changed, all others go
        p, r = runs[0]
        t = r.kid("t")
        if t is None:
            raise office.Unreadable("里面的图坏了，改不了")
        tag = re.match(r"<([^\s/>]+)[^>]*?(?=\s*/?>)", d.raw(t))
        edits.append((t.start, t.end, f"{tag[0]}>{esc(title)}</{tag[1]}>"))
        edits += [(k.start, k.end, "") for k in p.kids if k is not r and k.name in ("r", "fld", "br")] + [(k.start, k.end, "") for k in rich.kids if k.name == "p" and k is not p]
        return _put(xml, edits)
    if old is not None:  # it was that of a cell, or of the only series; or it has no words
        its = old.kid("txPr") or rich
        how = next(its.all("defRPr"), None) if its is not None else None
        style = "".join(f' {k}="{v}"' for k, v in ((k, _attr(xml, how, k)) for k in ("sz", "b", "i", "u")) if v) if how is not None else ""
        inner = "".join(d.again(k) for k in how.kids if k.name in ("solidFill", "latin", "ea", "cs")) if how is not None else ""
        words = new(style, inner, "".join(d.again(k) for k in its.kids if k.name == "bodyPr") if its is not None and its.kid("bodyPr") else "<a:bodyPr/>")
        tx = old.kid("tx")
        if old.end == old.inner:  # <c:title/>
            return _put(xml, edits + [(old.start, old.end, f"<{d.p}title>{words}</{d.p}title>")])
        edits.append((tx.start, tx.end, words) if tx is not None else (old.inner, old.inner, words))
        return _put(xml, edits + [(k.start, k.end, "") for k in old.kids if k.name == "txPr"])
    look = d.letters(Look((), "", "", "", "", 0, 0, 0))
    words = new((f' sz="{round(look.size * 100) + 200}"' if look.size else "") + ' b="1"', (f"<a:solidFill>{look.ink}</a:solidFill>" if look.ink else "") + look.font)
    edits.insert(0, (first, first, f"<{d.p}title>{words}{d.one('overlay', '0')}</{d.p}title>"))  # (before the other one: both may go to the same place)
    held = d.area.kid("layout", "manualLayout")
    if held is not None and (y := held.kid("y")) is not None and (_float(d.val(y)) or 0) < 0.12:  # what is drawn was put where the title comes now
        edits.append((held.start, held.end, ""))
    return _put(xml, edits)


# ---------- its kind ----------

def _as_ours(data: Data, kind: str, legend: bool = False) -> Chart:
    return Chart(kind, "", "", data.places, data.places_at or "x", data.places_code, [Series(n, v, a or "x", b or "x") for n, v, a, b in zip(data.names, data.values, data.names_at, data.values_at)],
                 data.code or "General", legend, [], days=data.days, may_fall=data.low() < 0)


def _with_our_pen(data: Data, kind: str, look: Look, legend: bool = False) -> Drawn:
    """The same numbers as this program would draw them in a new chart, without a title."""
    return Drawn(office_charts.xml(_as_ours(data, kind, legend), look))


def _whole(data: Data, kind: str = "饼图") -> None:
    """Cannot: what no pie can show, and no ring."""
    known = [v for v in data.values[0] if v is not None] if data.values else []
    if any(v < 0 for v in known):
        raise Cannot(f"有负数，{kind}画不了。换成柱形图或者条形图。")
    if known and not any(known):
        raise Cannot(f"要画的数都是 0，画不成{kind}。")
    if known and "%" in data.code and abs((whole := sum(known) * 100) - 100) > 3:
        raise Cannot(f"这几个百分比加起来是 {whole:.4g}%，不是一个整体的几份，画成{kind}会变成别的百分比。换成条形图。")


def _filled(data: Data, kind: str) -> None:
    """Cannot: what no area can show."""
    if len(data.places) < 2:
        raise Cannot(f"{kind}要有好几处才画得出来，这张图只有一处。换成柱形图。")
    if holes := [f"{p}的「{name}」" if name else p for name, its in zip(data.names, data.values) for p, v in zip(data.places, its) if v is None]:
        raise Cannot(f"{listed(holes, 4)}没有数，{kind}画到那里会掉到 0。换成折线图，那里就断开；或者先把数补上。")
    if "堆积" in kind and len(data.values) > 1 and data.low() < 0:
        raise Cannot(f"有负数，{kind}叠不起来。换成折线图或柱形图。")


def of_kind(xml: str, kind: str, look: Look, only: list[str] = [], cells: Callable[[str], Points | None] | None = None, w: Wish = Wish()) -> tuple[str, list[str]]:
    """The chart as another one of our kinds, and what there is to say of that. only: the names of the series that it is to keep; w: which of them are columns and which are lines.
    Cannot: why not. look: how this program would draw it there."""
    d = Drawn(xml)
    if "＋" in kind and only:
        only = [*only, *(x for x in (*w.bars, *w.lines) if x not in only)]
    d = fewer(d, only, cells) if only else _only_these(d, {*range(len(d.sers))})
    now, notes = d.kind(), []
    names = {g.name for g in d.groups}
    if "＋" in kind:
        return _mixed(d, cells, kind, w, d.letters(look), notes), notes
    if kind == "散点图":
        its = [x for x in d.data(cells).names if x]
        raise Cannot(f"换不成散点图：它要两组数，一组横着，一组竖着。照这张图的数另画一张「图表：散点图，横轴：{its[0] if len(its) > 1 else '甲'}，纵轴：{its[1] if len(its) > 1 else '乙'}」，再把这张删掉，写「删图：…」。")
    if d.ours and len(d.groups) == 2 and names <= _ALONG and sum(k.name == "valAx" for k in d.area.kids) == 2 and not comparable(d.data(cells).names, ["%" in x for x in d.data(cells).codes]):
        its = d.data(cells).names
        raise Cannot(f"这张是{now}，左右两个刻度数的不是一种东西，换成{kind}没法比。只画其中一种就可以，写「数据：{its[0]}，换成{kind}」。")
    if len(d.groups) != 1 and not (d.ours and names <= _ALONG) or not names <= _ROUND | _ALONG or not d.sers:
        raise Cannot(f"这张是{now}，换不成别的种类{'：两种图合在一起，换成一种就分不清了' if len(d.groups) > 1 else ''}。照它的数另画一张「图表：…」，再把它删掉，写「删图：…」。")
    round_ = kind in ROUND
    if not only and (round_ or names <= _ROUND):  # a pie shows its first series only: those without numbers would come to light
        d = _without_empty(d, d.data(cells))
    g, data = d.groups[0], d.data(cells)
    m = len(d.sers)
    if round_ and m > 1:
        raise Cannot(f"{kind}只能画一组数，这张图有 {m} 组：{listed(data.names)}。写「数据：{data.names[0] or '其中一组'}」选一组，或者换成堆积柱形图。")
    if round_:
        _whole(data, kind)
    if "面积" in kind:
        _filled(data, kind)
    if "堆积" in kind and m == 1:
        notes.append("图里只有一组数，堆不堆积看上去一样")
    if len(data.places) > 8 and round_:
        notes.append(f"有 {len(data.places)} 块，太碎，条形图更清楚")
    look = d.letters(look)
    if d.ours or round_ != (g.name in _ROUND):
        notes += office_charts.crowded(_as_ours(data, kind), look) if kind == "圆环图" else []
        return (_redrawn if d.ours else _made_anew)(d, data, kind, look), notes
    if round_:
        return _among_round(d, g, kind == "圆环图", look), notes
    return _along(d, g, data, kind, notes, d.letters(Look((), "", "", "", "", 0, 0, 0)).ink), notes


def _which(names: list[str], said: list[str]) -> list[int]:
    """Which of the series are called so."""
    out: list[int] = []
    for x in said:
        its = [i for i, n in enumerate(names) if n == x] or [i for i, n in enumerate(names) if alike(x, n)]
        if len(its) != 1:
            raise Cannot(f"这张图里{'有好几组都像' if its else '没有'}「{x}」：它画的是{listed([n for n in names if n]) or '没有名字的一组数'}。要加别的数，写「更新数」和从哪里取：「表：第 1 张」「文件：…」。")
        out += its
    return out


def fewer(d: Drawn, only: list[str], cells: Callable[[str], Points | None] | None = None) -> Drawn:
    """With nothing but these series."""
    return _only_these(d, {*_which(d.data(cells).names, only)})


_AREA = re.compile(r"(?:'((?:[^']|'')*)'|([^,(!']+))!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)")


def _one_by_one(ref: str) -> tuple[str, list[tuple[int, int]]] | None:
    """The sheet and each of the cells of 'Sheet1'!$B$2:$B$5, or of several such areas of one sheet. None: something else is named there."""
    found = [*_AREA.finditer(ref)] if len(ref) <= 20_000 else []
    areas = [a for m in found if (a := corners(m[3]))]
    if not found or len(areas) < len(found) or len({m[1] or m[2] for m in found}) > 1 or re.sub(r"[(),\s]", "", _AREA.sub("", ref)) or sum((a[2] - a[0] + 1) * (a[3] - a[1] + 1) for a in areas) > 100_000:
        return None
    return found[0][1].replace("''", "'") if found[0][1] else found[0][2].strip(), [(r, c) for a in areas for r in range(a[0], a[2] + 1) for c in range(a[1], a[3] + 1)]


def at_places(d: Drawn, keep: list[int], count: int) -> Drawn | None:
    """With nothing but these of the places along its axis, or of its points: what it shows there stays as it is, and the cells of the others are not taken any more. None: its numbers do not stand cell by cell."""
    if {g.name for g in d.groups} - _ROUND - _ALONG - {"scatterChart"} or any(True for x in ("datalabelsRange", "pivotSource", "multiLvlStrRef") for _ in d.space.all(x)):
        return None
    now: dict[int, int] = {i: k for k, i in enumerate(keep)}
    edits: Edits = []

    def of_these(n: _Node | None, i: str) -> Edits:
        """What belongs to one of the places: this is it."""
        return [] if n is None or not i.isdigit() or now.get(int(i)) == int(i) else [d.set(n, str(now[int(i)]), "idx" if n.name == "pt" else "val")] if int(i) in now else [((n if n.name == "pt" else n.up).start, (n if n.name == "pt" else n.up).end, "")]
    for s in d.sers:
        for n in [*(k for k in s.kids if k.name in ("cat", "val", "xVal", "yVal")), *(k for e in s.kids if e.name == "errBars" for k in e.kids if k.name in ("plus", "minus"))]:
            ref = next((k for k in n.kids if k.name in ("strRef", "numRef", "strLit", "numLit")), None)
            size = len(d.points(n).texts)
            if ref is None or n.name in ("plus", "minus") and size == 1:  # (the same for all)
                continue
            if ref.name.endswith("Ref"):
                at = _one_by_one(d.words(ref.kid("f")))
                if at is None or len(at[1]) != count or size > count:
                    return None
                f = ref.kid("f")
                edits.append((f.inner, f.close, esc(office_charts._cells(at[0], [at[1][i] for i in keep]))))
            kept = ref if ref.name.endswith("Lit") else next((k for k in ref.kids if k.name.endswith("Cache")), None)
            for k in kept.kids if kept is not None else ():
                edits += [d.set(k, str(len(keep)))] if k.name == "ptCount" else of_these(k, _attr(d.xml, k, "idx", "0")) if k.name == "pt" else []
        for k in [*s.kids, *(k for own in s.kids if own.name == "dLbls" for k in own.kids)]:
            edits += of_these(k.kid("idx"), d.val(k.kid("idx"))) if k.name in ("dPt", "dLbl") else []
    legend = d.chart.kid("legend")
    for k in legend.kids if legend is not None and d.groups[0].name in _ROUND else ():
        edits += of_these(k.kid("idx"), d.val(k.kid("idx"))) if k.name == "legendEntry" else []
    return Drawn(_put(d.xml, edits))


def _without_empty(d: Drawn, data: Data) -> Drawn:
    """Without the series that have no numbers, if any has some."""
    return _only_these(d, {i for i, x in enumerate(data.values) if any(v is not None for v in x)} or {*range(len(data.values))})


def _only_these(d: Drawn, keep: set[int]) -> Drawn:
    stay = {id(s.up) for i, s in enumerate(d.sers) if i in keep}
    bare = [g for g in d.groups if id(g) not in stay] if stay else []  # 柱 + 折线, and only one of the two is wanted
    if len(keep) == len(d.sers) and not bare:
        return d
    edits: Edits = [(s.start, s.end, "") for i, s in enumerate(d.sers) if i not in keep and id(s.up) in stay] + [(g.start, g.end, "") for g in bare]
    if bare:
        edits += _axes_left(d, [g for g in d.groups if id(g) in stay], bare)
    legend = d.chart.kid("legend")
    return Drawn(_put(d.xml, edits + [(k.start, k.end, "") for k in (legend.kids if legend else ()) if k.name == "legendEntry"]))


def _axes_left(d: Drawn, stay: list[_Node], away: list[_Node]) -> Edits:
    """The axes that only these groups had go with them. Where the names were written at theirs, the others get those."""
    ids = lambda some: [d.val(k) for g in some for k in g.kids if k.name == "axId"]
    axes = {d.val(k.kid("axId")): k for k in d.area.kids if k.name.endswith("Ax")}
    mine = [x for x in dict.fromkeys(ids(stay)) if x in axes]
    gone, edits = [x for x in dict.fromkeys(ids(away)) if x in axes and x not in mine], []
    said = lambda x: axes[x].name in ("catAx", "dateAx") and d.val(axes[x].kid("delete"), "0") in ("0", "false")
    names, shown = next((x for x in mine if axes[x].name in ("catAx", "dateAx") and not said(x)), ""), next((x for x in gone if said(x)), "")
    count, other = (axes.get(d.val(axes[x].kid("crossAx"))) if x else None for x in (names, shown))
    if count is not None and other is not None:
        edits = [d.set(k, shown) for g in stay for k in g.kids if k.name == "axId" and d.val(k) == names] + [d.set(axes[shown].kid("crossAx"), d.val(count.kid("axId")))]
        edits += [d.set(k, shown if k.name == "crossAx" else d.val(other.kid(k.name)) or d.val(k)) for k in count.kids if k.name in ("crossAx", "axPos", "crosses")]
        gone = [*(x for x in gone if x != shown), names]
    return edits + [(axes[x].start, axes[x].end, "") for x in gone]


def _redrawn(d: Drawn, data: Data, kind: str, look: Look, new: Drawn | None = None, order: list[int] | None = None) -> str:
    """One of ours that nobody has touched: as if it had been drawn like this from the beginning. Its title and its paper stay. new: it is drawn already; order: which of the old series each of its own is."""
    title, old = d.chart.kid("title"), d.chart.kid("legend")
    unsaid = title is not None and bool(data.names[0]) and not alike(data.names[0].partition("（")[0], d.said(title))  # what is counted has to stand somewhere
    legend = kind == "圆环图" or kind != "饼图" and (len(d.sers) > 1 or (unsaid if d.groups[0].name in _ROUND else old is not None))
    new = new or _with_our_pen(data, kind, look, legend)
    edits: Edits = [(d.area.start, d.area.end, _with_the_old(new, d, new.area, order))]
    if old is not None:
        edits.append((old.start, old.end, new.raw(new.chart.kid("legend"))))
    elif legend:
        edits.append((d.area.end, d.area.end, new.raw(new.chart.kid("legend"))))
    return _put(d.xml, edits)


def _with_the_old(new: Drawn, d: Drawn, n: _Node, order: list[int] | None = None) -> str:
    """What office_charts has written, with the names, the places and the numbers of the chart that is there as they stand in it."""
    old = d.sers if order is None else [d.sers[i] for i in order]
    edits = [(k.start, k.end, d.raw(s.kid(k.name))) for s, to in zip(old, new.sers) for k in to.kids if k.name in ("tx", "cat", "val")]
    text = _put(new.xml, [e for e in edits if n.start <= e[0] and e[1] <= n.end])
    return text[n.start:n.end + len(text) - len(new.xml)]


def _made_anew(d: Drawn, data: Data, kind: str, look: Look) -> str:
    """Between a pie and one that has axes there is little that both have: what is drawn is written as in a new chart. The title and the letters stay."""
    new, g = _with_our_pen(data, kind, look), d.groups[0]
    raw = _with_the_old(new, d, new.groups[0])
    legend, edits = d.chart.kid("legend"), _flat_ground(d)
    if kind in ROUND:
        if legend is not None:  # that says the names already
            raw = raw.replace('<c:showCatName val="1"/>', '<c:showCatName val="0"/>')
        elif kind == "圆环图":
            edits.append((d.area.end, d.area.end, d.fit(new.raw(new.chart.kid("legend")))))
        edits += [(k.start, k.end, "") for k in d.area.kids if k.name in ("catAx", "valAx", "dateAx", "dTable")]
        edits += [(k.start, k.end, "") for k in (legend.kids if legend else ()) if k.name == "legendEntry"]
    else:
        axes = [new.raw(k) for k in new.area.kids if k.name.endswith("Ax")]
        edits += [(g.end, g.end, "".join(map(d.fit, axes)))]
        if legend is not None and len(d.sers) == 1 and (d.chart.kid("title") is not None or not data.names[0]):
            edits.append((legend.start, legend.end, ""))
    edits.append((g.start, g.end, d.fit(raw)))
    return _put(d.xml, edits + _by_itself(d))


def _by_itself(d: Drawn) -> Edits:
    """What is drawn has another shape now, or needs room for names: Office finds the place for it, not somebody's hand."""
    held = d.area.kid("layout", "manualLayout")
    return [(held.start, held.end, "")] if held is not None else []


def _flat_ground(d: Drawn) -> Edits:
    """Without the room and the walls of a chart in three dimensions."""
    return [(k.start, k.end, "") for k in d.chart.kids if k.name in ("view3D", "floor", "sideWall", "backWall")] + [(k.start, k.end, "") for k in d.area.kids if k.name == "serAx"]


_AXIS = "axId scaling delete axPos majorGridlines minorGridlines title numFmt majorTickMark minorTickMark tickLblPos spPr txPr crossAx crosses crossesAt "
_AXES = {"valAx": f"{_AXIS}crossBetween majorUnit minorUnit dispUnits extLst", "catAx": f"{_AXIS}auto lblAlgn lblOffset tickLblSkip tickMarkSkip noMultiLvlLbl extLst",
         "dateAx": f"{_AXIS}auto lblOffset baseTimeUnit majorUnit majorTimeUnit minorUnit minorTimeUnit extLst"}


def _mixed(d: Drawn, cells: Callable[[str], Points | None] | None, kind: str, w: Wish, look: Look, notes: list[str]) -> str:
    """Some of its series as columns, the others as lines, with an axis of their own at the right when they count something else. w: which are which, when that is said."""
    data = d.data(cells)
    names, m = data.names, len(d.sers)
    if not d.sers or not {g.name for g in d.groups} <= _ALONG or len(d.groups) > 1 and not d.ours:
        raise Cannot(f"这张是{d.kind()}，换不成{kind}。照它的数另画一张「图表：{kind}，…」，再把它删掉，写「删图：…」。")
    if m < 2:
        raise Cannot(f"{kind}要两组数，这张图只有{f'「{names[0]}」' if names[0] else ''}一组。")
    if "" in names or len({*names}) < m:
        raise Cannot("这张图里有的组没有名字，或者名字一样，分不清哪一组画成折线。请用户先在 Office 里给它们起名字。")
    if len(d.groups) > 1 and not (w.bars or w.lines):  # it is one already: they stay what they are
        w = dataclasses.replace(w, lines=[n for n, s in zip(names, d.sers) if s.up.name.startswith("line")], second=w.second if w.second is not None else sum(k.name == "valAx" for k in d.area.kids) > 1)
    elif len(d.groups) > 1 and w.bars and w.lines:  # and so does what the line does not name
        named = {*_which(names, w.bars), *_which(names, w.lines)}
        w = dataclasses.replace(w, lines=[*w.lines, *(n for i, (n, s) in enumerate(zip(names, d.sers)) if i not in named and s.up.name.startswith("line"))])
    said = lambda v, code: "" if v is None else f"{v * 100:.15g}%" if "%" in code else f"{v:.15g}"
    rows = [["", *names], *([f"第 {i + 1} 处", *(said(x[i], code) for x, code in zip(data.values, data.codes))] for i in range(len(data.places)))]
    its = choose(rows, Wish(kind=kind, only=[*names], bars=[names[i] for i in _which(names, w.bars)], lines=[names[i] for i in _which(names, w.lines)], second=w.second, by="列", all=True))
    lines = sorted(c - 1 for c in its.lines)
    order = [*(i for i in range(m) if i not in lines), *lines]
    c, book = _as_ours(data, kind, True), d.space.kid("externalData") is not None
    c.series = [dataclasses.replace(c.series[i], line=i in lines) for i in order]
    c.look = next((data.codes[i] for i in order if i not in lines and data.codes[i]), "") or "General"
    side = lambda line: office_charts._side([dataclasses.replace(s, name_at="" if book else data.names_at[i]) for s, i in zip(c.series, order) if s.line == line])
    if its.two:
        c.may_fall = any(v < 0 for i in order if i not in lines for v in data.values[i] if v is not None)
        (c.up, c.up_at), c.other = side(False), office_charts.Side(next((data.codes[i] for i in lines if data.codes[i]), "") or "General", False, *side(True))
    notes.append(f"{listed([names[i] for i in lines])}画成折线{'，刻度在右边' if its.two else ''}，别的画成柱子")
    new = Drawn(office_charts.xml(c, look))
    if d.ours:
        return _redrawn(d, data, kind, look, new, order)
    ink = d.letters(Look((), "", "", "", "", 0, 0, 0)).ink
    parts = [Drawn(_along(x, x.groups[0], x.data(cells), way, more, ink)) for some, way, more in (({*order} - {*lines}, kind.partition("＋")[0], notes), ({*lines}, "折线图", [])) for x in [_only_these(d, some)]]
    a, b = parts
    ax, count = (next(k for k in a.area.kids if k.name in some) for some in (("catAx", "dateAx"), ("valAx",)))
    group, edits = b.groups[0], []
    ids: Edits = []
    if its.two:
        free = (str(x) for x in itertools.count(333333333) if str(x) not in d.xml)
        to = {a.val(ax.kid("axId")): next(free), a.val(count.kid("axId")): next(free)}
        ids = [b.set(k, to[b.val(k)]) for k in group.kids if k.name == "axId" and b.val(k) in to]

        def axis(n: _Node, **new: str) -> str:
            pieces = {**{k.name: a.raw(k) for k in n.kids}, "axId": a.one("axId", to[a.val(n.kid("axId"))]), "crossAx": a.one("crossAx", to[a.val(n.kid("crossAx"))]), "majorGridlines": "", "minorGridlines": "", "title": "", "extLst": "", **new}
            return f"<{a.p}{n.name}>{''.join(pieces.get(x, '') for x in _AXES[n.name].split())}</{a.p}{n.name}>"
        title = next((k.kid("title") for k in new.area.kids if k.name == "valAx" and new.val(k.kid("axPos")) == "r"), None)
        plain = f"<{a.p}scaling>{a.one('orientation', 'minMax')}</{a.p}scaling>"
        beside = axis(count, scaling=plain, delete=a.one("delete", "0"), axPos=a.one("axPos", "r"), title=a.fit(new.raw(title)) if title is not None else "", crosses=a.one("crosses", "max"), crossesAt="", majorUnit="", minorUnit="", dispUnits="",
                      numFmt=f'<{a.p}numFmt formatCode="{esc(c.other.look)}" sourceLinked="0"/>', tickLblPos=a.one("tickLblPos", "nextTo"))
        end = max(k.end for k in a.area.kids if k.name.endswith("Ax"))
        edits.append((end, end, beside + axis(ax, delete=a.one("delete", "1"))))
    else:
        edits += _ends(a, count, _reach([data.values[i] for i in lines]), notes, "折线", ("max", "min"))
    raw = _put(b.xml, ids)[group.start:group.end + sum(len(x) - (q - p) for p, q, x in ids)]
    edits.append((a.groups[0].end, a.groups[0].end, raw))
    if a.chart.kid("legend") is None:
        edits.append((a.area.end, a.area.end, a.fit(new.raw(new.chart.kid("legend")))))
    return _put(a.xml, edits + _by_itself(a) * its.two)


def _among_round(d: Drawn, g: _Node, ring: bool, look: Look) -> str:
    """A ring, or a pie in three dimensions, as a flat pie, or either as a ring: each piece keeps its colour."""
    edits, legend = _flat_ground(d), d.chart.kid("legend")
    keep = [k for k in g.kids if k.name in ("varyColors", "ser", "dLbls", "firstSliceAng") or k.name == "extLst" and not ring]
    if ring:  # what is written at a piece stands on it, and has no other place there; a name is too long for that
        shows = any(d.val(k) in ("1", "true") for n in g.all("dLbls") for x in ("showVal", "showPercent") for k in n.all(x))
        names = [k for n in g.all("dLbls") for k in n.all("showCatName") if d.val(k) in ("1", "true")] if shows else []
        if legend is None:
            new = Drawn(office_charts.xml(_as_ours(d.data(), "圆环图"), look))
            edits.append((d.area.end, d.area.end, d.fit(new.raw(new.chart.kid("legend")))))
        inner = [(k.start, k.end, "") for k in g.all("dLblPos")] + [d.set(k, "0") for k in names]
    else:
        inner = []
    body = "".join(_put(d.xml, its)[k.start:k.end + sum(len(x) - (b - a) for a, b, x in its)] for k in keep for its in [[e for e in inner if k.start <= e[0] and e[1] <= k.end]])
    name = "doughnutChart" if ring else "pieChart"
    return _put(d.xml, [*edits, (g.start, g.end, f"<{d.p}{name}>{body}{d.one('holeSize', '58') if ring else ''}</{d.p}{name}>")])


_INSIDE = ("ctr", "inEnd", "inBase")
_NEUTRAL = re.compile(r'<a:(?:(?:schemeClr val="(?:bg|tx|lt|dk)\d"|prstClr val="(?:white|black)"|sysClr)|srgbClr val="([\da-fA-F]{6})")')


def _labels(d: Drawn, n: _Node, how: str, ink: str = "") -> str:
    """The numbers at the marks, at places where the new kind may have them. ink: of the other letters."""
    edits: Edits = []
    g = n.up if n.up.name.endswith("Chart") else n.up.up
    in_marks = g.name.startswith("area") or g.name.startswith("bar") and d.val(g.kid("grouping")) in ("stacked", "percentStacked")  # when nothing is said of their place
    for own in (n, *(k for k in n.kids if k.name == "dLbl")):
        at = own.kid("dLblPos")
        if how == "area":  # they stand in it, and have no other place there
            edits += [(at.start, at.end, "")] if at is not None else []
            continue
        now = _PLACES[how].get(d.val(at), d.val(at))
        if (d.val(at) in _INSIDE if at is not None else in_marks) and not (how == "piled" or how == "bar" and now in _INSIDE):  # white on a column, and now on the paper
            fill = next((k for x in ("defRPr", "rPr") for r in (own.kid("txPr").all(x) if own.kid("txPr") else ()) for k in r.kids if k.name == "solidFill"), None)
            its = _NEUTRAL.match(d.colour(fill.up)) if fill is not None else None
            if its and (its[1] is None or max(rgb := [int(its[1][i:i + 2], 16) for i in (0, 2, 4)]) - min(rgb) < 24):
                edits.append((fill.start, fill.end, f'<a:solidFill xmlns:a="{A}">{ink}</a:solidFill>' if ink else ""))
        if at is not None and (to := _PLACES[how].get(d.val(at))):
            edits.append(d.set(at, to))
        elif at is None and how == "line" and (shows := next((k for k in own.kids if k.name.startswith("show")), None)) is not None:  # Office would put them beside the points, on the line
            edits.append((shows.start, shows.start, d.one("dLblPos", "t")))
    return _put(d.xml, edits)[n.start:n.end + sum(len(x) - (b - a) for a, b, x in edits)]


def _along(d: Drawn, g: _Node, data: Data, kind: str, notes: list[str], letters: str) -> str:
    """Among columns, bars, lines and areas: the marks change, and what is written at them and around them stays. letters: their colour."""
    line, area, flat, piled = kind == "折线图", "面积" in kind, "条形" in kind, "堆积" in kind
    to, was_flat = "line" if line else "area" if area else "bar", d.val(g.kid("barDir")) == "bar"
    same, how = g.name.startswith(to), to if line or area else "piled" if piled else "bar"
    n, m = len(data.places), len(d.sers)

    def put(order: str, pieces: dict[str, list[str]]) -> str:
        return "".join(x for name in order.split() for x in pieces.get(name, ()))

    def series(s: _Node) -> str:
        pieces: dict[str, list[str]] = {}
        thin = kind == "面积图" and m > 1  # one lies over the other: they have to let it be seen
        away = {"shape", "spPr"} if same and thin else {"shape"} if same else {"shape", "dPt", "extLst", "invertIfNegative", "pictureOptions", "marker", "smooth", "spPr"}
        for k in s.kids:
            if k.name == "trendline" and piled:
                notes.append("堆积图放不了趋势线，去掉了")
            elif k.name in _SER[to].split() and k.name not in away:
                pieces.setdefault(k.name, []).append(_labels(d, k, how, letters) if k.name == "dLbls" else d.raw(k))
        if not same or thin:
            ink = d.colour(s.kid("spPr", "ln")) or d.colour(s.kid("marker", "spPr")) if g.name.startswith("line") else d.colour(s.kid("spPr"))
            if area and not piled:
                ink = re.sub(r"<a:alpha\b[^>]*/>", "", ink) or _by_place(s, d)
            fill = f"<a:solidFill>{ink}</a:solidFill>" if ink else ""
            if line:
                pieces["spPr"] = [d.fit(f'<c:spPr><a:ln w="28575" cap="rnd">{fill}<a:round/></a:ln></c:spPr>')]
                pieces["marker"] = [d.fit(f'<c:marker><c:symbol val="circle"/><c:size val="6"/>{f"<c:spPr>{fill}</c:spPr>" if fill else ""}</c:marker>' if n <= 24 else '<c:marker><c:symbol val="none"/></c:marker>')]
                pieces["smooth"] = [d.one("smooth", "0")]
            elif area and ink:
                edge = f'<a:ln w="19050">{fill}</a:ln>' if thin else ""
                pieces["spPr"] = [d.fit(f"<c:spPr>{fill if piled else f'<a:solidFill>{office_charts._through(ink, 40 if thin else 55)}</a:solidFill>'}{edge}</c:spPr>")]
            elif not area:
                pieces["spPr"] = [d.fit(f"<c:spPr>{fill}</c:spPr>")] if fill else []
                pieces["invertIfNegative"] = [d.one("invertIfNegative", "0")]
        return d.xml[s.start:s.inner] + put(_SER[to], pieces) + d.xml[s.close:s.end]
    pieces: dict[str, list[str]] = {"ser": [*map(series, d.sers)], "axId": [d.raw(k) for k in g.kids if k.name == "axId"][:2], "grouping": [d.one("grouping", "stacked" if piled else "standard" if line or area else "clustered")],
                                    "varyColors": [d.raw(g.kid("varyColors")) if same and g.kid("varyColors") else d.one("varyColors", "0")], "dLbls": [_labels(d, k, how, letters) for k in g.kids if k.name == "dLbls"]}
    if line:
        pieces["marker"] = [d.one("marker", "1")]
    elif not area:
        gap, over = g.kid("gapWidth"), g.kid("overlap")
        pieces["barDir"] = [d.one("barDir", "bar" if flat else "col")]
        pieces["gapWidth"] = [d.raw(gap) if gap is not None else d.one("gapWidth", "100")]
        pieces["overlap"] = [d.one("overlap", "100")] if piled else [d.raw(over)] if over is not None and d.val(over) != "100" else [d.one("overlap", "-6")] if m > 1 else []
    edits = _flat_ground(d) + [(g.start, g.end, f"<{d.p}{to}Chart>{put(_GROUP[to], pieces)}</{d.p}{to}Chart>")]
    names, count = (next((k for k in d.area.kids if k.name in some), None) for some in (("catAx", "dateAx"), ("valAx",)))
    if names is None or count is None:
        raise office.Unreadable("里面的图坏了，改不了")
    if flat != was_flat:
        edits += _turned(d, names, count, flat) + _by_itself(d)
    share, both = d.val(g.kid("grouping")) == "percentStacked", ("max", "min") if line or data.low() < 0 else ("max",)
    if share:  # it went from 0 to 100%, and so did its ends and its steps
        fixed = [k for k in (count.kid("scaling").kids if count.kid("scaling") else ()) if k.name in both] + [k for k in count.kids if k.name in ("majorUnit", "minorUnit")]
        edits += [(k.start, k.end, "") for k in fixed]
        notes += ["纵轴原来按百分比定好了刻度，改成自动"] * bool(fixed)
    else:
        edits += _ends(d, count, _reach(data.values, "bar" if piled else ""), notes, "叠起来的数" if piled else "数", both)
    if not line:
        edits += _from_zero(d, count, data, notes, "面积" if area else "柱子")
        if (cross := count.kid("crossBetween")) is not None and d.val(cross) != (where := "midCat" if area else "between"):
            edits.append(d.set(cross, where))
        elif cross is None and area:
            end = max(k.end for k in count.kids if k.name in ("crossAx", "crosses", "crossesAt"))
            edits.append((end, end, d.one("crossBetween", "midCat")))
    look = count.kid("numFmt")
    if share and look is not None and "%" in _attr(d.xml, look, "formatCode") and "%" not in data.code:  # its axis went to 100%
        edits.append((look.start, look.end, f'<{d.p}numFmt formatCode="{esc(data.code or "General")}" sourceLinked="0"/>'))
    return _put(d.xml, edits)


def _turned(d: Drawn, names: _Node, count: _Node, flat: bool) -> Edits:
    """The axes of bars that lie: the names at the left, the first of them on top; and back."""
    edits: Edits = []
    for axis, side in ((names, "l" if flat else "b"), (count, "b" if flat else "l")):
        if (at := axis.kid("axPos")) is not None:
            edits.append(d.set(at, side))
        body = next((b for k in ("tx", "txPr") if (x := axis.kid("title", k)) for b in x.all("bodyPr")), None)
        if body is not None:  # the title of the axis runs along it
            edits.append(d.set(body, "-5400000" if side == "l" else "0", "rot"))
        body = next(axis.kid("txPr").all("bodyPr"), None) if axis.kid("txPr") else None
        if body is not None and _attr(d.xml, body, "rot") not in ("", "-60000000", "0"):  # names that stood askew
            edits.append(d.set(body, "-60000000", "rot"))
    way = names.kid("scaling", "orientation")
    scaling = names.kid("scaling")
    if way is not None:
        edits.append(d.set(way, "maxMin" if flat else "minMax"))
    elif scaling is not None and flat:
        edits.append((scaling.start, scaling.end, f"<{d.p}scaling>{d.one('orientation', 'maxMin')}</{d.p}scaling>") if scaling.end == scaling.inner else (scaling.inner, scaling.inner, d.one("orientation", "maxMin")))
    cross = count.kid("crosses")
    if cross is not None:
        edits.append(d.set(cross, "max" if flat else "autoZero"))
    elif flat and count.kid("crossesAt") is None and (to := count.kid("crossAx")) is not None:
        edits.append((to.end, to.end, d.one("crosses", "max")))
    return edits


def _reach(values: list[list[float | None]], piled: str = "") -> tuple[float, float]:
    """How far the marks go, down and up. piled: "bar": one on the other, those below 0 on their own; "line": the same with all of them."""
    lines = [[v for v in x if v is not None] for x in itertools.zip_longest(*values)]
    if piled == "bar":
        some = [sum(v for v in x if (v > 0) == up) for x in lines for up in (True, False)]
    else:
        some = [y for x in lines for y in (itertools.accumulate(x) if piled else x)]
    return min(some, default=0), max(some, default=0)


def _ends(d: Drawn, count: _Node, now: tuple[float, float], notes: list[str], said: str, which: tuple[str, ...] = ("max", "min"), was: tuple[float, float] | None = None) -> Edits:
    """Where the number axis ends, and its steps, somebody has set by hand: they go when they do not fit what is drawn. said: 新的数; was: how far the marks went before, when they have other numbers now."""
    scaling, away = count.kid("scaling"), []
    for k in scaling.kids if scaling is not None else ():
        x = _float(d.val(k))
        if k.name not in which or x is None:
            continue
        if now[1] > x if k.name == "max" else now[0] < x:
            away.append(k)
            notes.append(f"纵轴原来{'最高' if k.name == 'max' else '最低'}只到 {d.val(k)}，{said}在外面，改成自动")
        elif k.name == "max" and was and 0 < now[1] < x / 5 <= was[1]:
            away.append(k)
            notes.append(f"纵轴原来最高到 {d.val(k)}，{said}最大才 {now[1]:.6g}，改成自动")
    step, top = _float(d.val(count.kid("majorUnit"))), max(map(abs, now))
    if not away and step and step > 0 and top and (scaling is None or scaling.kid("logBase") is None) and not 0.4 <= top / step <= 60:
        away.append(count.kid("majorUnit"))
        notes.append(f"纵轴原来每 {d.val(away[0])} 一格，和{said}不配，改成自动")
    return [(k.start, k.end, "") for k in dict.fromkeys(away + [k for k in count.kids if away and k.name in ("majorUnit", "minorUnit")])]


def _from_zero(d: Drawn, count: _Node, data: Data, notes: list[str], what: str) -> Edits:
    """Columns that do not begin at 0 lie. A line may have begun higher, by hand; or Office would let them, when they are nearly alike."""
    scaling = count.kid("scaling")
    if scaling is None or data.low() < 0 or scaling.kid("logBase") is not None:
        return []
    low = scaling.kid("min")
    if low is not None:
        if (_float(d.val(low)) or 0) <= 0:
            return []
        notes.append(f"纵轴原来从 {d.val(low)} 开始，改成从 0 开始：{what}要从 0 画起")
        return [d.set(low, "0")]
    if data.low() <= 0.75 * data.high() or d.groups[0].name.startswith("bar"):
        return []
    zero = d.one("min", "0")
    if scaling.end == scaling.inner:
        return [(scaling.start, scaling.end, f"<{d.p}scaling>{zero}</{d.p}scaling>")]
    return [(scaling.close, scaling.close, zero)]


# ---------- its numbers ----------

def with_numbers(xml: str, chart: Chart, look: Look, own: bool, cells: Callable[[str], Points | None] | None = None, chosen: bool = False) -> tuple[str, list[str]]:
    """The chart with the names and numbers of this one, which is of the kind that it is, and what there is to say of that. Each series keeps its look by its name, else by its place.
    own: the numbers are in a workbook that belongs to the chart, and not in the cells of the file; chosen: the line says which series it wants."""
    d = Drawn(xml)
    if own and any(True for _ in d.space.all("datalabelsRange")):
        raise Cannot("这张图的标签取自它自己那张小表的格子，换了数就对不上。请用户在 Office 里右键点图，选「编辑数据」。")
    if not d.sers or not {g.name for g in d.groups} <= _ROUND | _ALONG | ({"scatterChart"} if d.ours else set()):
        raise Cannot(f"这张是{d.kind()}，它的数不是一个名字一个数，换不了。照新的数另画一张「图表：…」，再把它删掉，写「删图：…」。")
    look = d.letters(look)
    if "＋" in chart.kind and not d.ours:  # only its names and numbers are taken over, by their names
        chart = dataclasses.replace(chart, kind="柱形图")
    was, now, old = d.data(cells), [s.name for s in chart.series], d.chart.kid("legend")
    new = Drawn(office_charts.xml(dataclasses.replace(chart, legend=chart.kind != "饼图" and (old is not None or len(now) > 1)), look, book="rId1" if own else ""))
    gone = [x for x in was.names if x and x not in now]
    left = listed([f"「{x}」" for x in gone])
    notes = [f"图里去掉了{left}" if chosen else f"新的数里没有{left}，图里去掉了"] if gone and (len(now) < len(was.names) or any(x in now for x in was.names)) else []
    notes += [f"多画了{listed([f'「{x}」' for x in more])}"] if (more := [x for x in now if x and x not in was.names]) and any(x in now for x in was.names if x) else []
    legend: Edits = []
    if d.groups[0].name in _ALONG and old is None and len(now) > 1 >= len(d.sers):
        legend = [(d.area.end, d.area.end, d.fit(new.raw(new.chart.kid("legend"))))]
        notes.append("原来没有图例，现在有几组，加了一个")
    if d.ours:
        if old is not None and new.chart.kid("legend") is not None:
            legend = [(old.start, old.end, new.raw(new.chart.kid("legend")))]
        return _put(xml, [(d.area.start, d.area.end, new.raw(new.area)), *_named_by(d, was, chart, new), *legend]), notes
    mine = _matched(d, was, chart, new)
    edits = [*legend, *_named_by(d, was, chart, new), *((s.start, s.end, "") for s in d.sers if s not in [m for m, _ in mine if m is not None])]
    places = _moved(was.places, chart.places)
    last, used = d.sers[-1], {d.colour(s.kid("spPr")) or d.colour(s.kid("spPr", "ln")) or _by_place(s, d) for s in d.sers}
    fresh, colours = "", _inks(look, used)
    top = max((int(x) for s in d.sers if (x := d.val(s.kid("idx"))).isdigit()), default=0)
    for k, (s, to) in enumerate(mine):
        if s is not None:
            edits.append((s.start, s.end, _series(d, s, new, to, places, k if len(d.groups) == 1 else None, None, look, notes, len(was.places))))
        else:
            top += 1
            ink = "" if not (d.colour(last.kid("spPr")) or d.colour(last.kid("spPr", "ln"))) and _accent(top) not in used else next(colours, "")
            used.add(ink or _accent(top))
            fresh += _series(d, last, new, to, {}, k, (top, ink), look, notes, 0)
    if fresh:
        edits.append((last.end, last.end, fresh))
    if len(mine) != len(d.sers) or was.places != chart.places and d.groups[0].name in _ROUND:
        edits += [(k.start, k.end, "") for k in (old.kids if old else ()) if k.name == "legendEntry"]
    edits += _axes(d, was, chart, new, [((s or last).up, chart.series[k].values) for k, (s, _) in enumerate(mine)], notes)
    return _put(xml, edits), [*dict.fromkeys(notes)]


def _named_by(d: Drawn, was: Data, chart: Chart, new: Drawn) -> Edits:
    """A title that goes with the cell of a series' name goes with the new one."""
    ref = d.chart.kid("title", "tx", "strRef")
    if ref is None or len(chart.series) != 1 or (at := d.words(ref.kid("f"))) not in was.names_at or not at:
        return []
    its = new.sers[0].kid("tx", "strRef")
    return [(ref.start, ref.end, d.fit(new.raw(its)))] if its is not None else []


def _matched(d: Drawn, was: Data, chart: Chart, new: Drawn) -> list[tuple[_Node | None, _Node]]:
    """For each new series the old one whose look it takes; None for one more than there were."""
    left = dict(enumerate(d.sers))
    same = {k: next((i for i in left if was.names[i] and was.names[i] == s.name), None) for k, s in enumerate(chart.series)}
    taken = [i for i in same.values() if i is not None]
    if len(d.groups) > 1:
        if None in same.values() or len({*taken}) != len(left):
            raise Cannot(f"这张图把两种图合在一起，新的数要和原来的对得上名字才能换：原来画的是{listed(was.names)}，新的是{listed([s.name for s in chart.series])}。")
        return [(left[same[k]], s) for k, s in enumerate(new.sers)]
    rest = iter([i for i in left if i not in taken])
    return [(left[i] if i is not None else None, s) for k, s in enumerate(new.sers) for i in [same[k] if same[k] is not None else next(rest, None)]]


def _moved(was: list[str], now: list[str]) -> dict[int, int]:
    """Where each of the places is now; of those that are gone nothing. When none of the old names is left, a place stays where it was."""
    free: dict[str, list[int]] = collections.defaultdict(list)
    for i, x in reversed([*enumerate(now)]):
        free[x].append(i)
    its = {i: free[x].pop() for i, x in enumerate(was) if free.get(x)}  # (1月, 2月, 1月, 2月: the first of them is the first)
    return its or {i: i for i in range(min(len(was), len(now)))}


_darker = lambda c: re.sub(r"<a:(\w+) (val=\"\w+\")/>", r'<a:\1 \2><a:lumMod val="60000"/></a:\1>', c)


def _accent(i: int) -> str:
    """The colour that Office gives to a series, or to a piece, that has none of its own."""
    own = f'<a:schemeClr val="accent{i % 6 + 1}"/>'
    return own if i < 6 else _darker(own)


def _by_place(s: _Node, d: Drawn) -> str:
    return _accent(int(x)) if (x := d.val(s.kid("idx"))).isdigit() and int(x) < 1000 else ""


def _inks(look: Look, used: set[str]) -> Iterator[str]:
    """The colours that nothing has yet. used may grow."""
    return (c for c in (*look.colours, *map(_darker, look.colours)) if c not in used)


def _painted(d: Drawn, s: _Node, ink: str) -> Edits:
    """One more series looks like this one, but is of this colour; "": of the one that Office gives it."""
    if not ink:
        return []
    fills = lambda n: [k for k in n.kids if k.name in ("solidFill", "gradFill", "pattFill")] if n is not None else []
    own, line = s.kid("spPr"), s.up.name.startswith("line")
    its = (fills(s.kid("spPr", "ln")) if line else fills(own)) or fills(s.kid("spPr", "ln"))
    dots = [f for n in (s.kid("marker", "spPr"), s.kid("marker", "spPr", "ln")) for f in fills(n)]
    fill = f"<a:solidFill>{ink}</a:solidFill>"
    if its:
        return [(f.start, f.end, fill.replace(">", f' xmlns:a="{A}">', 1)) for f in its + dots]
    text = d.fit(f'<c:spPr><a:ln w="28575" cap="rnd">{fill}<a:round/></a:ln></c:spPr>' if line else f"<c:spPr>{fill}</c:spPr>")
    behind = s.kid("tx") or s.kid("order")
    return [(own.start, own.end, text)] if own is not None else [(behind.end, behind.end, text)]


def _series(d: Drawn, s: _Node, new: Drawn, to: _Node, places: dict[int, int], order: int | None, more: tuple[int, str] | None, look: Look, notes: list[str], had: int) -> str:
    """This series with the names and numbers of the new one. places: where its marks are now; more: it is one more, with this number and this colour, and looks like this one otherwise; had: how many places there were."""
    pieces = {k.name: new.raw(k) for k in to.kids if k.name in ("tx", "cat", "val")}
    edits: Edits = []
    behind = s.kid("order")
    for name in ("tx", "cat", "val"):
        old = s.kid(name)
        text = d.fit(pieces[name]) if name in pieces else ""
        if old is not None:
            edits.append((old.start, old.end, text))
        elif text and name == "tx" and behind is not None:
            edits.append((behind.end, behind.end, text))
        elif text and name == "cat" and s.kid("val") is not None:
            edits.append((s.kid("val").start, s.kid("val").start, text))
    if more:
        edits.append(d.set(s.kid("idx"), str(more[0])))
        edits += _painted(d, s, more[1])
        edits += [(k.start, k.end, "") for k in s.kids if k.name in ("dPt", "extLst", "trendline", "errBars")]
    if order is not None:
        edits.append(d.set(behind, str(order)))
    count = len(new.points(to.kid("val")).texts)
    if not more:
        edits += _marks(d, s, places, count, look, had)
        for k in s.kids:
            if k.name == "errBars" and (k.kid("plus") or k.kid("minus")):
                edits.append((k.start, k.end, ""))
                notes.append("误差线是照原来的数写的，去掉了")
    labels = s.kid("dLbls")
    for k in labels.kids if labels is not None else ():
        i = int(x) if k.name == "dLbl" and (x := d.val(k.kid("idx"))).isdigit() else None
        if i is None:
            continue
        if k.kid("tx") is not None and not more:
            notes.append("图上有手写的数字标签，换了数就不对了，改成照实显示")
        if more or i not in places or k.kid("tx") is not None:
            edits.append((k.start, k.end, ""))
        elif places[i] != i:
            edits.append(d.set(k.kid("idx"), str(places[i])))
    return _put(d.xml, edits)[s.start:s.end + sum(len(x) - (b - a) for a, b, x in edits)]


def _marks(d: Drawn, s: _Node, places: dict[int, int], count: int, look: Look, had: int) -> Edits:
    """The marks that have a look of their own go with their names; where all the pieces of a pie had one, a new piece gets one too."""
    own = {int(d.val(k.kid("idx"))): k for k in s.kids if k.name == "dPt" and d.val(k.kid("idx")).isdigit()}
    edits: Edits = []
    for i, k in own.items():
        if i not in places:
            edits.append((k.start, k.end, ""))
        elif places[i] != i:
            edits.append(d.set(k.kid("idx"), str(places[i])))
    if own and s.up.name in _ROUND and all(i in own for i in range(had)) and (want := [i for i in range(count) if i not in {places[i] for i in own if i in places}]):
        rest = _inks(look, {d.colour(k.kid("spPr")) for i, k in own.items() if i in places})
        like = next((k for i, k in own.items() if i in places), next(iter(own.values())))
        end = max(k.end for k in own.values())
        for i in want:
            ink = next(rest, "")
            text = _put(d.xml, [d.set(like.kid("idx"), str(i))] + [(k.start, k.end, "") for k in like.kids if k.name in ("explosion", "extLst")]  # (one that is pulled out is so by itself)
                        + [(k.start, k.end, f'<a:solidFill xmlns:a="{A}">{ink}</a:solidFill>') for k in (like.kid("spPr").kids if like.kid("spPr") and ink else ()) if k.name in ("solidFill", "gradFill", "pattFill")])
            edits.append((end, end, text[like.start:like.end + len(text) - len(d.xml)]))
    return edits


def _axes(d: Drawn, was: Data, chart: Chart, new: Drawn, now_in: list[tuple[_Node, list[float | None]]], notes: list[str]) -> Edits:
    """How the numbers are written at the axis and at the marks, and how far the axis goes, where that does not fit any more. now_in: the new numbers of each series, and the group that draws it."""
    edits: Edits = []
    counts = [k for k in d.area.kids if k.name == "valAx"]
    share, now = "%" in was.code, "%" in chart.look
    ours = next((new.raw(k.kid("numFmt")) for k in new.area.kids if k.name == "valAx" and k.kid("numFmt")), "")
    for k in counts if share != now and len(d.groups) == 1 else ():
        if (look := k.kid("numFmt")) is not None and ours:
            edits.append((look.start, look.end, d.fit(ours)))
    for n in (x for g in d.groups for x in g.all("dLbls")) if share != now and len(d.groups) == 1 else ():
        for look in n.all("numFmt"):
            if ("%" in _attr(d.xml, look, "formatCode")) != now and "%" not in (_attr(d.xml, look, "formatCode") if d.val(n.kid("showPercent")) == "1" else ""):
                edits.append((look.start, look.end, f'<{d.p}numFmt formatCode="{esc(chart.look or "General")}" sourceLinked="0"/>'))
    for k in counts:
        its = [g for g in d.groups if d.val(k.kid("axId")) in [d.val(x) for x in g.kids if x.name == "axId"]]
        if not its or any(d.val(g.kid("grouping")) == "percentStacked" for g in its):
            continue
        how = lambda g: "" if d.val(g.kid("grouping")) != "stacked" else "bar" if g.name.startswith("bar") else "line"
        now_, was_ = ([_reach(values, how(g)) for g in its for values in [[x for one, x in some if one is g]]] for some in (now_in, [(s.up, x) for s, x in zip(d.sers, was.values)]))
        edits += _ends(d, k, (min(x for x, _ in now_), max(x for _, x in now_)), notes, "新的数", was=(min(x for x, _ in was_), max(x for _, x in was_)))
    if not chart.days:
        edits += [e for k in d.area.kids if k.name == "dateAx" for e in _of_names(d, k)]
    return edits


def _of_names(d: Drawn, k: _Node) -> Edits:
    """An axis of days, with names on it now: as such it would count them as days, from 1900 on."""
    keep = "".join(d.set(x, "1")[2] if x.name == "auto" else d.raw(x) for x in k.kids if x.name not in ("baseTimeUnit", "majorUnit", "majorTimeUnit", "minorUnit", "minorTimeUnit"))
    return [(k.start, k.end, f"<{d.p}catAx>{keep}</{d.p}catAx>")]


def once_more(d: Drawn, cells: Callable[[str], Points | None]) -> tuple[str, str]:
    """The chart with what stands in its cells now, and what of it is not known here: "", "公式" that have no result yet, "两层" names."""
    edits, unknown = [], ""
    title = d.chart.kid("title", "tx")
    for n in [*([title] if title is not None else []), *(k for s in d.sers for k in s.kids if k.name in HELD)]:
        ref = next((k for k in n.kids if k.name in ("strRef", "numRef")), None)
        if ref is None or ref.kid("f") is None:
            unknown = unknown or "两层" * (n.kid("multiLvlStrRef") is not None)
            continue
        was, now = d.points(n), cells(d.words(ref.kid("f")))
        if now is None:
            unknown = "公式"
            continue
        counts = n.name in ("val", "yVal") or n.name in ("cat", "xVal") and now.numbers
        same = lambda a, b: a == b or (x := _float(a)) is not None and x == _float(b)
        if was.kept and ref.name == ("numRef" if counts else "strRef") and len(was.texts) == len(now.texts) and all(map(same, was.texts, now.texts)):
            continue
        kept, what = next((k for k in ref.kids if k.name.endswith("Cache")), None), "num" if counts else "str"
        code = (d.words(kept.kid("formatCode")) if kept is not None and ref.name == "numRef" else "") or now.code or "General"
        points = "".join(f'<c:pt idx="{i}"><c:v>{esc(x)}</c:v></c:pt>' for i, x in enumerate(now.texts) if x and (not counts or _float(x) is not None))
        edits.append((ref.start, ref.end, d.fit(f"<c:{what}Ref><c:f>{esc(d.words(ref.kid('f')))}</c:f><c:{what}Cache>" + (f"<c:formatCode>{esc(code)}</c:formatCode>" if counts else "")
                                                + f'<c:ptCount val="{len(now.texts)}"/>{points}</c:{what}Cache></c:{what}Ref>')))
    return _put(d.xml, edits), unknown
