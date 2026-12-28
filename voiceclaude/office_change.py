"""Changes to charts that are in an Excel, Word or PowerPoint file already: the line "改图：第 3 页的图，换成折线图" (office_order.py reads it) finds its chart, whoever has made it. Only the parts of that
chart are written anew (office_redraw.py), and what shows it gets a few words changed; all others stay as they are, byte for byte. When it is not clear which chart is meant, or what cannot be done with it, the
whole of it is refused."""
from __future__ import annotations

import contextlib
import dataclasses
import html
import io
import logging
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator
from xml.etree import ElementTree as ET

from . import office, office_add, office_charts, office_edit, office_into, office_redraw, office_room
from .office import column_name
from .office_add import rels_part
from .office_charts import Chart, Look, says_unit
from .office_choice import _found, is_time, listed
from .office_edit import _attr, _Node
from .office_into import Rows
from .office_make import REL, esc, literal
from .office_order import CAN, Order, order
from .office_redraw import Drawn, Points
from .office_tables import Area, Cell, corners, named, within
from .office_wish import ROUND, Cannot, Unknown, Wish, alike, bare_name, unit_in, unit_line, unit_of, with_unit

log = logging.getLogger(__name__)

_PLAIN = {"柱形图", "堆积柱形图", "条形图", "堆积条形图", "折线图", "饼图"}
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
_KINDS = (("＋", r"柱[形状]?图?\s*[＋+加和]\s*折线|组合|混合|双轴|柱线"), ("条形图", r"条形|横条|横向柱形?|横向柱状"), ("柱形图", r"柱形?|柱状|column|bar"), ("折线图", r"折线|曲线|趋势|走势|line"), ("复合饼图", "复合饼"), ("饼图", r"饼形?|饼状|pie"), ("圆环图", r"圆环|环形|环状|环(?=图)|doughnut|donut"), ("面积图", "面积|area"),
          ("散点图", "散点|scatter"), ("气泡图", "气泡"), ("雷达图", "雷达|radar"), ("股价图", "股价"), ("曲面图", "曲面"), ("瀑布图", "瀑布"), ("树状图", "树状"), ("旭日图", "旭日"), ("漏斗图", "漏斗"), ("箱形图", "箱[形线]"),
          ("直方图", "直方"), ("地图", "地"))
_KIND = re.compile(rf"(百分比堆[积叠]|堆[积叠])?[式型]?的?(?:{'|'.join(f'({words})' for _, words in _KINDS)})(?:统计|\s?chart|)(?:图表?|(?<=chart)|(?<=bar)|(?<=line)|(?<=pie))", re.I)
_NTH = re.compile(rf"(?<!倒数)第\s*({_N})\s*[张个幅]\s*(?=图|chart|堆|百分比|{'|'.join(words for _, words in _KINDS)})|(?:^|(?<=[\s的里上，,]))图表?\s?(\d{{1,2}}(?:[-.–—]\d{{1,2}})?)(?!\d)", re.I)
_ALONE = re.compile(rf"第\s*({_N})\s*[张个幅]\s*$")
_PILED = re.compile(r"(?:百分比)?堆[积叠][式型]?的?(?=\s*(?:(?:那|这)?一?[张个幅]?\s*图|(?:那|这)?一?[张个幅]?\s*$))")
_LAST = re.compile(rf"(?:倒数第\s*({_N})\s*[张个幅]|最后(?:面的?)?一?[张个幅])\s*(?=图|chart|堆|百分比|{'|'.join(words for _, words in _KINDS)}|$)", re.I)
_BOTH = re.compile(rf"第\s*(?:{_N})\s*[页张个幅]?(?:的?图表?)?\s*(?:、|和|及|与|以及|跟|，|,)\s*第?\s*(?:{_N})\s*[页张个幅]\s*(?:的?图表?)?\s*$")  # 第 3 页和第 5 页的图
_UNDER = re.compile(r"\s*(?:这|那)?(?:一?[节章段部]分?)?\s*的?\s*(?:下[面方边]|底下|之下)")
_BY_IT = re.compile(r"(?P<side>[左右][上下]?|[上下])(?:[边侧面方角]|(?=\s*(?:的|那|这|$)))|底下|(?<!最)(?:[之以]?[前后](?:[面边方侧]|(?=的?(?:那|这)?一?[张个幅页]))|[之以][前后])|旁[边侧]?|隔壁|对面|紧?[接挨]着|(?<!最)[上下]一?[张个幅页]")
_ON = re.compile(rf"(?<!图)(?:(?:工作)?表|sheet)\s*({office_into._QUOTE})|({office_into._QUOTE})\s*(?:这|那)?一?[张个]?\s*(?:工作)?表", re.I)
_SIDES = (("左", 0, min), ("右", 0, max), ("上", 1, min), ("下", 1, max))
_SAYS_NOTHING = re.compile(r"(?:在|的|里面?|[（）()]|上面?|之?[下后旁底][面边]?|中|那|这|该|唯?一|[张个幅页处]|图形?|文件|文档|报告|幻灯片|演示文稿|(?:工作)?表|位置|[。，,；;、：:.＋+]|word|excel|ppt|chart|slide|page|the|on|in|of|at)+", re.I)  # (nothing in it may be read in two ways: 图表 is 图 and 表)
_DRAWS = re.compile(r"[（(]画的是(?:[^（）()]|[（(][^（）()]*[）)])*[）)]")  # (the second kind: 金额（元）)
_AROUND = re.compile(r"^(?:关于|叫做?|名为|标题(?:是|为|叫)?|画着?)|的?(?:那|这)?一?[张个幅]?(?:图表?|图形|\s?chart)?的?$", re.I)


