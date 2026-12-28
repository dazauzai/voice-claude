"""Changes to charts that are in an Excel, Word or PowerPoint file already: the line "改图：第 3 页的图，换成折线图" (office_order.py reads it) finds its chart, whoever has made it. Only the parts of that
chart are written anew (office_redraw.py), and what shows it gets a few words changed; all others stay as they are, byte for byte. When it is not clear which chart is meant, or what cannot be done with it, the
whole of it is refused."""
from __future__ import annotations

import contextlib
import dataclasses
import logging
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator
from xml.etree import ElementTree as ET

from . import office, office_add, office_charts, office_edit, office_into, office_redraw, office_room
from .office import column_name
from .office_add import rels_part
from .office_charts import Chart, Look
from .office_choice import listed
from .office_edit import _attr, _Node
from .office_into import Rows
from .office_make import REL, esc, literal
from .office_order import CAN, Order, order
from .office_redraw import Drawn, Points
from .office_tables import Area, Cell, corners, named, within
from .office_wish import Cannot, Unknown, Wish, alike

log = logging.getLogger(__name__)

_OURS = {"面积图": "折线图", "圆环图": "饼图", "复合饼图": "饼图"}  # how the numbers of others are chosen: as for the kind that is most like them


@dataclass
class Shown:
    """A chart of the file, and where it is."""
    part: str  # that holds it
    host: str  # that shows it
    rid: str
    frame: _Node  # all of that which is there for it
    page: int  # which slide, which sheet, which block of the text; from 0
    where: str  # 第 3 页「各店情况」
    called: list[str]  # by what else it may be called: its slide, its heading, what stands under it, its sheet
    kind: str = ""
    title: str = ""
    ours: bool | None = None  # what is told of it to those who cannot see it was written by this program
    names: list[str] = field(default_factory=list)  # of its series
    places: list[str] = field(default_factory=list)
    modern: bool = False  # of the kinds that came with Office 2016, which are kept in another way
    number: str = ""  # 2-1, of 图 2-1 各店销售额
    box: tuple[float, float] | None = None  # where its middle is, on a slide

    def said(self) -> str:
        return f"{self.where}的{self.kind}{f'「{self.title}」' if self.title else f'（画的是 {listed(self.names, 3)}）' if any(self.names) else ''}"


_N = rf"[{office_into._DIGITS}]{{1,4}}|\d{{1,3}}"
_KINDS = (("条形图", r"条形|横条|横向柱形?|横向柱状"), ("柱形图", r"柱形?|柱状|column|bar"), ("折线图", r"折线|曲线|line"), ("复合饼图", "复合饼"), ("饼图", r"饼形?|饼状|pie"), ("圆环图", r"圆环|环形|环状|doughnut"), ("面积图", "面积|area"),
          ("散点图", "散点|scatter"), ("气泡图", "气泡"), ("雷达图", "雷达|radar"), ("股价图", "股价"), ("曲面图", "曲面"), ("＋", "组合|混合|双轴"), ("瀑布图", "瀑布"), ("树状图", "树状"), ("旭日图", "旭日"), ("漏斗图", "漏斗"), ("箱形图", "箱[形线]"),
          ("直方图", "直方"), ("地图", "地"))
_KIND = re.compile(rf"(百分比堆[积叠]|堆[积叠])?[式型]?的?(?:{'|'.join(f'({words})' for _, words in _KINDS)})(?:统计|\s?chart|)(?:图表?|(?<=chart)|(?<=bar)|(?<=line)|(?<=pie))", re.I)
_NTH = re.compile(rf"第\s*({_N})\s*[张个幅]\s*(?=图|chart|堆|百分比|{'|'.join(words for _, words in _KINDS)})|(?:^|(?<=[\s的里上，,]))图表?\s?(\d{{1,2}}(?:[-.–—]\d{{1,2}})?)(?!\d)", re.I)
_ALONE = re.compile(rf"第\s*({_N})\s*[张个幅]\s*$")
_PILED = re.compile(r"(?:百分比)?堆[积叠][式型]?的?(?=\s*(?:(?:那|这)?一?[张个幅]?\s*图|(?:那|这)?一?[张个幅]?\s*$))")
_LAST = re.compile(r"最后(?:面的?)?一?[张个幅]\s*(?=图|$)")
_ON = re.compile(rf"(?:(?:工作)?表|sheet)\s*({office_into._QUOTE})|({office_into._QUOTE})\s*(?:这|那)?一?[张个]?\s*(?:工作)?表", re.I)
_SIDES = (("左", 0, min), ("右", 0, max), ("上", 1, min), ("下", 1, max))
_SAYS_NOTHING = re.compile(r"(?:在|的|里面?|上面?|[下后旁底][面边]?|之?下|中|那|这|该|一|唯一|[张个幅页处]|图表?|图形|文件|文档|报告|幻灯片|演示文稿|(?:工作)?表|位置|[。，,；;、：:.＋+]|word|excel|ppt|chart|slide|page|the|on|in|of|at)+", re.I)
_DRAWS = re.compile(r"[（(]画的是(?:[^（）()]|[（(][^（）()]*[）)])*[）)]")  # (the second kind: 金额（元）)
_AROUND = re.compile(r"^(?:关于|叫做?|名为|标题(?:是|为|叫)?|画着?)|的?(?:那|这)?一?[张个幅]?(?:图表?|图形|\s?chart)?的?$", re.I)


class Same(Cannot):
    """The chart is already as the line wants it."""