def _open(name: str, kept: list[str]) -> str:
    return kept[i] if len(name) == 1 and 0 <= (i := ord(name) - 0xE000) < len(kept) else name.strip()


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
            while up is not None and up.name not in ("Fallback", "del", "moveFrom"):  # a copy for older programs; what is marked as deleted, which nobody reads there any more
                up = up.up
            if up is None:
                yield n, rid, part, kind == "chartEx", n

    def known(self, t: Shown) -> None:
        """Fills in what the chart itself says."""
        try:
            t.kind, t.title, table, _, _ = found = office._chart(ET.fromstring(self.text(t.part)))
            t.names, t.places = table[0][1:] if table else [], [r[0] for r in table[1:]]
            if not t.modern:
                d = Drawn(self.text(t.part)).data(self.cells(t))
                t.names, t.places = d.names, d.places or found.points  # (of a 散点图: what its points are called)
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

        def none(what: str) -> Cannot:
            return Cannot(f"{what}。文件里有 {len(self.all)} 张图：{self.list()}。")
        some, which = self.all, o.which
        if m := _DRAWS.search(which):  # as the list of them has it, for those without a title
            some, which = [t for t in self.all if m[0] in t.said()] or some, which[:m.start()] + " " + which[m.end():]
        text, kept = self.hidden(which)
        if _BOTH.search(text):
            raise none(f"「{o.which}」是好几张图。一行只写一张，分开写")
        self.elsewhere_than(text, o, none)
        nth = _NTH.search(text) or _LAST.search(text)
        if nth is None:
            some = self.narrow(some, text, kept, o, none)
        else:
            draws, some, tail = some, self.counted(self.all, text, nth, kept, o, none), text[nth.end():]
            if m := _KIND.match(tail):  # 第 2 张柱形图
                tail = tail[m.end():]
            with contextlib.suppress(Cannot):
                if not any(some[0] is t for t in draws):
                    raise Cannot("")
                some = self.narrow(some, re.sub(r"^\s*图表?\s*在", " ", tail), kept, o, none)  # what stands behind it is said of the same one: 第 2 张图在第 3 页「费用」的饼图
                nth = None
            if nth is not None:
                raise none(f"第 {self.all.index(some[0]) + 1} 张图是{some[0].said()}，和「{o.which}」对不上")
        if o.perhaps and (o.kind or len(some) > 1 and any(t.kind == o.perhaps for t in some)):  # 第 3 页，柱形图，换成折线图
            some, o.perhaps = self.of_kind(some, o.perhaps, "", none), ""
        if len(some) != 1:
            which = "" if _SAYS_NOTHING.fullmatch(o.which or "图") else f"「{o.which}」"
            raise Cannot(f"{f'{which}对得上 {len(some)} 张图' if which else f'文件里有 {len(some)} 张图'}，不知道{'删' if o.gone else '改'}哪一张：{self.list(some)}。写清楚是哪一张，例如「{'删' if o.gone else '改'}图：第 {self.all.index(some[0]) + 1} 张图{'' if o.gone else '，…'}」。")
        return some[0]

    def hidden(self, which: str) -> tuple[str, list[str]]:
        """With a sign for each name: for what stands in quotes, and for what a chart, its heading or its sheet is called; nothing in it is a page, a kind or a side. And those names."""
        kept: list[str] = []

        def sign(name: str) -> str:
            kept.append(name.strip())
            return f"「{chr(0xE000 + len(kept) - 1)}」"
        if any(which.strip() == f"「{t.title}」" for t in self.all):  # (it may have quotes of its own)
            return sign(which.strip()[1:-1]), kept
        text = re.sub(office_into._QUOTE, lambda m: sign(m[0][1:-1]), _bare(which))
        for name in sorted({x for t in self.all for x in (t.title, *t.called) if len(x) > 1 and x in text}, key=len, reverse=True):
            if not (_SAYS_NOTHING.fullmatch(name) or _KIND.fullmatch(name) or re.fullmatch(rf"第\s*(?:{_N})\s*[页张个幅].{{0,2}}", name)):
                text = re.sub(rf"(?:^|(?<=[\s，,；;：:、的把将在页张图表])){re.escape(name)}(?=$|[\s，,；;、的那这图里中下上后前旁左右])", lambda m: sign(m[0]), text)
        return text, kept

    def elsewhere_than(self, text: str, o: Order, none: Callable[[str], Cannot]) -> None:
        """饼图后面那张图, 第 3 页后面那页的图: not the one that is named, but another one by it. Cannot: which one is not guessed."""
        for m in _BY_IT.finditer(text):
            left = re.sub(rf"(?:倒数)?第\s*(?:{_N})\s*页|最后(?:面的?)?一?页|封面|首页|\bP\s?\d+", " ", text[:m.start()])
            names = "」" in left or bool(_KIND.search(left) or _NTH.search(left) or _ALONE.search(left)) or not _SAYS_NOTHING.fullmatch(left.strip() or "图")
            if m["side"]:
                if _UNDER.match(text, m.start()) and re.search(r"」\s*(?:这|那)?(?:一?[节章段部]分?)?\s*的?\s*$", left) or not names and not re.match(r"[\s的那这]*一?页", text[m.end():]) or re.search(r"[，,；;]\s*$", text[:m.start()]):
                    continue  # 「费用」下面的图: under this heading. 第 3 页左边的图. 第 3 页的饼图，左边那张
            elif left.strip() == text[:m.start()].strip() and not names:  # 后面那张图, of what is not said
                continue
            raise none(f"「{o.which}」说的是旁边的另一张，认不准是哪一张，写「第 2 张图」这样的")

    def counted(self, some: list[Shown], text: str, nth: re.Match, kept: list[str], o: Order, none: Callable[[str], Cannot]) -> list[Shown]:
        """第 2 张图: as the list of them counts, or among those that the words before it name (第 3 页的第 2 张图), or of a kind (第 2 张柱形图)."""
        last = nth.re is _LAST
        said, called = nth[1] or "" if last else nth[1] or nth[2], not last and bool(nth[2])
        head = text[:nth.start()]
        plain = _SAYS_NOTHING.fullmatch(head.strip() or "图") is not None
        kind = _KIND.match(text, nth.end())

        def one(some: list[Shown]) -> list[Shown]:
            if last:
                n = int(x) if (x := office_into._digits(said)).isdigit() else 1
                return some[-n:][:1] if n <= len(some) else []
            return self.nth(some, said, called, none)
        if kind is not None:
            some = self.of_kind(some, next(_KINDS[i][0] for i, x in enumerate(kind.groups()[1:]) if x), kind[1] or "", none)
        if plain:
            return one(some)
        its = self.narrow(some, head, kept, o, none)
        found: list[list[Shown]] = []
        for way in (its, self.all if kind is None and not called and not last else []):
            with contextlib.suppress(Cannot):
                found += [x for x in [one(way)] if x and x[0] in its]
        if not found:
            raise none(f"没有「{o.which}」")
        if found[0] != found[-1] and re.search(r"[，,；;]\s*$", head):  # 柱形图，第 2 张图
            raise Cannot(f"「{o.which}」有两种读法：{self.list([found[-1][0], found[0][0]])}。写「第 N 张图」，按这里的号。")
        return found[0]

    def narrow(self, some: list[Shown], text: str, kept: list[str], o: Order, none: Callable[[str], Cannot]) -> list[Shown]:
        """Those of some that these words can mean."""
        if m := _ON.search(text):
            some, text = self.on_sheet(_open((m[1] or m[2])[1:-1], kept), some, none), text[:m.start()] + " " + text[m.end():]
        words: list[tuple[str, str]] = []

        def quoted(m: re.Match) -> str:
            before, after = m.string[:m.start()], m.string[m.end():]
            words.append((_open(m[1], kept), "under" if _UNDER.match(after) else "in" if m[2] or re.search(r"页\s*$", before) or re.match(r"\s*的?\s*(?:里|中)", after) else "title" if re.search(r"(?:图表?|chart)\s*$", before, re.I) else ""))
            return " "
        rest = re.sub(r"「([^」]*)」(\s*(?:这|那)?一?(?:[节章段]|部分))?", quoted, text)
        rest, some = self.on_page(rest, some, none)
        if joined := max((t.kind for t in some if "＋" in t.kind and t.kind in rest), key=len, default=""):
            some, rest = [t for t in some if t.kind == joined], rest.replace(joined, " ", 1)
        for m in [*_KIND.finditer(rest)]:
            some = self.of_kind(some, next(_KINDS[i][0] for i, x in enumerate(m.groups()[1:]) if x), m[1] or "", none)
            rest = rest.replace(m[0], " ", 1)
        if m := _PILED.search(rest):
            its = [t for t in some if "堆积" in t.kind]
            if not its:
                raise none("没有堆积的图")
            some, rest = its, rest[:m.start()] + " " + rest[m.end():]
        rest, side = self.beside(rest)
        words += [(_AROUND.sub("", x) or x, "") for x in re.split(r"[\s，,；;]+", rest) if x and not _SAYS_NOTHING.fullmatch(x)]
        for x, how in words:
            some = self.by_name(some, x, how, o.gone, none)
        return self.at_side(some, side) if side and len(some) > 1 else some

    def on_page(self, rest: str, some: list[Shown], none: Callable[[str], Cannot]) -> tuple[str, list[Shown]]:
        if m := re.search(rf"第\s*(?:{_N})\s*页", rest):
            raise none(f"{self.main} 里认不出第几页，写图的标题，或者写「第 2 张图」")
        return (_ALONE.sub("", rest), self.nth(some, m[1], False, none)) if (m := _ALONE.search(rest)) else (rest, some)

    def on_sheet(self, name: str, some: list[Shown], none: Callable[[str], Cannot]) -> list[Shown]:
        raise none(f"没有叫「{name}」的工作表")

    def of_kind(self, some: list[Shown], kind: str, piled: str, none: Callable[[str], Cannot]) -> list[Shown]:
        want = {"百": "百分比堆积", "堆": "堆积", "": ""}[piled[:1]] + kind
        its = [t for t in some if t.kind == want or kind == "＋" in t.kind and ("堆积" in t.kind) == bool(piled)] or [t for t in some if (kind in t.kind) and (not piled or "堆积" in t.kind)]
        if not its:
            raise none(f"{'那里' if len(some) < len(self.all) else ''}没有{want if kind != '＋' else '组合图'}")
        return its

    def by_name(self, some: list[Shown], x: str, how: str, gone: bool, none: Callable[[str], Cannot]) -> list[Shown]:
        """how: "title": 图表「费用」; "under": 「费用」下面的图; "in": 第 3 页「费用」, 「费用」里的图."""
        same = lambda a, b: alike(a, b) and alike(b, a)
        title, called = lambda t, x: same(x, t.title), lambda t, x: any(same(x, y) for y in t.called)
        about_title = (lambda t, x: alike(x, t.title), lambda t, x: len(t.title) > 1 and alike(t.title, x))
        about_called, series = lambda t, x: any(alike(x, y) for y in t.called), lambda t, x: any(alike(x, y) for y in t.names)
        ways = {"under": (called, about_called), "in": (called, about_called, title, *about_title, series), "title": (title, *about_title, called, about_called, series)}.get(how) or (lambda t, x: title(t, x) or called(t, x), *about_title, about_called, series)
        for fits in ways:  # what is called exactly so goes before what only sounds like it
            for said in dict.fromkeys((x, re.sub(r"(?:…|\.{3,})$", "", x), x.replace("的", ""), re.sub(r"(?:里面?|[上下底]面|底下|(?:那|这)?一?[节段章页]|部分)$", "", x))):
                if (len(said) > 1 or said == x) and (its := [t for t in some if fits(t, said)]):
                    if fits is series and gone and (t := next((t for t in its if len(t.names) > 1), None)):  # 删掉「三月」
                        i, left = self.all.index(t) + 1, [y for y in t.names if not alike(said, y)]
                        raise Cannot(f"「{x}」是{t.said()}里的一组数，不是一张图。只去掉它，写「改图：第 {i} 张图，数据：{'、'.join(left[:12]) or '…'}」；整张图都不要，写「删图：第 {i} 张图」。")
                    return its
        if len(parts := [y.strip() for y in re.split("[、和与及]", x) if y.strip()]) > 1 and (its := [t for t in some if all(any(alike(y, n) for n in t.names) for y in parts)]):  # 成本和利润
            return its
        raise none(f"没有对得上「{x}」{'下面' if how == 'under' else ''}的图")

    def nth(self, some: list[Shown], said: str, called: bool, none: Callable[[str], Cannot]) -> list[Shown]:
        """第 2 张图; 图 2: the one with this number under it, where they have some."""
        if called and (numbers := self.numbers()):
            plain = lambda x: re.sub("[.–—]", "-", x)
            if its := [t for t in some if t.number and plain(t.number) == plain(said)]:
                return its
            raise none(f"「图 {said}」不是图表，或者认不出它说的是哪一张" if plain(said) in map(plain, numbers) else f"没有「图 {said}」")
        n = int(x) if (x := office_into._digits(said)).isdigit() else 0
        if not 0 < n <= len(some):
            raise none(f"没有第 {said} 张图")
        return [some[n - 1]]

    def numbers(self) -> set[str]:
        """2-1, of all that is called 图 2-1 there."""
        return {t.number for t in self.all if t.number}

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
        if "散点图" not in (t.kind, o.kind):
            o.only_of_dots()
        can = CAN if t.kind != "散点图" else "能改的有标题、数、横轴、纵轴、标签"
        self.of_parts(o, t)
        if o.kind == "＋" and o.wish.second and t.kind in ("折线图", "面积图", "堆积面积图") and not o.parts and not re.search("折线|柱", o.line):  # 右轴：增长率
            raise self.one_scale(t, o.wish.lines)
        if o.wish.second is False and not o.kind and "＋" in t.kind:  # 右轴：无
            o.kind = "＋"
        if o.less:
            called = lambda x, n: alike(x, n) and alike(n, x)
            less = {x: [n for n in t.names if called(x, n)] or [n for n in t.names if called(x, bare_name(n))] for x in o.less}  # 成本, of 成本（万元）
            along = {x: [p for p in t.places if called(x, p)] for x in o.less}
            if not any(less.values()) and all(along.values()):  # 去掉「三月」
                o.wish.only = [p for p in t.places if p and not any(p in some for some in along.values())]
            elif its := [x for x in o.less if not less[x]]:
                raise Cannot(f"{which}里没有叫「{its[0]}」的一组数：它画的是{listed([n for n in t.names if n]) or '没有名字的一组数'}。{can}。")
            else:
                o.wish.only = [n for n in t.names if not any(n in some for some in less.values())]
            if not o.wish.only:
                raise Cannot(f"都去掉，{which}里就没有数了。整张图不要，写「删图：第 {self.all.index(t) + 1} 张图」。")
        if o.wish.each and not o.wish.only and (its := [x for x in re.split(r"[、/]", o.wish.each) if x.strip()]) and all(any(alike(x, n) for n in t.names) for x in its):  # 系列：一月、二月
            o.wish.only, o.wish.each = its, ""
        xml = was = self.text(t.part)
        did, notes, same, self.unit = [], [], ["本来就只有一个刻度"] * (o.wish.second is False and not o.kind), ""
        kind, only = self.kind(o, t), [str(x) for x in o.wish.only]
        if only and not o.numbers() and not rows and (less := self.at_places(t, xml, only)):
            xml, only, o.wish.only = less[0], [], []
            (did if xml != was else same).append(less[1])
        before, anew = xml, bool(o.numbers() or rows or (some := [*only, *o.wish.bars, *o.wish.lines]) and self.elsewhere(t, some))
        if anew:
            new, said, more = self.renewed(t, xml, line, o, rows, kind)
            (did if new != xml else same).append(said if new != xml else re.sub(r"^(?:更新了数（(.*)）|改画(.*))$", lambda m: f"画的就是{(m[1] or m[2]).removeprefix('数取自')}，数是一样的", said))
            xml, notes = new, notes + more
        elif only and not kind:
            d = office_redraw.fewer(Drawn(xml), only, self.cells(t))
            did.append(f"只画{listed(d.data(self.cells(t)).names)}")
            xml = d.xml
        if kind and (kind != t.kind or not anew and (o.wish.bars or o.wish.lines or o.wish.second is not None) and not self.is_so(t, o.wish)):
            xml, more = office_redraw.of_kind(xml, kind, self.look(t, xml), [] if anew else only, self.cells(t), o.wish)
        if kind and kind == t.kind and xml != before and not anew:
            its, now = self.found(t), office._chart(ET.fromstring(xml))
            did.append("柱子和折线换了" if {*its.lines} != {*now.lines} else "折线的刻度放到右边了" if now.second else "折线和柱子用一个刻度了")
            notes += more
        elif kind and kind != t.kind:
            did.append(f"换成了{kind}")
            notes += more
            if only and not anew and (left := Drawn(xml).data(self.cells(t)).names) != t.names:
                did.append(f"只画{listed(left)}")
        elif kind:
            same.append(f"本来就是{kind}")
        title, more = self.entitled(o, t, kind)
        if title is not None:
            linked = Drawn(xml).chart.kid("title", "tx", "strRef")
            new = office_redraw.titled(xml, title)
            if title == t.title:
                same.append(f"标题本来就是「{title}」" if title else "本来就没有标题")
            else:
                did.append((f"标题改成「{title}」" if t.title else f"加了标题「{title}」") if title else "去掉了标题")
                notes += more
            notes += ["标题原来跟着一个格子变，现在写死了"] * (linked is not None and bool(title)) + self.titled(t, title)
            xml = new
        notes += [f"「{x}」没有用上：{can}" for x in o.wish.lost]
        if xml == was or not did:
            raise Same(f"{which}{'，'.join(same) or '已经是这样'}，没有要改的。" + (f"{'；'.join(notes)}。" if notes else ""))
        xml = self.kept(xml)
        ET.fromstring(xml)
        self.out[t.part] = xml
        self.words(t, was, xml)
        self.known(t)
        return "。".join([f"改了{which}：{'，'.join([*did, *same])}", *notes])

    def at_places(self, t: Shown, xml: str, only: list[str]) -> tuple[str, str] | None:
        """数据：一店、二店, or 去掉「三店」, when all of these stand along its axis: the chart without the others, its numbers as they are, and what is told. None: something else is said, or it cannot be done so."""
        if any(alike(x, n) for x in only for n in t.names):
            return None
        d, places = Drawn(xml), t.places
        its = [[i for i, p in enumerate(places) if p == x] or _found(x, places) for x in only]
        keep = sorted({i for some in its for i in some})
        away = [p or "没有名字的一项" for i, p in enumerate(places) if i not in keep]
        if not all(its) or not away:
            return (xml, "画的就是这些") if all(its) else None
        new = office_redraw.at_places(d, keep, len(places))
        return new and (new.xml, f"去掉了{listed(away)}" if len(away) < len(keep) else f"只画{listed([places[i] for i in keep])}")

    def is_so(self, t: Shown, w: Wish) -> bool:
        """Are the lines of this one lines already, and its columns columns?"""
        its, names = self.found(t), t.names
        bars, lines = ([names[i] for i in office_redraw._which(names, x)] for x in (w.bars, w.lines))
        lines = [*lines, *(n for n in its.lines if n not in lines and n not in bars)] if bars and lines else lines or ([n for n in names if n not in bars] if bars else its.lines)
        return {*lines} == {*its.lines} and w.second in (None, its.second) and not w.only

    def one_scale(self, t: Shown, lines: list[str]) -> Cannot:
        if other := next((x for x in lines if not any(alike(x, n) for n in t.names)), ""):
            return Cannot(f"{t.said()}里没有叫「{other}」的一组数：它画的是{listed([n for n in t.names if n]) or '没有名字的一组数'}。要加别的数，写「更新数」和从哪里取：「表：第 1 张」「文件：…」。")
        its = "、".join(lines) or t.names[-1]
        return Cannot(f"{t.said()}只有一个刻度。要两个刻度，得一种画成柱子，一种画成折线：「换成柱形图＋折线图，折线：{its}，右轴：{its}」。")

    def of_parts(self, o: Order, t: Shown) -> None:
        """增长率改成折线: is that one of its series, or what the chart is called?"""
        drawn = {"柱": [n for n in t.names if n not in self.found(t).lines], "折": [*self.found(t).lines]} if (o.swap or o.parts) and "＋" in t.kind else {}
        if o.swap:
            if not drawn:
                raise Cannot(f"{t.said()}里没有柱子和折线两种，没有可以对调的。一组画成折线，写「折线：…」，别的就画成柱子。")
            o.kind, o.wish.lines, o.wish.bars, o.wish.second = "＋", drawn["柱"], drawn["折"], self.found(t).second or None
            return
        if not o.parts:
            return
        names, said, alone = t.names, {}, len(re.split("，", o.which)) == len(o.parts)  # (what is said beside it says which chart)
        for name, kind in sorted(o.parts, key=lambda x: not x[0]):
            if not name:  # all others
                said |= {n: kind for n in names if n not in said}
                continue
            its = drawn[name[0]] if drawn and re.fullmatch("柱[子形状]图?|折线图?", name) else [] if len(names) < 2 or alone and alike(name, t.title) and alike(t.title, name) else [n for x in ([name] if any(alike(name, n) for n in names) else re.split("[、和与及]", name)) if x.strip()
                                                                                            for n in ([n for n in names if n == x.strip()] or [n for n in names if alike(x.strip(), n)] or [""])]
            if not its or "" in its:
                if len(o.parts) == 1 and o.kind:
                    return
                raise Cannot(f"{t.said()}里没有叫「{name}」的一组数：它画的是{listed([n for n in names if n]) or '没有名字的一组数'}。哪一组画成折线，写「折线：…」，别的就画成柱子。")
            said |= dict.fromkeys(its, kind)
        was = self.found(t).lines if "＋" in t.kind else names if t.kind == "折线图" else []
        lines = [n for n in names if said.get(n, "折线图" if n in was else "") == "折线图"]
        if o.right and len(lines) == len(names):
            raise self.one_scale(t, [n for n in names if n in said and len(said) < len(names)])
        o.kind = "折线图" if len(lines) == len(names) else "＋" if lines else t.kind.partition("＋")[0]
        if o.kind == "＋":
            o.wish.lines, o.wish.bars = lines, []
            o.wish.second = True if o.right else o.wish.second

    def entitled(self, o: Order, t: Shown, kind: str) -> tuple[str | None, list[str]]:
        """The title that it gets, None for the one that it has, and what is to be said of that. What its numbers are in goes on standing there: 各店销售额（万元）."""
        was = with_unit(t.title)  # 各店销售额 单位：万元, on two lines
        had = "" if unit_in(was) in ("年", "月", "日", "周", "天") else unit_in(was)
        plain, now = bare_name(was) if had else t.title, o.wish.unit or self.unit
        if o.bare:
            return plain if o.title is None else o.title, []
        if o.title is None and o.wish.unit:
            return f"{plain}（{now}）" if plain else f"单位：{now}", []
        if o.title is None:
            if had and now and unit_of(f"（{now}）") != unit_of(was):
                raise Cannot(f"标题「{t.title}」里写的是{had}，新的数是{now}，对不上。一起写上「标题：{plain}（{now}）」。")
            return None, []
        its = o.wish.unit or had and (self.unit or had)
        if not (o.title and its) or unit_in(o.title) or says_unit(o.title, its) or kind in ROUND and t.kind not in ROUND or o.title == plain and not o.wish.unit:
            return o.title, []
        return f"{o.title}（{its}）", [f"单位「{its}」留在标题后面，不要就写「不要单位」"] * (not o.wish.unit)

    def elsewhere(self, t: Shown, only: list[str]) -> bool:
        """Does the line name something that the chart does not show, but its table may have?"""
        return False

    def kept(self, xml: str) -> str:
        """The chart with the numbers that it keeps as they should be now."""
        return xml

    def kind(self, o: Order, t: Shown) -> str:
        want = o.kind or o.perhaps
        if want == "＋":
            return "堆积柱形图＋折线图" if "堆积柱形图" in t.kind else "柱形图＋折线图"
        if want == "堆积":
            base = next((x for x in ("条形图", "柱形图＋折线图", "柱形图", "面积图") if x in t.kind), "")
            if not base:
                raise Cannot(f"{t.said()}没有堆积的画法。写「堆积柱形图」「堆积条形图」或者「堆积面积图」。")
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
        base, own = kind or t.kind.replace("百分比", ""), office_redraw.ours(self.text(t.part))
        w.kind = base if base in _PLAIN or kind and kind != "散点图" or (own or base in ("柱形图＋折线图", "堆积柱形图＋折线图")) and not kind else _OURS.get(base) or ("堆积柱形图" if "堆积" in base else "柱形图")
        if "＋" in w.kind and not kind and w.only and not self.of_places(t, w):  # one of the two may be wanted only
            left = [x for x in w.only if any(alike(x, y) for y in self.found(t).lines)]
            w.kind = "折线图" if len(left) == len(w.only) else base if left or w.bars or w.lines else base.partition("＋")[0]
        if w.kind == "散点图":  # what the line does not say stays: both axes, the line through the points, and what they are called by
            its = self.found(t)
            w.axis, w.trend = w.axis or next(iter((its[2] or [[]])[0]), ""), w.trend or its.trend
            w.only = w.only or [*t.names] * (not w.up and all(t.names))
            if not w.marks and not w.unmarked:
                w.marked = [x for x in its.points if x]
                w.unmarked = not w.marked
        if w.kind in ROUND and (len(t.names) > 1 or t.kind not in ("饼图", "圆环图")):  # a ring may have several; and what becomes a pie does not lose all of them but the first without a word: of_kind asks which
            w.kind = "柱形图"
        w.untitled = True
        return w

    def of_places(self, t: Shown, w: Wish) -> bool:
        """数据：1月、2月: these stand along the axis, and all that is drawn stays."""
        return not any(alike(x, y) for x in w.only for y in t.names) and (any(alike(x, y) for x in w.only for y in t.places) or all(is_time(str(x)) for x in w.only))

    def drawn_as(self, t: Shown, chart: Chart) -> str:
        """The new numbers come into the chart as it is, and then it becomes another kind. Of ours that is both columns and lines perhaps only one of the two is left."""
        return chart.kind if "＋" in t.kind and office_redraw.ours(self.text(t.part)) else t.kind

    def found(self, t: Shown) -> office.Drawn:
        return office._chart(ET.fromstring(self.text(t.part)))

    def same_series(self, t: Shown, w: Wish, drawn: Callable[[Wish], tuple], way: str = "") -> tuple[tuple, list[str]]:
        """The chart of the new numbers with the series that it has had, and what else the table holds. drawn: makes it, for a wish; way: 行 when its series are rows now, 列 when they are columns, "": nobody knows."""
        names, held, said = [x for x in t.names if x], {}, []
        if "＋" in w.kind and "＋" in t.kind and not (w.bars or w.lines):  # what was a line is one again
            its = self.found(t)
            held = {"lines": x, "second": w.second if w.second is not None else its.second} if (x := [x for x in its.lines if not w.only or self.of_places(t, w) or any(alike(x, y) for y in w.only)]) else {}
        free = lambda w: dataclasses.replace(w, only=[*w.only], lost=[], **held)

        def anew() -> tuple:
            """The way round that it has now; a new chart would perhaps be turned."""
            for by in () if w.by else (way,) if way else ("列", "行") if names else ():
                with contextlib.suppress(Cannot):
                    its = drawn(dataclasses.replace(free(w), by=by))
                    if way or any(alike(x, s.name) and alike(s.name, x) for s in its[0].series for x in names):
                        return its
            if not held:
                return drawn(free(w))
            with contextlib.suppress(Unknown):
                return drawn(free(w))
            was = held.pop("lines")
            held.clear()
            if some := [x for x in was if has(x)]:  # one of its lines is gone
                held["lines"] = some
                return drawn(free(w))
            its = drawn(free(w))
            if any(s.line and alike(s.name, x) and alike(x, s.name) for s in its[0].series for x in names if x not in was):  # all of them are, and no column takes the place
                its = drawn(dataclasses.replace(free(w), kind=w.kind.partition("＋")[0], second=None))
                said.append("没有折线了，都画成柱子")
            return its

        def has(x: str) -> bool:
            try:
                drawn(dataclasses.replace(w, only=[x], bars=[], lines=[], second=None, lost=[]))
            except Unknown:
                return False
            except Cannot:
                pass
            return True
        if w.only or w.all or w.by or w.area or w.bars and w.lines or not names or len(names) < len(t.names):
            return anew(), said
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
            return anew(), said
        more: list[str] = []
        for way in (by,) if by else ("列", "行"):  # the same way round as they are found
            with contextlib.suppress(Cannot):
                its_all = [s.name for s in drawn(dataclasses.replace(free(w), by=way))[0].series if s.name]
                if all(any(alike(x, y) for y in its_all) for x in names):
                    more = [x for x in its_all if x not in [s.name for s in its[0].series]]
                    break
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
                types = re.sub(rf"<(?:[\w.-]+:)?Override\b[^>]*?\sPartName\s*=\s*[\"']/{re.escape(n)}[\"'][^>]*?(?:/>|>\s*</(?:[\w.-]+:)?Override\s*>)", "", types, flags=re.I)
            self.out["[Content_Types].xml"] = types
        for x in self.out.values():
            if isinstance(x, str):
                ET.fromstring(x)
        return self.out