class _Changes:
    """Changes to one file. f: how the charts of its kind are put in; it knows the tables that are there."""
    main = ""

    def __init__(self, f: Any):
        self.f, self.pack = f, f.pack
        self.out: dict[str, str | bytes | None] = {}  # the parts that are new, or say something else; None: gone
        self.types: list[tuple[str, str]] = []
        self.edits: dict[str, list[tuple[int, int, str]]] = {}  # of the parts that show them
        self.gone: list[Shown] = []
        self.pointing: dict[str, set[tuple[str, str]]] | None = None
        self.all: list[Shown] = []
        for t in self.charts():
            self.known(t)
            self.all.append(t)

    # ---------- what is there ----------

    def charts(self) -> Iterator[Shown]:
        raise NotImplementedError

    def on(self, host: str, xml: str) -> Iterator[tuple[_Node, str, str, bool, _Node]]:
        """The charts that a part shows: what points to it, its id, its part, whether it is of a new kind, the tree."""
        rels = self.pack.rels(host)
        for n in office_edit._tree(xml).all("chart"):
            rid = _attr(xml, n, "id")
            kind, part = rels.get(rid, ("", ""))
            if kind not in ("chart", "chartEx") or part not in self.pack.names:
                continue
            up = n
            while up is not None and up.name != "Fallback":  # a copy for older programs
                up = up.up
            if up is None:
                yield n, rid, part, kind == "chartEx", n

    def known(self, t: Shown) -> None:
        """Fills in what the chart itself says."""
        try:
            t.kind, t.title, table, _, _ = office._chart(ET.fromstring(self.text(t.part)))
            t.names, t.places = table[0][1:] if table else [], [r[0] for r in table[1:]]
            if not t.modern:
                d = Drawn(self.text(t.part)).data(self.cells(t))
                t.names, t.places = d.names, d.places
        except (*office.BROKEN, Cannot):
            t.kind = t.kind or "图"

    def text(self, part: str) -> str:
        now = self.out.get(part)
        return now if isinstance(now, str) else self.f.text(part)

    def list(self, some: list[Shown] | None = None) -> str:
        some = self.all if some is None else some
        said = [f"第 {self.all.index(t) + 1} 张图在{t.said()}" for t in some]
        return "；".join(said[:12]) + (f"；还有 {len(said) - 12} 张" if len(said) > 12 else "")

    # ---------- which one ----------

    def pick(self, o: Order) -> Shown:
        """The one that the line means. Cannot: there are several, or none."""
        if not self.all:
            raise Cannot(f"这份 {self.main} 里没有图。要加一张，写「图表：柱形图，标题：…」。")
        some, rest = self.all, o.which if any(f"「{t.title}」" == o.which.strip() for t in self.all) else _bare(o.which)
        words: list[str] = []

        def none(what: str) -> Cannot:
            return Cannot(f"{what}。文件里有 {len(self.all)} 张图：{self.list()}。")

        def quoted(m: re.Match) -> str:
            words.append(m[0][1:-1].strip())
            return " "
        if m := re.match(rf"\s*第\s*({_N})\s*[张个幅]\s*图表?\s*在", rest):  # 第 2 张图在表「费用」里: as the list of them has it
            some, rest = self.nth(some, m[1], False, none), rest[m.end():]
        if m := _DRAWS.search(rest):
            some, rest = [t for t in some if m[0] in t.said()] or some, rest[:m.start()] + " " + rest[m.end():]
        if m := _ON.search(rest):
            some, rest = self.on_sheet((m[1] or m[2])[1:-1].strip(), some, none), rest[:m.start()] + " " + rest[m.end():]
        rest = re.sub(office_into._QUOTE, quoted, rest)
        nth = _NTH.search(rest)
        rest = _NTH.sub(" ", rest, count=1) if nth else rest
        rest, some = self.on_page(rest, some, none)
        last = _LAST.search(rest) if not nth else None
        rest = _LAST.sub(" ", rest, count=1) if last else rest
        for m in [*_KIND.finditer(rest)]:
            i = next(i for i, x in enumerate(m.groups()[1:]) if x)
            some = self.of_kind(some, _KINDS[i][0], m[1] or "", none)
            rest = rest.replace(m[0], " ", 1)
        if m := _PILED.search(rest):
            its = [t for t in some if "堆积" in t.kind]
            if not its:
                raise none("没有堆积的图")
            some, rest = its, rest[:m.start()] + " " + rest[m.end():]
        rest, side = self.beside(rest)
        words += [_AROUND.sub("", x) or x for x in rest.split() if not _SAYS_NOTHING.fullmatch(x)]
        for x in words:
            some = self.by_name(some, x, none)
        if side and len(some) > 1:
            some = self.at_side(some, side)
        if o.perhaps and (o.kind or len(some) > 1 and any(t.kind == o.perhaps for t in some)):  # 第 3 页，柱形图，换成折线图
            some, o.perhaps = self.of_kind(some, o.perhaps, "", none), ""
        if nth:
            some = self.nth(some, nth[1] or nth[2], bool(nth[2]), none)
        elif last:
            some = some[-1:]
        if len(some) != 1:
            which = "" if _SAYS_NOTHING.fullmatch(o.which or "图") else f"「{o.which}」"
            raise Cannot(f"{f'{which}对得上 {len(some)} 张图' if which else f'文件里有 {len(some)} 张图'}，不知道{'删' if o.gone else '改'}哪一张：{self.list(some)}。写清楚是哪一张，例如「{'删' if o.gone else '改'}图：第 {self.all.index(some[0]) + 1} 张图{'' if o.gone else '，…'}」。")
        return some[0]

    def on_page(self, rest: str, some: list[Shown], none: Callable[[str], Cannot]) -> tuple[str, list[Shown]]:
        if m := re.search(rf"第\s*(?:{_N})\s*页", rest):
            raise none(f"{self.main} 里认不出第几页，写图的标题，或者写「第 2 张图」")
        return (_ALONE.sub("", rest), self.nth(some, m[1], False, none)) if (m := _ALONE.search(rest)) else (rest, some)

    def on_sheet(self, name: str, some: list[Shown], none: Callable[[str], Cannot]) -> list[Shown]:
        raise none(f"没有叫「{name}」的工作表")

    def of_kind(self, some: list[Shown], kind: str, piled: str, none: Callable[[str], Cannot]) -> list[Shown]:
        want = {"百": "百分比堆积", "堆": "堆积", "": ""}[piled[:1]] + kind
        its = [t for t in some if t.kind == want] or [t for t in some if (kind in t.kind) and (not piled or "堆积" in t.kind)]
        if not its:
            raise none(f"{'那里' if len(some) < len(self.all) else ''}没有{want if kind != '＋' else '组合图'}")
        return its

    def by_name(self, some: list[Shown], x: str, none: Callable[[str], Cannot]) -> list[Shown]:
        same = lambda a, b: alike(a, b) and alike(b, a)
        ways = (lambda t, x: any(same(x, y) for y in (t.title, *t.called)), lambda t, x: alike(x, t.title), lambda t, x: len(t.title) > 1 and alike(t.title, x), lambda t, x: any(alike(x, y) for y in t.called), lambda t, x: any(alike(x, y) for y in t.names))
        for said in dict.fromkeys((x, re.sub(r"(?:…|\.{3,})$", "", x), x.replace("的", ""), re.sub(r"(?:里面?|[上下后底旁]面|旁边|底下|(?:那|这)?一?[节段章页]|部分)$", "", x))):
            for fits in ways if len(said) > 1 or said == x else ():
                if its := [t for t in some if fits(t, said)]:
                    return its
        raise none(f"没有对得上「{x}」的图")

    def nth(self, some: list[Shown], said: str, called: bool, none: Callable[[str], Cannot]) -> list[Shown]:
        """第 2 张图; 图 2: the one with this number under it, where they have some."""
        if called and any(t.number for t in some):
            if its := [t for t in some if t.number and re.sub("[.–—]", "-", t.number) == re.sub("[.–—]", "-", said)]:
                return its
            raise none(f"没有「图 {said}」")
        n = int(x) if (x := office_into._digits(said)).isdigit() else 0
        if not 0 < n <= len(some):
            raise none(f"没有第 {said} 张图")
        return [some[n - 1]]

    def beside(self, rest: str) -> tuple[str, str]:
        return rest, ""

    def at_side(self, some: list[Shown], side: str) -> list[Shown]:
        return some

    # ---------- what is done ----------

    def do(self, line: str, o: Order, t: Shown, rows: Rows | None) -> str:
        """One of the lines; what has become of it, for the model."""
        if t in self.gone:
            raise Cannot("这张图在另一行里要删掉，不能又删又改。")
        which = t.said()
        if o.gone:
            notes = self.deleted(t)
            self.gone.append(t)
            return "。".join([f"删掉了{which}", *notes])
        if t.modern:
            raise Cannot(f"{which}是 Office 2016 以后的新种类，存法和别的图不一样，改不了种类、标题和数，只能整张删掉（「删图：…」）。请用户在 {self.main} 里改。")
        if (others := [x for x in self.all if x.part == t.part and x is not t]):
            raise Cannot(f"{which}和{others[0].where}的是同一份图，改一张两张都变，没有动。请用户在 {self.main} 里先复制一份再改。")
        xml = was = self.text(t.part)
        did, notes, same = [], [], []
        kind, only = self.kind(o, t), [str(x) for x in o.wish.only]
        anew = bool(o.numbers() or rows or only and self.elsewhere(t, only))
        if anew:
            new, said, more = self.renewed(t, xml, line, o, rows, kind)
            (did if new != xml else same).append(said if new != xml else re.sub(r"^(?:更新了数（(.*)）|改画(.*))$", lambda m: f"画的就是{(m[1] or m[2]).removeprefix('数取自')}，数是一样的", said))
            xml, notes = new, notes + more
        elif only and not kind:
            d = office_redraw.fewer(Drawn(xml), only, self.cells(t))
            did.append(f"只画{listed(d.data(self.cells(t)).names)}")
            xml = d.xml
        if kind and kind != t.kind:
            xml, more = office_redraw.of_kind(xml, kind, self.look(t, xml), [] if anew else only, self.cells(t))
            did.append(f"换成了{kind}")
            notes += more
        elif kind:
            same.append(f"本来就是{kind}")
        if o.title is not None:
            linked = Drawn(xml).chart.kid("title", "tx", "strRef")
            new = office_redraw.titled(xml, o.title)
            if o.title == t.title:
                same.append(f"标题本来就是「{o.title}」" if o.title else "本来就没有标题")
            else:
                did.append((f"标题改成「{o.title}」" if t.title else f"加了标题「{o.title}」") if o.title else "去掉了标题")
            notes += ["标题原来跟着一个格子变，现在写死了"] * (linked is not None and bool(o.title)) + self.titled(t, o.title)
            xml = new
        notes += [f"「{x}」没有用上：{CAN}" for x in o.wish.lost]
        if xml == was or not did:
            raise Same(f"{which}{'，'.join(same) or '已经是这样'}，没有要改的。" + (f"{'；'.join(notes)}。" if notes else ""))
        xml = self.kept(xml)
        ET.fromstring(xml)
        self.out[t.part] = xml
        self.words(t, was, xml)
        self.known(t)
        return "。".join([f"改了{which}：{'，'.join([*did, *same])}", *notes])

    def elsewhere(self, t: Shown, only: list[str]) -> bool:
        """Does the line name something that the chart does not show, but its table may have?"""
        return False

    def kept(self, xml: str) -> str:
        """The chart with the numbers that it keeps as they should be now."""
        return xml

    def kind(self, o: Order, t: Shown) -> str:
        want = o.kind or o.perhaps
        if want == "堆积":
            base = next((x for x in ("条形图", "柱形图") if x in t.kind), "")
            if not base:
                raise Cannot(f"{t.said()}没有堆积的画法。写「堆积柱形图」或者「堆积条形图」。")
            return "堆积" + base
        return want

    def titled(self, t: Shown, title: str) -> list[str]:
        return []

    def words(self, t: Shown, was: str, now: str) -> None:
        """What is told to those who cannot see the chart, when it was written by this program: it says the numbers."""
        xml = self.host(t)
        at = next((n for name in ("cNvPr", "docPr") for n in t.frame.all(name)), None)
        if t.ours is None:
            t.ours = at is not None and _attr(xml, at, "descr").startswith(f"{t.kind}{f'：{t.title}' if t.title else ''}。")
        if not t.ours:
            return
        said = lambda m: f'{m[1]}"{esc(described(now))}"'
        tag = re.sub(r"(\sdescr\s*=\s*)(?:\"[^\"]*\"|'[^']*')", said, xml[at.start:at.inner], count=1)
        its = self.edits.setdefault(t.host, [])
        its[:] = [e for e in its if e[0] != at.start] + [(at.start, at.inner, tag)]

    def host(self, t: Shown) -> str:
        """The part that shows it, as it came."""
        raise NotImplementedError

    def look(self, t: Shown, xml: str) -> Look:
        """How this program would draw it there."""
        raise NotImplementedError

    def plain(self, xml: str) -> Look:
        """In a sheet or a document: in the colours of its theme, unless it was drawn by this program with others."""
        themed = '<a:schemeClr val="accent' in xml if office_redraw.ours(xml) else self.f.theme
        return office_charts.sheet_look(Chart("饼图", "", "", [], "", "", [], "", False, []), themed)

    def cells(self, t: Shown) -> Callable[[str], Points | None] | None:
        return None

    def renewed(self, t: Shown, xml: str, line: str, o: Order, rows: Rows | None, kind: str) -> tuple[str, str, list[str]]:
        raise NotImplementedError

    def wished(self, t: Shown, o: Order, kind: str) -> Wish:
        """The wish for the numbers, as if the chart were to be drawn now."""
        w = dataclasses.replace(o.wish, only=[*o.wish.only], lost=[])
        base = kind or t.kind.replace("百分比", "")
        w.kind = base if base in office_order_kinds else _OURS.get(base) or ("堆积柱形图" if "堆积" in base else "柱形图")
        w.untitled = True
        return w

    def same_series(self, t: Shown, w: Wish, drawn: Callable[[Wish], tuple], way: str = "") -> tuple[tuple, list[str]]:
        """The chart of the new numbers with the series that it has had, and what else the table holds. drawn: makes it, for a wish; way: 行 when its series are rows now, 列 when they are columns, "": nobody knows."""
        names = [x for x in t.names if x]
        free = lambda w: dataclasses.replace(w, only=[*w.only], lost=[])

        def anew() -> tuple:
            """The way round that it has now; a new chart would perhaps be turned."""
            for by in () if w.by else (way,) if way else ("列", "行") if names else ():
                with contextlib.suppress(Cannot):
                    its = drawn(dataclasses.replace(free(w), by=by))
                    if way or any(alike(x, s.name) and alike(s.name, x) for s in its[0].series for x in names):
                        return its
            return drawn(free(w))
        if w.only or w.all or w.by or w.area or not names or len(names) < len(t.names):
            return anew(), []
        for by in ("", "列", "行"):
            try:
                own = dataclasses.replace(free(w), only=[*names], by=by)
                its = drawn(own)
                if [s.name for s in its[0].series] and all(any(alike(x, s.name) for s in its[0].series) for x in names):
                    break
            except Unknown:
                pass
            except Cannot:
                if not by:
                    raise
        else:
            return anew(), []
        try:
            more = [s.name for s in drawn(free(w))[0].series if s.name and s.name not in [x.name for x in its[0].series]]
        except Cannot:
            more = []
        return its, [f"新的表里还有{listed([f'「{x}」' for x in more])}，图里原来没有，没有画；要画就写「全画」或者「数据：…」"] if more and len(its[0].series) > 1 else []

    # ---------- gone ----------

    def deleted(self, t: Shown) -> list[str]:
        self.edits.setdefault(t.host, []).append(self.cut(t))
        return []

    def cut(self, t: Shown) -> tuple[int, int, str]:
        return t.frame.start, t.frame.end, ""

    def forget(self) -> None:
        """The relations of the charts that are gone, and their parts, unless something else needs them."""
        cut: set[tuple[str, str]] = set()
        for t in self.gone:
            left = office_edit._put(self.host(t), self.edits.get(t.host, []))
            if not re.search(rf"[\"']{re.escape(t.rid)}[\"']", left):
                own = self.pack.real(rels_part(t.host))
                self.out[own] = _without_relation(self.text(own), t.rid)
                cut.add((t.host, t.rid))
        todo = [t.part for t in self.gone if (t.host, t.rid) in cut]
        while todo:
            part = todo.pop()
            if part not in self.pack.names or part in self.out and self.out[part] is None or self.users(part) - cut:
                continue
            self.out[part] = None
            if (own := self.pack.real(rels_part(part))) in self.pack.names:
                self.out[own] = None
            its = self.pack.rels(part)
            cut |= {(part, rid) for rid in its}
            todo += [target for _, target in its.values()]

    def users(self, part: str) -> set[tuple[str, str]]:
        """What points to this part: (from where, by which id)."""
        if self.pointing is None:
            self.pointing = {}
            for name in self.pack.names:
                if m := re.fullmatch(r"(?:(.*)/)?_rels/([^/]*)\.rels", name):
                    source = posixpath.join(m[1] or "", m[2])
                    for rid, (_, target) in self.pack.rels(source).items():
                        self.pointing.setdefault(target, set()).add((source, rid))
        return self.pointing.get(part, set())

    def written(self) -> dict[str, str | bytes | None]:
        self.forget()
        for host, edits in self.edits.items():
            if edits:
                self.out[host] = office_edit._put(self.f.text(host), edits)
        away = {n for n, x in self.out.items() if x is None}
        if away or self.types:
            types = self.f.typed(self.types, [n for n, x in self.out.items() if x is not None])
            for n in away:
                types = re.sub(rf"<(?:[\w.-]+:)?Override\b[^>]*?\sPartName\s*=\s*[\"']/{re.escape(n)}[\"'][^>]*?/>", "", types, flags=re.I)
            self.out["[Content_Types].xml"] = types
        for x in self.out.values():
            if isinstance(x, str):
                ET.fromstring(x)
        return self.out