def described(xml: str) -> str:
    """The chart in words, as office_charts.said has them."""
    found = office._chart(ET.fromstring(xml))
    kind, title, table, _, _ = found
    along = office_charts.Series(table[0][0] if table else "", [], "", "") if kind == "散点图" else None
    return office_charts.said(Chart(kind, title, "", found.points, "", "", [office_charts.Series(x, [], "", "") for x in (table[0][1:] if table else ())], "", False, [], own=found.table() or [[]], along=along))


def _without_relation(rels: str, rid: str) -> str:
    return re.sub(rf"<(?:[\w.-]+:)?Relationship\b[^>]*?\sId\s*=\s*[\"']{re.escape(rid)}[\"'][^>]*?(?:/>|>\s*</(?:[\w.-]+:)?Relationship\s*>)", "", rels, count=1)


# ---------- in a document and on slides: the numbers are a copy ----------

class _WithBook(_Changes):
    """Each chart has a small workbook of its own that holds its numbers."""

    def renewed(self, t: Shown, xml: str, line: str, o: Order, rows: Rows | None, kind: str) -> tuple[str, str, list[str]]:
        f, w = self.f, self.wished(t, o, kind)
        book = self.book(t, xml)
        if not (rows or w.file or (w.sheet or w.area) and f.tables):
            i = self.own_table(t)
            w.sheet = f"第 {i + 1} 张"
        near = [x for x in f.tables if x.at == t.page]
        where = f"这份 {self.main} 里"
        f.of_table = False
        (chart, data, its), more = self.same_series(t, w, lambda w: f.chart(line, w, rows, f.tables, near, where))
        chart.kind, self.unit = self.drawn_as(t, chart), _unit(chart)
        if its is not None:
            f.of_table = True
        source = next((x for x in chart.notes if x.startswith("数取自")), "")
        if its is not None and not source:
            source = f"数取自{f'第 {its.at + 1} 页' if its.page else '文件里'}的表格{f'「{its.name}」' if its.name and not its.page else ''}"
        source = re.sub(r"\0(\d+)\0", lambda m: str(int(m[1]) + 1), source) or "数取自这次给的表格"
        notes = [x for x in chart.notes if not x.startswith("数取自")]
        xml, changed = office_redraw.with_numbers(xml, chart, self.look(t, xml), True, chosen=bool(w.only or w.bars and w.lines))
        xml, kept = self.keep(t, xml, book, data)
        return self.with_book(t, xml), f"更新了数（{source}）", [*changed, *more, *notes, *_title_of_old(t, chart, o, (self.found(t)[2] or [[]])[0] if t.kind == "散点图" else []), *kept]

    def own_table(self, t: Shown) -> int:
        """The table of the file that the chart is of: with all its series, and at least half of its names along the axis."""
        if not self.f.tables:
            raise Cannot(f"图里的数是抄过去的，这份 {self.main} 里没有表格可以照着更新。写清楚从哪里取：「文件：费用.xlsx，表：六月」，或者把新的数写成表格放在这一行上面。")
        its = []
        dots = self.found(t)[2][0][:1] if t.kind == "散点图" else []  # its points stand where they stand, and may have no names
        for i, x in enumerate(self.f.tables):
            rows = literal(x.rows)
            ways = (rows, [list(r) for r in zip(*(r + [""] * (max(map(len, rows)) - len(r)) for r in rows))])
            if dots:
                if rows and all(any(alike(n, y) or alike(y, n) for y in rows[0]) for n in (*dots, *t.names) if n):
                    its.append(i)
            elif any(way and all(any(alike(n, y) or alike(y, n) for y in way[0][1:] if y) for n in t.names if n) and 2 * sum(p in [r[0] for r in way[1:]] for p in t.places) >= len(t.places) > 0 for way in ways):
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
        if re.match(r"(?:word|ppt)/", target) and target not in self.pack.names:  # it was in the file once
            return ""
        if target and target not in self.pack.names:
            raise Cannot(f"这张图的数连着外面的 Excel 文件「{target.replace(chr(92), '/').rpartition('/')[2]}」，不在这份 {self.main} 里。先改那份 Excel，再请用户在 {self.main} 里点图，选「更新链接」。")
        return target

    def keep(self, t: Shown, xml: str, old: str, data: bytes) -> tuple[str, list[str]]:
        """The new workbook in the place of the old one, or the new numbers in the old one when it holds more than them. The chart, and what is to be said."""
        others, notes = any(source != t.part for source, _ in self.users(old)), []
        if old and not others:
            if its := _one_sheet_more(self.f.z.read(old), data, Drawn(self.text(t.part))):
                self.out[old], name = its
                d = Drawn(xml)
                edits = [(n.inner, n.close, re.sub(r"(?:'(?:[^']|'')*'|[^'!,()]+)!", lambda _: esc(f"'{name}'!"), xml[n.inner:n.close])) for s in d.sers for n in s.all("f")]
                return office_edit._put(xml, edits), [f"图里带的那份 Excel 还有别的内容，都留着；新的数在它的工作表「{name}」里"]
            if old.lower().endswith(".xlsx"):
                self.out[old] = data
                return xml, notes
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
        return xml, notes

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


def _one_sheet_more(old: bytes, new: bytes, d: Drawn) -> tuple[bytes, str] | None:
    """The workbook of a chart, with its new numbers on a sheet of their own, and what that is called; the other sheets stay. None: there is nothing in it but what the chart shows. d: the chart as it was."""
    if d.ours:
        return None
    refs = [re.fullmatch(r"(?:'((?:[^']|'')*)'|([^'!,()]+))!(.+)", x) for s in d.sers for k in ("tx", "cat", "val") if (x := d.points(s.kid(k)).at)]
    homes, spots = {(m[1] or "").replace("''", "'") or m[2] for m in refs if m}, [a for m in refs if m and (a := corners(m[3]))]
    if not spots or len(homes) != 1:
        return None
    home, box = homes.pop(), (min(a[0] for a in spots), min(a[1] for a in spots), max(a[2] for a in spots), max(a[3] for a in spots))
    try:
        f = office_add._File(old)
        with f.z:
            parts = {name: part for name, part, _ in f.book.sheets}
            inside = lambda r, c: box[0] <= r - 1 <= box[2] and box[1] <= c <= box[3]
            if home in parts and len(parts) == 1 and all(inside(r, c) and not formula or not value and not formula for r, line in f.book.rows(parts[home]) for c, value, formula in line):
                return None
            with zipfile.ZipFile(io.BytesIO(new)) as z:
                sheet = re.sub(r"\s(?:s|tabSelected)=\"\d+\"", "", z.read("xl/worksheets/sheet1.xml").decode())
            if re.fullmatch(r"图表数据(?: \d+)?", home):  # we have put it there
                return office_edit.rezipped(old, {parts[home]: sheet}), home
            name = next(x for i in range(1, 10_000) if (x := f"图表数据{f' {i}' if i > 1 else ''}") not in parts)
            main, part = f.pack.main, f.free("xl/worksheets/sheet{}.xml")
            text, (rid, rels) = f.text(main), f.related(main, "worksheet", part)
            its = [*re.finditer(r"<((?:[\w.-]+:)?)sheet\s[^>]*?(?:/>|>\s*</(?:[\w.-]+:)?sheet\s*>)", text)]
            by, number = re.search(r"\s([\w.-]+:id)\s*=", its[-1][0])[1], max(int(x) for m in its for x in re.findall(r"\ssheetId\s*=\s*[\"'](\d+)", m[0])) + 1
            text = f'{text[:its[-1].end()]}<{its[-1][1]}sheet name="{name}" sheetId="{number}" {by}="{rid}"/>{text[its[-1].end():]}'
            types = f.typed([(part, "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")], [part])
            return office_edit.rezipped(old, {main: text, f.pack.real(rels_part(main)): rels, "[Content_Types].xml": types, part: sheet}), name
    except (Cannot, *office.BROKEN, office.Unreadable, LookupError, TypeError):
        log.info("the workbook of this chart is written anew", exc_info=True)
        return None