office_order_kinds = {"柱形图", "堆积柱形图", "条形图", "堆积条形图", "折线图", "饼图"}


def described(xml: str) -> str:
    """The chart in words, as office_charts.said has them."""
    kind, title, table, _, _ = office._chart(ET.fromstring(xml))
    return office_charts.said(Chart(kind, title, "", [], "", "", [office_charts.Series(x, [], "", "") for x in (table[0][1:] if table else ())], "", False, [], own=table or [[]]))


def _without_relation(rels: str, rid: str) -> str:
    return re.sub(rf"<(?:[\w.-]+:)?Relationship\b[^>]*?\sId\s*=\s*[\"']{re.escape(rid)}[\"'][^>]*?/>", "", rels, count=1)


# ---------- in a document and on slides: the numbers are a copy ----------

class _WithBook(_Changes):
    """Each chart has a small workbook of its own that holds its numbers."""

    def renewed(self, t: Shown, xml: str, line: str, o: Order, rows: Rows | None, kind: str) -> tuple[str, str, list[str]]:
        f, w = self.f, self.wished(t, o, kind)
        book = self.book(t, xml)
        if not (rows or w.file or w.sheet or w.area):
            i = self.own_table(t)
            w.sheet = f"第 {i + 1} 张"
        near = [x for x in f.tables if x.at == t.page]
        where = f"这份 {self.main} 里"
        f.of_table = False
        (chart, data, its), more = self.same_series(t, w, lambda w: f.chart(line, w, rows, f.tables, near, where))
        chart.kind = t.kind
        if its is not None:
            f.of_table = True
        source = next((x for x in chart.notes if x.startswith("数取自")), "")
        if its is not None and not source:
            source = f"数取自{f'第 {its.at + 1} 页' if its.page else '文件里'}的表格{f'「{its.name}」' if its.name and not its.page else ''}"
        source = re.sub(r"\0(\d+)\0", lambda m: str(int(m[1]) + 1), source) or "数取自这次给的表格"
        notes = [x for x in chart.notes if not x.startswith("数取自")]
        xml, changed = office_redraw.with_numbers(xml, chart, self.look(t, xml), True)
        self.keep(t, xml, book, data)
        return self.with_book(t, xml), f"更新了数（{source}）", [*changed, *more, *notes, *_title_of_old(t, chart, o)]

    def own_table(self, t: Shown) -> int:
        """The table of the file that the chart is of: with all its series, and at least half of its names along the axis."""
        if not self.f.tables:
            raise Cannot(f"图里的数是抄过去的，这份 {self.main} 里没有表格可以照着更新。写清楚从哪里取：「文件：费用.xlsx，表：六月」，或者把新的数写成表格放在这一行上面。")
        its = []
        for i, x in enumerate(self.f.tables):
            rows = literal(x.rows)
            ways = (rows, [list(r) for r in zip(*(r + [""] * (max(map(len, rows)) - len(r)) for r in rows))])
            if any(way and all(any(alike(n, y) or alike(y, n) for y in way[0][1:] if y) for n in t.names if n) and 2 * sum(p in [r[0] for r in way[1:]] for p in t.places) >= len(t.places) > 0 for way in ways):
                its.append(i)
        near = [i for i in its if self.f.tables[i].at == t.page or self.near(t, self.f.tables[i])]
        its = near if len(its) > 1 and len(near) == 1 else its
        if len(its) != 1:
            raise Cannot(f"图里的数是抄过去的，{'有好几张表格都像是它的' if its else '文件里没有哪张表格对得上它画的' + listed([x for x in t.names if x] or t.places, 4)}。写清楚从哪里取：「表：第 1 张」，或者「文件：费用.xlsx，表：六月」。文件里的表格：{office_into._all(self.f.tables)}。")
        return its[0]

    def near(self, t: Shown, table: Any) -> bool:
        return False

    def book(self, t: Shown, xml: str) -> str:
        """The part with its numbers; "" when it has none. Cannot: they are in another file."""
        d = Drawn(xml)
        if any(True for _ in d.space.all("pivotSource")):
            raise Cannot("这张图的数来自透视表，换不了。请用户在 Excel 里刷新透视表，再贴过来。")
        at = d.space.kid("externalData")
        if at is None:
            return ""
        kind, target = self.pack.rels(t.part).get(_attr(xml, at, "id"), ("", ""))
        if target and target not in self.pack.names:
            raise Cannot(f"这张图的数连着外面的 Excel 文件「{target.replace(chr(92), '/').rpartition('/')[2]}」，不在这份 {self.main} 里。先改那份 Excel，再请用户在 {self.main} 里点图，选「更新链接」。")
        return target

    def keep(self, t: Shown, xml: str, old: str, data: bytes) -> None:
        """The new workbook in the place of the old one."""
        others = any(source != t.part for source, _ in self.users(old))
        if old.lower().endswith(".xlsx") and not others:
            self.out[old] = data
            return
        held = self.f.free(self.f.folder + "/embeddings/Microsoft_Excel_Worksheet{}.xlsx")
        own = self.pack.real(rels_part(t.part))
        so_far = self.out.get(own) if isinstance(self.out.get(own), str) else None
        self.rid, rels = self.f.related(t.part, "package", held, so_far)
        at = Drawn(xml).space.kid("externalData")
        if at is not None:
            rels = _without_relation(rels, _attr(xml, at, "id"))
        self.out[own], self.out[held] = rels, data
        if self.f.known_types.get("xlsx") != office_charts.BOOK_TYPE:
            self.types.append((held, office_charts.BOOK_TYPE))
        if old and not others:
            self.out[old] = None
        self.books[t.part] = self.rid

    def with_book(self, t: Shown, xml: str) -> str:
        """The chart, pointing to its workbook."""
        rid = self.books.pop(t.part, "")
        if not rid:
            return xml
        d = Drawn(xml)
        at = d.space.kid("externalData")
        if at is not None:
            return office_edit._put(xml, [(at.start, at.end, re.sub(r"(:id\s*=\s*)(?:\"[^\"]*\"|'[^']*')", rf'\1"{rid}"', d.raw(at), count=1))])
        behind = next((k.start for k in d.space.kids if k.name in ("printSettings", "userShapes", "extLst")), d.space.close)
        return office_edit._put(xml, [(behind, behind, f'<{d.p}externalData xmlns:r="{REL}" r:id="{rid}"><{d.p}autoUpdate val="0"/></{d.p}externalData>')])

    def __init__(self, f: Any):
        self.books: dict[str, str] = {}
        super().__init__(f)