def _unit(chart: Chart) -> str:
    """What its numbers are in, as far as its names tell."""
    return next((u for x in (*(s.name for s in chart.series), chart.title) if (u := unit_in(x) or unit_line(x))), "")


def _title_of_old(t: Shown, chart: Chart, o: Order, was: list[str]) -> list[str]:
    """A title that is the name of a series which is not there any more. was: how its table was headed."""
    if o.title is None and t.title and chart.along and len(was) == 2:  # 广告费和销售额
        old, new = (f"{bare_name(x)}和{bare_name(y)}" for x, y in (was, (chart.along.name, chart.series[0].name)))
        return [f"标题还是「{t.title}」，新的数是「{new}」：要一起改就写「标题：…」"] if alike(old, t.title) and not alike(new, t.title) else []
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
        m = re.search(r"(?<![\u4e00-\u9fff])(?:最|靠)?([左右][上下]|[左右上下])(?:[边侧面方角]|半(?![年场月天])|(?=的|那|\s|$))", rest)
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
        frame = t.frame
        while frame.up.name == "grpSp" and all(k is frame or k.name in ("nvGrpSpPr", "grpSpPr", "extLst") or any(e[0] <= k.start and k.end <= e[1] for e in its) for k in frame.up.kids):  # nothing else is in its group
            frame = frame.up
        shapes = {_attr(xml, n, "id") for n in frame.all("cNvPr")}  # also those of the groups that go with it
        timing = next((n for n in office_edit._tree(xml).all("timing")), None)
        if timing is not None and shapes & (moved := {_attr(xml, n, "spid") for name in ("spTgt", "bldP", "bldGraphic", "bldOleChart", "bldDgm") for n in timing.all(name)}):
            if moved - shapes - {_attr(xml, n, "id") for x in self.gone if x.host == t.host for n in x.frame.all("cNvPr")}:
                raise Cannot(f"{t.said()}带动画，和这一页别的动画连在一起，删了会乱。请用户在 PowerPoint 里点图，按 Delete。")
            its[:] = [e for e in its if e[:2] != (timing.start, timing.end)] + [(timing.start, timing.end, "")]
        its[:] = [e for e in its if not (frame.start <= e[0] and e[1] <= frame.end)]
        return frame.start, frame.end, ""


class _InDocument(_WithBook):
    main = "Word"

    def charts(self) -> Iterator[Shown]:
        f, blocks = self.f, self.f.blocks
        said = lambda n: "".join(html.unescape(x) for x in re.findall(r"<(?:\w+:)?t(?:\s[^>]*)?>([^<]*)<", f.xml[n.start:n.end])).strip()
        shows = lambda n: any(True for name in ("drawing", "pict", "object") for _ in n.all(name))
        of_all = [(b.node, b.text, b.rows is not None) for b in blocks]
        whole = _captioned([(shows(n), "" if table else x, table) for n, x, table in of_all])
        self.called = {m[1] for _, x, table in of_all if not table and (m := _FIGURE.match(x))}
        within: dict[int, dict[int, tuple[str, int]]] = {}  # of the tables that hold charts: where a paragraph begins -> what stands under it, or over it
        for i, (table, _, is_table) in enumerate(of_all):
            if is_table and shows(table):
                rows, its = [[c for c in r.kids if c.name == "tc"] for r in table.all("tr")], within.setdefault(i, {})
                for column in range(max(map(len, rows), default=0)):
                    some = [p for r in rows if column < len(r) for p in r[column].all("p")]
                    pairs = _captioned([(shows(p), said(p), False) for p in some])
                    its |= {some[k].start: (said(some[j]), 1 if j >= k else -1) for k, j in pairs.items()}
                    self.called |= {m[1] for p in some if (m := _FIGURE.match(said(p)))}
        self.captions: dict[int, tuple[str, int]] = {}
        for n, rid, part, modern, _ in self.on(f.part, f.xml):
            i = next((i for i, b in enumerate(blocks) if b.node.start <= n.start < b.node.end), 0)
            head = next((k for k in range(i, -1, -1) if blocks[k].rank is not None), None) if blocks else None
            p = n
            while p is not None and p.start not in within.get(i, {}):
                p = p.up
            name, side = within[i][p.start] if p is not None else (of_all[whole[i]][1], 1 if whole[i] >= i else -1) if i in whole else ("", 0)
            m = _FIGURE.match(name)
            where = f"「{office_into._said(blocks[head].text, 20)}」下面" if head is not None else "正文里"
            frame = _whole(_up(n, ("drawing", "pict")))
            self.captions[frame.start] = (name, side)
            yield Shown(part, f.part, rid, frame, i, where, [x for x in (blocks[head].text if head is not None else "", office_edit._MARKS.sub("", blocks[head].text, 1) if head is not None else "", name, name[m.end():] if m else "") if x],
                        modern=modern, number=m[1] if m else "")

    def numbers(self) -> set[str]:
        return self.called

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
        up = t.frame
        while up is not None:
            if up.name == "sdt" and any(_attr(self.f.xml, k, "val") in ("contentLocked", "sdtContentLocked") for k in (up.kid("sdtPr").kids if up.kid("sdtPr") is not None else ()) if k.name == "lock"):
                raise Cannot(f"{t.said()}在锁定的内容控件里，改不了。请用户在 Word 的「开发工具」里先取消锁定。")
            up = up.up
        return super().do(line, o, t, rows) + ("。Word 不给图里的改动留修订痕迹" if self.f.track and not o.gone else "")

    def deleted(self, t: Shown) -> list[str]:
        f = self.f
        if any(True for name in ("wgp", "wpc", "grpSp") for _ in t.frame.all(name)):
            raise Cannot(f"{t.said()}和别的图、文字框组合在一起，单独删不了，没有动。请用户在 Word 里先取消组合，或者点中它再按 Delete。")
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
        name, side = self.captions.get(t.frame.start, ("", 0))
        if name:
            notes.append(f"图{'下' if side > 0 else '上'}面那一行「{office_into._said(name, 30)}」还在：要一起删，用 old_text 写它，new_text 留空")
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