def _title_of_old(t: Shown, chart: Chart, o: Order) -> list[str]:
    """A title that is the name of a series which is not there any more."""
    if o.title is None and t.title and len(t.names) == 1 and alike(t.names[0], t.title) and not any(alike(s.name, t.title) for s in chart.series):
        return [f"标题还是「{t.title}」，新的数叫「{listed([s.name for s in chart.series])}」：要一起改就写「标题：…」"]
    return []


class _InDeck(_WithBook):
    main = "PPT"

    def charts(self) -> Iterator[Shown]:
        for i, s in enumerate(self.f.slides):
            for n, rid, part, modern, _ in self.on(s.part, s.xml):
                frame = _up(n, ("graphicFrame",))
                at, size = frame.kid("xfrm", "off"), frame.kid("xfrm", "ext")
                number = lambda n, name: int(x) if n is not None and (x := _attr(s.xml, n, name)).lstrip("-").isdigit() else 0
                box = (number(at, "x") + number(size, "cx") / 2, number(at, "y") + number(size, "cy") / 2) if at is not None and _alone(frame) else None
                yield Shown(part, s.part, rid, _whole(frame), i, f"第 {i + 1} 页{f'「{office_into._said(s.title, 20)}」' if s.title else ''}", [s.title] if s.title else [], modern=modern, box=box)

    def host(self, t: Shown) -> str:
        return self.f.slides[t.page].xml

    def on_page(self, rest: str, some: list[Shown], none: Callable[[str], Cannot]) -> tuple[str, list[Shown]]:
        pages = len(self.f.slides)
        n, m = 0, None
        if (m := re.search(rf"倒数第\s*({_N})\s*页", rest)) and (x := office_into._digits(m[1])).isdigit():
            n = pages + 1 - int(x)
        elif m := office_into._LAST.search(rest):
            n = pages
        elif m := office_into._COVER.search(rest):
            n = 1
        elif (m := _ALONE.search(rest)) and (x := office_into._digits(m[1])).isdigit():  # 第 2 张: a slide, or a chart?
            its = [t for t in some if t.page == int(x) - 1]
            chart = some[int(x) - 1:int(x)]
            if len(its) == 1 and chart and its != chart:
                raise Cannot(f"「{m[0].strip()}」是第 {x} 页，还是第 {x} 张图？{self.list([*its, *chart])}。写「第 {x} 页的图」或者「第 {x} 张图」。")
            return rest[:m.start()] + rest[m.end():], chart or its or self.nth(some, m[1], False, none)
        elif m := office_into._PAGE.search(rest):
            n = int(x) if (x := office_into._digits(next(g for g in m.groups() if g))).isdigit() else 0
        if m is None:
            return rest, some
        if not 0 < n <= pages:
            raise Cannot(f"没有「{m[0].strip()}」：这份 PPT 有 {pages} 页。")
        if not (its := [t for t in some if t.page == n - 1]):
            raise none(f"第 {n} 页没有图")
        return rest[:m.start()] + " " + re.sub(r"^\s*上(?=\s*(?:的|那|这|$))", "", rest[m.end():]), its  # 第 3 页上的图: on it, not the upper one

    def beside(self, rest: str) -> tuple[str, str]:
        m = re.search(r"(?<![\u4e00-\u9fff])(?:最|靠)?([左右][上下]|[左右上下])(?:[边侧面方半角]|(?=的|那|\s|$))", rest)
        return (rest[:m.start()] + " " + rest[m.end():], m[1]) if m else (rest, "")

    def at_side(self, some: list[Shown], side: str) -> list[Shown]:
        if any(t.box is None or t.page != some[0].page for t in some):
            return some
        for _, k, end in (x for x in _SIDES if x[0] in side):
            edge = end(t.box[k] for t in some)
            some = [t for t in some if abs(t.box[k] - edge) < 0.3 * office_room.INCH]
        return some

    def look(self, t: Shown, xml: str) -> Look:
        size = next((k for x in t.frame.all("xfrm") for k in x.kids if k.name == "ext"), None) if t.frame.name != "graphicFrame" else t.frame.kid("xfrm", "ext")
        inch = lambda name, other: int(x) / office_room.INCH if size is not None and (x := _attr(self.host(t), size, name)).isdigit() and int(x) else other
        across, down = inch("cx", 8.0), inch("cy", 4.5)
        k = 13.333 / self.f.wide if self.f.wide > 14.5 else 1
        return dataclasses.replace(office_charts.slide_look(across * k, down * k), across=across, down=down)

    def titled(self, t: Shown, title: str) -> list[str]:
        s = self.f.slides[t.page]
        return [f"标题加在图里了，这一页自己的标题「{office_into._said(s.title, 20)}」没有动：要改那一个，用 old_text 和 new_text"] if title and not t.title and s.title else []

    def cut(self, t: Shown) -> tuple[int, int, str]:
        xml, its = self.host(t), self.edits.setdefault(t.host, [])
        shape = _attr(xml, next(t.frame.all("cNvPr")), "id")
        timing = next((n for n in office_edit._tree(xml).all("timing")), None)
        if timing is not None and shape and shape in (moved := {_attr(xml, n, "spid") for name in ("spTgt", "bldP", "bldGraphic", "bldOleChart", "bldDgm") for n in timing.all(name)}):
            if moved != {shape}:
                raise Cannot(f"{t.said()}带动画，和这一页别的动画连在一起，删了会乱。请用户在 PowerPoint 里点图，按 Delete。")
            its.append((timing.start, timing.end, ""))
        frame = t.frame
        while frame.up.name == "grpSp" and all(k is frame or k.name in ("nvGrpSpPr", "grpSpPr", "extLst") or any(e[0] <= k.start and k.end <= e[1] for e in its) for k in frame.up.kids):  # nothing else is in its group
            frame = frame.up
        its[:] = [e for e in its if not (frame.start <= e[0] and e[1] <= frame.end)]
        return frame.start, frame.end, ""


class _InDocument(_WithBook):
    main = "Word"

    def charts(self) -> Iterator[Shown]:
        f, blocks = self.f, self.f.blocks
        for n, rid, part, modern, _ in self.on(f.part, f.xml):
            i = next((i for i, b in enumerate(blocks) if b.node.start <= n.start < b.node.end), 0)
            head = next((k for k in range(i, -1, -1) if blocks[k].rank is not None), None) if blocks else None
            under = [k for k in ((f._next(i, 1), f._next(i, -1)) if blocks else ()) if k is not None and blocks[k].rows is None and _FIGURE.match(blocks[k].text)]
            name = blocks[under[0]].text if under else ""
            m = _FIGURE.match(name)
            where = f"「{office_into._said(blocks[head].text, 20)}」下面" if head is not None else "正文里"
            yield Shown(part, f.part, rid, _whole(_up(n, ("drawing", "pict"))), i, where, [x for x in (blocks[head].text if head is not None else "", office_edit._MARKS.sub("", blocks[head].text, 1) if head is not None else "", name, name[m.end():] if m else "") if x],
                        modern=modern, number=m[1] if m else "")

    def host(self, t: Shown) -> str:
        return self.f.xml

    def near(self, t: Shown, table: Any) -> bool:
        """Does the table stand under the same heading?"""
        head = lambda i: next((k for k in range(i, -1, -1) if self.f.blocks[k].rank is not None), -1)
        return head(t.page) == head(table.at)

    def look(self, t: Shown, xml: str) -> Look:
        size = next(t.frame.all("extent"), None)
        inch = lambda name, other: int(x) / 914400 if size is not None and (x := _attr(self.f.xml, size, name)).isdigit() and int(x) else other
        return dataclasses.replace(self.plain(xml), font=self.f.letters(), across=inch("cx", 5.76), down=inch("cy", 3.3))

    def do(self, line: str, o: Order, t: Shown, rows: Rows | None) -> str:
        return super().do(line, o, t, rows) + ("。Word 不给图里的改动留修订痕迹" if self.f.track and not o.gone else "")

    def deleted(self, t: Shown) -> list[str]:
        f = self.f
        run = _up(t.frame, ("r",))
        p = _up(run, ("p",))
        text = f.xml
        its = self.edits.setdefault(t.host, [])
        parts = [k for k in p.kids if k.name not in ("pPr", "proofErr")]
        rest = _put_out(text, run, t.frame)
        within = run
        while within.up is not p and len([k for k in within.up.kids if k.name not in ("rPr",)]) == 1:  # a mark of an insertion with nothing else in it
            within = within.up
        i = next(i for i, k in enumerate(p.up.kids) if k is p)
        above, below = (p.up.kids[k].name if 0 <= k < len(p.up.kids) else "" for k in (i - 1, i + 1))
        for old in self.copies(t):
            whole, its_run = _put_out(text, _up(old, ("r",)), old), _up(old, ("r",))
            if not f.track:
                its.append((its_run.start, its_run.end, "") if whole else (old.start, old.end, ""))
        only = (rest and parts == [within] and not any(p.kid("pPr", x) for x in ("sectPr", "pageBreakBefore")) and p.up.name == "body" and below != ""  # nothing else is lost with it
                and not (above == "tbl" and below in ("tbl", "sectPr")))  # two tables would become one
        notes = []
        if (k := f._next(t.page, 1)) is not None and _FIGURE.match(f.blocks[k].text) or (k := f._next(t.page, -1)) is not None and _FIGURE.match(f.blocks[k].text):
            notes.append(f"图{'下' if k > t.page else '上'}面那一行「{office_into._said(f.blocks[k].text, 30)}」还在：要一起删，用 old_text 写它，new_text 留空")
        if f.track:
            who = lambda: f'w:id="{self.mark()}" w:author="{office_edit.AUTHOR}" w:date="{office_edit.now()}"'
            pre = re.match(r"<((?:[\w.-]+:)?)", text[run.start:])[1]
            if pre != "w:":
                raise office.Unreadable("编码少见，改不了")
            if not rest:
                raise Cannot("这张图和字在同一段里连着，删它留不下修订痕迹。请用户在 Word 里点图，按 Delete。")
            its.append((run.start, run.end, f"<w:del {who()}>{text[run.start:run.end]}</w:del>"))
            if only:
                its.append(_paragraph_gone(text, p, who()))
            self.tracked.append(t)
            return ["记成了修订，接受以后才真的没有"] + notes
        if only:
            its.append((p.start, p.end, ""))
        else:
            its.append((within.start, within.end, "") if rest else (t.frame.start, t.frame.end, ""))
        return notes

    def copies(self, t: Shown) -> list[_Node]:
        """The same chart in what is there for older programs, when it stands in a text box."""
        up = t.frame.up
        while up is not None and up.name != "AlternateContent":
            up = up.up
        return [_whole(_up(n, ("drawing", "pict"))) for k in (up.kids if up is not None else ()) if k.name == "Fallback" for n in k.all("chart") if _attr(self.f.xml, n, "id") == t.rid]

    def mark(self) -> int:
        self.f.next_mark += 1
        return self.f.next_mark

    def __init__(self, f: Any):
        self.tracked: list[Shown] = []
        super().__init__(f)

    def forget(self) -> None:
        self.gone = [t for t in self.gone if t not in self.tracked]  # it can come back
        super().forget()