_FIGURE = re.compile(r"^\s*(?:图表?|figure|fig\.?)\s*([\dA-Z一二三四五六七八九十]{1,3}(?:[-.–—]\d{1,3})*)\s*[:：、.．]?\s*(?!中|里|所示|显示|可)", re.I)
_SOURCE = re.compile(r"\s*(?:(?:数据|资料|图片)?来源|注|备注|说明|单位|source|note)\s*[:：]", re.I)


def _captioned(some: list[tuple[bool, str, bool]]) -> dict[int, int]:
    """Which paragraph is the caption of which: 图 1 …, right under its picture or right over it, as most of them stand here; each belongs to one. some: does it show something, what it says, is it a table?"""
    ways: list[dict[int, int]] = []
    for step in (-1, 1):  # the picture stands before its caption, or after it
        its: dict[int, int] = {}
        for k, (shows, text, table) in enumerate(some):
            if table or not _FIGURE.match(text):
                continue
            j = k if shows else k + step
            while j != k and 0 <= j < len(some) and not some[j][0] and not some[j][2] and (not some[j][1].strip() or _SOURCE.match(some[j][1])):
                j += step
            if 0 <= j < len(some) and some[j][0]:
                its.setdefault(j, k)
        ways.append(its)
    return ways[0] if len(ways[0]) >= len(ways[1]) else ways[1]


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
        if not (w.sheet or w.area or w.only or w.all or w.by or w.axis or w.each or w.bars or w.lines):
            return self.once_more(t, d, bool(kind or o.wish.unit or o.bare) or o.title is not None)
        refs = [x for s in d.sers for k in office_redraw.HELD if (x := d.points(s.kid(k)).at)]
        homes = {self.places(x)[0].name for x in refs if self.places(x)}
        if not w.sheet and "!" not in w.area and len(homes) == 1:
            w.sheet = homes.pop()
        if not w.area and not o.wish.sheet and (a := self.hull(refs)):
            wide = [x.area for x in self.f.sheet(w.sheet).tables() if within(a, x.area)] if (w.all or w.only or w.bars or w.lines or w.kind == "散点图") and w.sheet and self.f.sheet(w.sheet) else []  # another choice of the columns of its table
            w.area = named(wide[0] if len(wide) == 1 else a)
            if (w.bars or w.lines) and not (w.bars and w.lines or w.only or w.all or w.by or w.axis or w.each) and all(t.names):  # and nothing else that stands in the table
                w.only = [*t.names]
        flat = [len({r for r, _ in x[1]}) == 1 < len(x[1]) for s in d.sers if (ref := d.points(s.kid("val")).at) and (x := self.places(ref))]
        table: list[Any] = []

        def drawn(w: Wish) -> tuple:
            its = self.f.table(w)
            table[:] = [its]
            w.near = its.unit
            chart, nothing = office_charts._drawn(its.rows, w, lambda r, c: True, lambda some: office_add._refs(its, some), its)
            return chart, office_add._said_of(its, chart, nothing)
        (chart, told), more = self.same_series(t, w, drawn, "行" if flat and all(flat) else "列" if flat and not any(flat) and len(flat) > 1 else "")
        chart.kind, self.unit = self.drawn_as(t, chart), _unit(chart)
        new, changed = office_redraw.with_numbers(xml, chart, self.look(t, xml), False, self.of_cells, bool(o.wish.only or w.bars and w.lines))
        now = Drawn(new)
        area = self.hull([x for s in now.sers for k in office_redraw.HELD if (x := now.points(s.kid(k)).at)]) or table[0].area
        return new, f"改画表「{table[0].sheet.name}」的 {named(area)}", [*changed, *more, *told, *chart.notes, *_title_of_old(t, chart, o, (self.found(t)[2] or [[]])[0] if t.kind == "散点图" else [])]

    def hull(self, refs: list[str]) -> tuple[int, int, int, int] | None:
        at = [x for ref in refs if (its := self.places(ref)) for x in its[1]]
        return (min(r for r, _ in at), min(c for _, c in at), max(r for r, _ in at), max(c for _, c in at)) if at else None

    def once_more(self, t: Shown, d: Drawn, more: bool = False) -> tuple[str, str, list[str]]:
        """更新数: the numbers that the chart keeps, taken anew from its cells; and the rows that came right below them with the same call. more: something else is to be done as well."""
        refs = [d.points(s.kid(k)).at for s in d.sers for k in office_redraw.HELD]
        some = [x for x in refs if x]
        if any(self.places(x) is None for x in some or [""]):
            raise Cannot(("这张图画的是另一份文件里的格子，这里更新不了" if any("[" in x for x in some) else "这张图没有写它画的是哪些格子" if not some else "这张图用名称，或者用整列、整行指格子，这里算不出是哪些；Excel 打开时它自己会更新")
                         + "。要它画这份文件里固定的一块，写「区域：A1:C8」。")
        s, a, new, notes = self.places(some[0])[0], self.hull(some), d, []
        homes = [*dict.fromkeys(self.places(x)[0].name for x in some)]
        down, along, across = self.further(d, s, a) if len(homes) == 1 else (True, [], [])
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
        said = f"表「{s.name}」的 {named(end)}" if len(homes) == 1 else f"{listed([f'表「{x}」' for x in homes])}里的格子"
        if unknown:
            notes.append("横轴的名字有两层，这里没有更新，Excel 打开时会自己更新" if unknown == "两层" else "有的格子是公式，算好的结果要等 Excel 打开时才有，图到那时候会自己更新")
        if xml == d.xml and not more:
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
        name = lambda x: x is not None and bool(x.text) and not office_edit.SUMS.search(x.text)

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


def _opened(what: str, data: bytes, copy: office_charts.Copy | None = None, track: bool = False, before: bytes | None = None) -> Any:
    return office_add._File(data, before) if what == "xlsx" else (office_into._Deck if what == "pptx" else office_into._Document)(data, copy, track)


_OF = {"xlsx": _InBook, "pptx": _InDeck, "docx": _InDocument}


def found(data: bytes) -> list[Shown]:
    """The charts of a file, in the order that they are counted in: 第 2 张图. []: there are none, or nothing can be told of them."""
    what = office.kind(data)
    try:
        f = _opened(what, data)
        with f.z:
            return _OF[what](f).all
    except (Cannot, *office.BROKEN, office.Unreadable, LookupError, AttributeError, TypeError, RecursionError, AssertionError):
        return []


def changed(data: bytes, lines: list[tuple[str, Rows | None]], copy: office_charts.Copy | None = None, track: bool = False, before: bytes | None = None, name: str = "", more: bool = False) -> tuple[bytes, list[str]]:
    """The file with its charts changed as these lines say, each with the table that came along with it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed.
    copy: the chart of a line that names an Excel file. before: the file as it was before its cells, or its words, were changed; name: where it lies; more: something else in the file changes as well, so that charts
    which are all as they should be already are no reason to refuse."""
    what = office.kind(data)
    try:
        try:
            f = _opened(what, data, copy, track, before)
        except office.Unreadable as e:
            raise office.Unreadable(re.sub("加不了图表?", "改不了图", str(e))) from e
        f.name = name
        with f.z:
            c = _OF[what](f)
            first = c
            if before is not None and what != "xlsx":  # 图 2 is the one that was called so when the line was written, also when its caption goes with the same call
                g = _opened(what, before)
                with g.z:
                    old = type(c)(g)
                first = old if [(t.part, t.rid) for t in old.all] == [(t.part, t.rid) for t in c.all] else c
            todo = []
            for line, rows in lines:  # all are found as the file is now
                try:
                    o = order(line, rows is not None)
                    try:
                        t = c.all[first.all.index(first.pick(o))]
                    except Cannot:
                        if first is c:
                            raise
                        t = c.pick(o)
                    todo.append((line, rows, o, t))
                except Cannot as e:
                    said = str(e) if what == "pptx" else str(e).replace("第 3 页的图", "第 1 张图")
                    raise Cannot(f"「{line.strip()}」：{said}") from None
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