_FIGURE = re.compile(r"^图\s*([\dA-Z一二三四五六七八九十]{1,3}(?:[-.–—]\d{1,3})*)\s*[:：、.．]?\s*(?!中|里|所示|显示|可)")


def _put_out(xml: str, run: _Node, frame: _Node) -> bool:
    """Is there nothing in this run but the chart?"""
    return all(k is frame or k.name in ("rPr", "lastRenderedPageBreak") for k in run.kids)


def _paragraph_gone(xml: str, p: _Node, who: str) -> tuple[int, int, str]:
    """The mark that its end is deleted too."""
    gone = f"<w:del {who}/>"
    how = p.kid("pPr")
    if how is None:
        return p.inner, p.inner, f"<w:pPr><w:rPr>{gone}</w:rPr></w:pPr>"
    if how.inner == how.end:  # <w:pPr/>
        return how.start, how.end, f"<w:pPr><w:rPr>{gone}</w:rPr></w:pPr>"
    its = how.kid("rPr")
    if its is None:
        at = next((k.start for k in how.kids if k.name in ("sectPr", "pPrChange")), how.close)
        return at, at, f"<w:rPr>{gone}</w:rPr>"
    if its.inner == its.end:
        return its.start, its.end, f"<w:rPr>{gone}</w:rPr>"
    at = next((k.start for k in its.kids if k.name != "ins"), its.close)
    return at, at, gone


# ---------- on a sheet: the numbers are those of the cells ----------

class _InBook(_Changes):
    main = "Excel"

    def charts(self) -> Iterator[Shown]:
        f = self.f
        self.hosts: dict[str, str] = {}
        for i, (name, part, _) in enumerate(f.book.sheets):
            for host in [x for kind, x in self.pack.rels(part).values() if kind == "drawing" and x in self.pack.names]:
                xml = self.hosts.setdefault(host, f.text(host))
                for n, rid, chart, modern, _ in self.on(host, xml):
                    anchor = _up(n, ("twoCellAnchor", "oneCellAnchor", "absoluteAnchor"))
                    grouped = _up(n, ("graphicFrame",))
                    at = anchor.kid("from")
                    spot = [xml[k.inner:k.close].strip() for x in ("col", "row") for k in (at.kids if at is not None else ()) if k.name == x]
                    cell = f"{column_name(int(spot[0]))}{int(spot[1]) + 1}" if len(spot) == 2 and all(x.isdigit() for x in spot) else ""
                    yield Shown(chart, host, rid, anchor if grouped.up is anchor or grouped.up.name in ("Choice", "AlternateContent") else grouped, i, f"表「{name}」" + (f"里 {cell} 处" if cell and "/chartsheets/" not in f"/{part}" else ""), [name], modern=modern)

    def host(self, t: Shown) -> str:
        return self.hosts[t.host]

    def on_sheet(self, name: str, some: list[Shown], none: Callable[[str], Cannot]) -> list[Shown]:
        sheet = self.f.which(name)
        if not (its := [t for t in some if t.called[0] == sheet]):
            raise none(f"表「{sheet}」里没有图")
        return its

    def on_page(self, rest: str, some: list[Shown], none: Callable[[str], Cannot]) -> tuple[str, list[Shown]]:
        if (m := re.search(r"(?<![A-Za-z\d])([A-Z]{1,3}\d{1,7})(?![A-Za-z\d])\s*(?:处|格|单元格|位置|那里)?", rest)) and (its := [t for t in some if t.where.endswith(f"里 {m[1]} 处")]):  # E2 处的图, as they are listed
            some, rest = its, rest[:m.start()] + " " + rest[m.end():]
        return super().on_page(rest, some, none)

    def do(self, line: str, o: Order, t: Shown, rows: Rows | None) -> str:
        s = self.sheet(t)
        if s is not None and s.locked:
            raise Cannot(f"「{s.name}」这张表设了保护，图改不了：请用户先在 Excel 或 WPS 里取消工作表保护。")
        if s is None and (at := office._kid(self.pack.xml(self.f.book.sheets[t.page][1]), "sheetProtection")) is not None and "1" in (office._get(at, "content"), office._get(at, "objects")):
            raise Cannot(f"{t.said()}设了保护，改不了：请用户先在 Excel 里取消保护。")
        if o.gone and s is None:
            raise Cannot(f"{t.said()}单独占一张工作表，删图就是删掉整张工作表，没有动。请用户在 Excel 里右键点它的标签，选「删除」。")
        return super().do(line, o, t, rows)

    def sheet(self, t: Shown) -> Any:
        return self.f.sheet(self.f.book.sheets[t.page][0])

    def look(self, t: Shown, xml: str) -> Look:
        s, text = self.sheet(t), self.host(t)
        size = t.frame.kid("ext")
        inch = lambda name: int(x) / 914400 if size is not None and (x := _attr(text, size, name)).isdigit() else 0
        across, down = inch("cx"), inch("cy")
        a = None
        if not (across and down) and s is not None and t.frame.name == "twoCellAnchor":
            spot = [[int(x) if (x := text[k.inner:k.close].strip()).isdigit() else 0 for name in ("row", "col") for k in t.frame.kid(end).kids if k.name == name] for end in ("from", "to")]
            a = (*spot[0], *spot[1]) if all(len(x) == 2 for x in spot) else None
        if a:
            across = sum(office_add._pixels(s, c) for c in range(a[1], min(a[3], a[1] + 200))) / 96
            down = sum(s.height(r) for r in range(a[0], min(a[2], a[0] + 2000))) / 72
        return dataclasses.replace(self.plain(xml), across=max(2.0, across or 6.2), down=max(1.5, down or 3.3))

    # ---------- the cells ----------

    def cells(self, t: Shown) -> Callable[[str], Points | None]:
        return self.of_cells

    def places(self, ref: str) -> tuple[Any, list[tuple[int, int]]] | None:
        """The sheet and the cells of '销售'!$B$2:$B$5."""
        sheet, at = None, []
        if len(ref) > 20_000:
            return None
        for quoted, plain, area in re.findall(r"(?:'((?:[^']|'')*)'|([^,(!']+))!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)", ref.strip()):
            name, a = quoted.replace("''", "'") or plain, corners(area)
            if a is None or name not in [n for n, _, _ in self.f.book.sheets] or (sheet is not None and sheet.name != name):
                return None
            sheet = self.f.sheet(name)
            if sheet is None or (a[2] - a[0] + 1) * (a[3] - a[1] + 1) > 100_000:
                return None
            at += [(r, c) for r in range(a[0], a[2] + 1) for c in range(a[1], a[3] + 1)]
        return (sheet, at) if sheet is not None else None

    def of_cells(self, ref: str) -> Points | None:
        """What stands in these cells now. None: that is not known here."""
        its = self.places(ref)
        if its is None:
            return None
        s, at = its
        found: list[Cell | None] = [s.get(r, c) for r, c in at if s.height(r) and not s.unseen(c)] or [s.get(r, c) for r, c in at]
        if any(x is not None and x.formula and x.value is None and x.text == x.formula for x in found):
            return None
        numbers = bool(found) and all(x is None or x.value is not None or not x.text for x in found) and any(x is not None and x.value is not None for x in found)
        code = next((x.code for x in found if x is not None and x.code), "General")
        return Points(ref, code if numbers else "", ["" if x is None else f"{x.value:.15g}" if numbers and x.value is not None else x.text if not numbers else "" for x in found], numbers, True)

    def kept(self, xml: str) -> str:
        return xml if self.f.was is None else office_redraw.once_more(Drawn(xml), self.of_cells)[0]  # its cells may have been changed with the same call

    def elsewhere(self, t: Shown, only: list[str]) -> bool:
        return not all(any(alike(x, n) for n in t.names) for x in only)

    def renewed(self, t: Shown, xml: str, line: str, o: Order, rows: Rows | None, kind: str) -> tuple[str, str, list[str]]:
        w = self.wished(t, o, kind)
        if rows:
            raise Cannot("Excel 里的图只能画这份文件自己的格子。先用 cells 把数写进去，再写「改图：…，区域：A1:C8」。")
        if w.file and not office_add._itself(w.file, self.f.name):
            raise Cannot(f"Excel 里的图只能画这份文件自己的格子，不能从「{w.file}」取数。先用 cells 把数写到这份文件里。")
        w.file = ""
        d = Drawn(xml)
        if any(True for _ in d.space.all("pivotSource")):
            raise Cannot("这张图的数来自透视表：在 Excel 里刷新透视表，图就跟着变。")
        if not (w.sheet or w.area or w.only or w.all or w.by):
            return self.once_more(t, d)
        refs = [x for s in d.sers for k in ("tx", "cat", "val") if (x := d.points(s.kid(k)).at)]
        homes = {self.places(x)[0].name for x in refs if self.places(x)}
        if not w.sheet and "!" not in w.area and len(homes) == 1:
            w.sheet = homes.pop()
        if not w.area and not o.wish.sheet and (a := self.hull(refs)):
            wide = [x.area for x in self.f.sheet(w.sheet).tables() if within(a, x.area)] if (w.all or w.only) and w.sheet and self.f.sheet(w.sheet) else []  # another choice of the columns of its table
            w.area = named(wide[0] if len(wide) == 1 else a)
        flat = [len({r for r, _ in x[1]}) == 1 < len(x[1]) for s in d.sers if (ref := d.points(s.kid("val")).at) and (x := self.places(ref))]
        table: list[Any] = []

        def drawn(w: Wish) -> tuple:
            its = self.f.table(w)
            table[:] = [its]
            w.near = its.unit
            chart, nothing = office_charts._drawn(its.rows, w, lambda r, c: True, lambda some: office_add._refs(its, some), its)
            return chart, office_add._said_of(its, chart, nothing)
        (chart, told), more = self.same_series(t, w, drawn, "行" if flat and all(flat) else "列" if flat and not any(flat) and len(flat) > 1 else "")
        chart.kind = t.kind
        new, changed = office_redraw.with_numbers(xml, chart, self.look(t, xml), False, self.of_cells)
        now = Drawn(new)
        area = self.hull([x for s in now.sers for k in ("tx", "cat", "val") if (x := now.points(s.kid(k)).at)]) or table[0].area
        return new, f"改画表「{table[0].sheet.name}」的 {named(area)}", [*changed, *more, *told, *chart.notes, *_title_of_old(t, chart, o)]

    def hull(self, refs: list[str]) -> tuple[int, int, int, int] | None:
        at = [x for ref in refs if (its := self.places(ref)) for x in its[1]]
        return (min(r for r, _ in at), min(c for _, c in at), max(r for r, _ in at), max(c for _, c in at)) if at else None

    def once_more(self, t: Shown, d: Drawn) -> tuple[str, str, list[str]]:
        """更新数: the numbers that the chart keeps, taken anew from its cells; and the rows that came right below them with the same call."""
        refs = [d.points(s.kid(k)).at for s in d.sers for k in ("tx", "cat", "val")]
        some = [x for x in refs if x]
        if not some or any(self.places(x) is None for x in some):
            raise Cannot("这张图画的不是这份文件里的格子，没有数可以更新。写「区域：A1:C8」指给它一块。")
        s, a, new, notes = self.places(some[0])[0], self.hull(some), d, []
        down, along, across = self.further(d, s, a)
        area = lambda n, m: (a[0], a[1], max(a[2], *n, 0), max(a[3], *m, 0)) if down else (a[0], a[1], max(a[2], *m, 0), max(a[3], *n, 0))
        told = lambda some, rows: f"第 {listed([str(x + 1) for x in some], 6)} 行" if rows else f" {listed([column_name(x) for x in some], 6)} 列"
        end = a
        if along and all(self.fresh(s, x, a, down) for x in along):
            end = area(along, ())
            edits = [(n.inner, n.close, esc(_longer(office_edit._plain(d.xml[n.inner:n.close]), down, a[2] if down else a[3], along[-1]))) for x in d.sers for k in ("cat", "val") if x.kid(k) is not None and (n := next(x.kid(k).all("f"), None)) is not None]
            new = Drawn(office_edit._put(d.xml, edits))
            notes.append(f"把新加的{told(along, down)}也画进来了")
        elif along:
            notes.append(f"{'下面' if down else '右边'}{told(along, down)}没有画：要画进来，写「区域：{named(area(along, ()))}」")
        if across and all(self.fresh(s, x, a, not down) for x in across):
            notes.append(f"新加的{told(across, not down)}没有画：要画进来，写「区域：{named(area(along if end is not a else (), across))}」")
        xml, unknown = office_redraw.once_more(new, self.of_cells)
        said = f"表「{s.name}」的 {named(end)}"
        if unknown:
            notes.append("有的格子是公式，算好的结果要等 Excel 打开时才有，图到那时候会自己更新")
        if xml == d.xml:
            raise Same(f"{t.said()}画的就是{said}，数和格子里的一样，没有要更新的。{'；'.join(notes) or '要换一块格子，写「区域：A1:C8」'}。")
        return xml, f"更新了数（{said}）", notes

    def further(self, d: Drawn, s: Any, a: Area) -> tuple[bool, list[int], list[int]]:
        """Do its names go down (or to the right)? The rows (or columns) next to them that are filled in the same way, without a sum at the end; and those which would be other series."""
        its = [(self.places(x)[1], self.places(tx)[1] if (tx := d.points(ser.kid("tx")).at) else []) for ser in d.sers if (x := d.points(ser.kid("val")).at)]
        names = next((self.places(x)[1] for ser in d.sers if (x := d.points(ser.kid("cat")).at)), [])
        down = all(len({c for _, c in v}) == 1 for v, _ in its) and not (len(names) > 1 and len({r for r, _ in names}) == 1)
        if not its or not down and not all(len({r for r, _ in v}) == 1 for v, _ in its):
            return True, [], []
        i, j = (0, 1) if down else (1, 0)  # along the names, across them
        get = lambda n, m: s.get(n, m) if down else s.get(m, n)
        number = lambda x: x is not None and (x.value is not None or bool(x.formula))
        name = lambda x: x is not None and bool(x.text) and not _SUM.search(x.text)

        def all_next(first: int, fits: Callable[[int], bool]) -> list[int]:
            out = []
            while len(out) < 5000 and fits(first + len(out)):
                out.append(first + len(out))
            return out
        lines, points = {x[j] for v, _ in its for x in v}, {x[i] for v, _ in its for x in v}
        at, heads = {x[j] for x in names}, {x[i] for _, tx in its for x in tx}
        along = all_next(max(points) + 1, lambda n: all(number(get(n, m)) for m in lines) and (len(at) != 1 or name(get(n, *at))))
        return down, along, all_next(max(lines) + 1, lambda m: len(heads) == 1 and name(get(*heads, m)) and all(number(get(n, m)) for n in points))

    def fresh(self, s: Any, x: int, a: Area, row: bool) -> bool:
        """Was this row, or column, filled with the same call?"""
        if self.f.was is None:
            return False
        if self.f.old is None:
            self.f.old = type(self.f)(self.f.was)
        old = self.f.old.sheet(s.name)
        cells = [(x, c) for c in range(a[1], a[3] + 1)] if row else [(r, x) for r in range(a[0], a[2] + 1)]
        return old is not None and not any((c := old.get(*at)) is not None and c.text for at in cells)


_SUM = re.compile(r"合\s*计|总\s*计|小\s*计|共\s*计|平均|累计|total|sum|average", re.I)


def _longer(ref: str, down: bool, last: int, new: int) -> str:
    """'销售'!$B$2:$B$5, down to another row, or to the right to another column. All from 0."""
    def one(m: re.Match) -> str:
        end = m[3] or m[2]
        at = corners(end)
        if at is None or at[0 if down else 1] != last:
            return m[0]
        row, column = (new, at[1]) if down else (at[0], new)
        return f"{m[1]}{m[2]}:{'$' * end.startswith('$')}{column_name(column)}{'$' * ('$' in end[1:])}{row + 1}"
    return re.sub(r"((?:'(?:[^']|'')*'|[^'(),!]+)!)(\$?[A-Z]{1,3}\$?\d+)(?::(\$?[A-Z]{1,3}\$?\d+))?", one, ref)


# ---------- the same for all ----------

def _up(n: _Node, names: tuple[str, ...]) -> _Node:
    while n is not None and n.name not in names:
        n = n.up
    if n is None:
        raise office.Unreadable("里面的图坏了，改不了")
    return n


def _whole(n: _Node) -> _Node:
    """With what is there of the same for older programs."""
    return n.up.up if n.up is not None and n.up.name == "Choice" and n.up.up.name == "AlternateContent" else n


def _bare(which: str) -> str:
    """「表「六月」里的图」, without the quotes around the whole of it."""
    x, depth = which.strip(), 0
    if x[:1] != "「" or x[-1:] != "」" or not re.match(rf"「\s*第\s*(?:{_N})\s*[页张]", x) and "「" not in x[1:]:
        return x
    for i, c in enumerate(x):
        depth += (c == "「") - (c == "」")
        if depth == 0:
            return x[1:-1] if i == len(x) - 1 else x
    return x


def _alone(frame: _Node) -> bool:
    """Not in a group: that has a scale of its own."""
    up = frame.up
    while up is not None:
        if up.name == "grpSp":
            return False
        up = up.up
    return True


def changed(data: bytes, lines: list[tuple[str, Rows | None]], copy: office_charts.Copy | None = None, track: bool = False, before: bytes | None = None, name: str = "", more: bool = False) -> tuple[bytes, list[str]]:
    """The file with its charts changed as these lines say, each with the table that came along with it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed.
    copy: the chart of a line that names an Excel file. before: a workbook as it was before its cells were changed; name: where it lies; more: something else in the file changes as well, so that charts
    which are all as they should be already are no reason to refuse."""
    what = office.kind(data)
    try:
        try:
            f = office_add._File(data, before) if what == "xlsx" else (office_into._Deck if what == "pptx" else office_into._Document)(data, copy, track)
        except office.Unreadable as e:
            raise office.Unreadable(re.sub("加不了图表?", "改不了图", str(e))) from e
        f.name = name
        with f.z:
            c = (_InBook if what == "xlsx" else _InDeck if what == "pptx" else _InDocument)(f)
            todo = []
            for line, rows in lines:  # all are found as the file is now
                try:
                    o = order(line, rows is not None)
                    todo.append((line, rows, o, c.pick(o)))
                except Cannot as e:
                    raise Cannot(f"「{line.strip()}」：{e}") from None
            notes: dict[int, str] = {}
            same: list[str] = []
            for i, (line, rows, o, t) in sorted(enumerate(todo), key=lambda x: x[1][2].gone):
                try:
                    if o.gone and any(t is x[3] and x[2] is not o for x in todo):
                        raise Cannot("这张图在另一行里也写了，不能又删又改。")
                    notes[i] = f"{c.do(line, o, t, rows)}。"
                except Same as e:
                    notes[i] = str(e)
                    same.append(f"「{line.strip()}」：{e}")
                except Cannot as e:
                    raise Cannot(f"「{line.strip()}」：{e}") from None
            if len(same) == len(todo) and not more:
                raise Cannot("\n".join(same))
            after = office_edit.rezipped(data, c.written())
        office.read(after)  # it can still be read
        return after, [notes[i] for i in sorted(notes)] + ["图里的数抄自文件里的表格，以后改了表格，图不会跟着变"] * bool(what != "xlsx" and f.of_table)
    except (Cannot, office.Unreadable):
        raise
    except (*office.BROKEN, LookupError, AttributeError, TypeError, RecursionError, AssertionError) as e:
        log.info("no change to the charts of this file", exc_info=True)
        raise office.Unreadable("里面的图认不出来，改不了") from e
