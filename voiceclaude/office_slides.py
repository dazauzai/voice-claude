"""Markdown to PowerPoint, with nothing but the standard library: "# " is the cover (later ones begin a part), "## " a slide,
with its points, tables, pictures and code laid out so that they fit; "图表：柱形图" at a table makes a chart of it, "备注：" is
what the speaker says, "主题：红" before the cover picks the colours. Titles and points are real placeholders of real layouts, so the user can go on in PowerPoint or WPS
and change the design there."""
from __future__ import annotations

import contextlib
import dataclasses
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import office_charts, office_wish
from .office_make import CORE_TYPE, HEAD, INLINE, TOP_RELS, XML_TYPES, Picture, _no_file, bare, chart_words, core, esc, is_table, literal, rels_part, table_at, types_part, whose, width, with_books, zipped

NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
WIDE, HIGH, INCH, POINT = 12192000, 6858000, 914400, 12700
LEFT, TOP, ACROSS, DOWN = 0.7, 1.55, 11.93, 5.2  # where a slide's content goes, in inches
SAYS = 6  # paragraphs that fit under the title of a cover
HIGHER = 0.85  # so much further up on a slide without a title
SIZES = (28, 26, 24, 22, 20, 18, 16, 14)
# the name -> dark (covers, titles), main (points, table heads), the short bars, the light rows
THEMES = {"蓝": ("1E3A5F", "2F6DB5", "E07B39", "F3F6FA"), "红": ("8C1C13", "B3261E", "D9A441", "FBF4F1"), "绿": ("1F4D3A", "2E7D5B", "E0A030", "F1F7F3"),
          "紫": ("3C2A63", "6B4FA0", "E08A3C", "F6F3FB"), "橙": ("6B3410", "C8641B", "2F6DB5", "FCF6F0"), "灰": ("2B3036", "4A5560", "E07B39", "F4F5F6")}
# further colours of each, for the third to the sixth series of a chart: next to each other they stay apart for colour-blind eyes too
MORE = {"蓝": ("2C9FC9", "B0418B", "3F9C78", "B3261E"), "红": ("2C9FC9", "6B4FA0", "7A9A1F", "C2407A"), "绿": ("2C9FC9", "5B5FC7", "8A7A12", "A0529A"),
        "紫": ("2C9FC9", "B3261E", "4A7FC1", "5B8C2A"), "橙": ("D3A429", "3F9C78", "B3261E", "3A9BD1"), "灰": ("3A9BD1", "B3261E", "6B4FA0", "3F9C78")}


@dataclass
class _Slide:
    kind: str  # cover, part, page
    title: str
    blocks: list[tuple[str, Any]] = field(default_factory=list)  # ("text", [(how, level, words)]) with how = head, plain, quote, point or count3, ("table", (rows, aligned)), ("code", text), ("picture", (src, alt)), ("chart", (Chart, its workbook))
    notes: list[str] = field(default_factory=list)

    @property
    def room(self) -> tuple[float, float]:
        """Where its content begins, and how much fits under that."""
        return (TOP, DOWN) if self.title else (TOP - HIGHER, DOWN + HIGHER)

    def say(self, how: str, level: int, words: str) -> None:
        if not self.blocks or self.blocks[-1][0] != "text":
            self.blocks.append(("text", []))
        self.blocks[-1][1].append((how, level, words))


# ---------- reading the Markdown ----------

_NOTE = re.compile(r"(?:>\s*)?(?:\*\*)?(?:演讲者?)?(?:备注|讲稿|notes?|speaker notes?)(?:\*\*)?\s*[:：]\s*(?:\*\*)?\s*(.*)", re.I)


def _slides(text: str, copy: office_charts.Copy) -> list[_Slide]:
    lines = text.split("\n")
    levels = [len(m[1]) for m in (re.match(r"(#{1,6})\s+\S", x) for x in _outside_code(lines)) if m]
    page = 2 if 2 in levels else min(levels, default=1)
    out: list[_Slide] = []
    i, fresh, noting, first = 0, False, False, 0
    has: dict[int, bool] = {}  # is there a table on the slide that begins at this line?
    while i < len(lines):
        line, s = lines[i], lines[i].strip()
        i += 1
        head = re.match(r"(#{1,6})\s+(.+?)\s*#*$", s)
        fence = re.match(r"(`{3,}|~{3,})", s)
        if head and len(head[1]) <= page:
            s, after = office_wish.gathered(lines, i - 1) if chart_words(line) else (s, i)
            kind = "page" if len(head[1]) == page and (page == 2 or out) or office_wish.takes(s) and office_wish.asks(s) else "cover" if not out else "part"
            asked = _asks_itself(s, lines, after, page) if kind == "page" else None
            i = i if asked is None else after
            out.append(_Slide(kind, head[2] if asked is None else office_wish.heading(s), [("asked", s.strip())] if asked else []))
            fresh, noting, first = False, False, i
            continue
        if re.fullmatch(r"(-\s*){3,}|(\*\s*){3,}|(_\s*){3,}", s):
            fresh, noting, first = True, False, i  # a new slide, unless a heading begins it anyway
            continue
        if not s:
            noting = False
            continue
        if fresh or not out:
            out.append(_Slide("page", ""))
            fresh = False
        now = out[-1]
        chart, after = office_wish.gathered(lines, i - 1) if chart_words(line) else ("", i)
        if chart and first not in has:
            has[first] = _has_table(lines, first, page)
        if chart and not office_wish.asks(chart, alone=not has[first]):
            chart = ""
        if (said := _NOTE.fullmatch(s)) and "备注" in s[:12] or said and re.match(r"(?:>\s*)?(?:\*\*)?(?:speaker )?notes?\b", s, re.I):
            now.notes += [said[1]] if said[1] else []
            noting = True
        elif s.startswith("<!--"):
            while "-->" not in s and i < len(lines):
                s += "\n" + lines[i].strip()
                i += 1
            now.notes.append(s.removeprefix("<!--").split("-->")[0].strip())
        elif noting and not chart:
            now.notes.append(s.lstrip("> "))
        elif fence:
            code = []
            while i < len(lines) and not lines[i].strip().startswith(fence[1]):
                code.append(lines[i])
                i += 1
            i += 1
            now.blocks.append(("code", "\n".join(code)))
        elif is_table(lines, i - 1):
            rows, aligned, i = table_at(lines, i - 1)
            now.blocks.append(("table", (rows, aligned)))
        elif (pic := re.fullmatch(r"!\[([^\]]*)\]\(\s*<?([^)>]+?)>?\s*\)", s)):
            now.blocks.append(("picture", (pic[2], pic[1])))
        elif chart:
            now.blocks.append(("asked", chart.strip()))
            i = after
        elif head:
            now.say("head", 0, head[2])
        elif (item := re.match(r"(\s*)([-*+•]|\d{1,3}[.)、])\s+(.*)", line)):
            level = min(3, len(item[1].expandtabs(4)) // 2)
            now.say("point" if item[2] in "-*+•" else "count" + item[2][:-1], 1 if len(item[1].expandtabs(4)) == 3 else level, re.sub(r"^\[[ xX]\]\s+", "", item[3]))
        else:
            now.say("quote" if s.startswith(">") else "plain", 0, s.lstrip("> ") if s.startswith(">") else s)
    if page == 1 and out and any(k != "text" or any(_listed(how) for how, _, _ in b) or len(b) > 3 for k, b in out[0].blocks):
        out[0].kind = "page"  # every slide has a "# ", the first one too: no cover
    return [x for s in out for x in _drawn(s, copy)] or [_Slide("page", "")]


def _has_table(lines: list[str], i: int, page: int) -> bool:
    """Is there a table on the slide that begins at line i?"""
    while i < len(lines) and not re.match(rf"\s*#{{1,{page}}}\s+\S|\s*(-\s*){{3,}}$", lines[i]):
        if is_table(lines, i):
            return True
        i += 1
    return False


def _asks_itself(line: str, lines: list[str], i: int, page: int) -> bool | None:
    """Is the heading of a slide, just before line i, the line for the chart of its table, or of an Excel file? "## 图表：柱形图，标题：各店销售额"; False when a line under it asks for the same chart,
    None for any other heading."""
    has = _has_table(lines, i, page)
    if not office_wish.asks(line) or not has and not office_wish.takes(line):
        return None
    end = next((k for k in range(i, len(lines)) if re.match(rf"\s*#{{1,{page}}}\s+\S|\s*(-\s*){{3,}}$", lines[k])), len(lines))
    return not any(office_wish.twice(line, x) for x in lines[i:end])


@contextlib.contextmanager
def _of(slide: _Slide, line: str) -> Iterator[None]:
    """When a chart cannot be drawn: which line on which slide it was."""
    try:
        yield
    except office_wish.Cannot as e:
        raise office_wish.Cannot(f"{f'「{slide.title}」这一页的' if slide.title else ''}「{line}」：{e}") from None


def _drawn(slide: _Slide, copy: office_charts.Copy) -> list[_Slide]:
    """The slide with its charts in the place of their tables. A cover holds nothing but words: what else stands there gets a slide of its own."""
    asked = {i: b for i, (k, b) in enumerate(slide.blocks) if k == "asked"}
    if not slide.blocks and slide.kind == "page" and office_wish.asks("# " + slide.title, alone=True):  # "## 图表：柱形图", and the table on the slide before
        raise office_wish.Cannot(f"「{slide.title}」是一页的标题，这一页没有表格，没有数可以画。把数写成表格，这一行去掉前面的 #，放在表格下面。")
    tables = sum(k == "table" for k, _ in slide.blocks)
    for i, line in asked.items():
        if office_wish.takes(line, bool(tables)):  # its numbers are in an Excel file: it has nothing to do with the tables here
            with _of(slide, line):
                w = office_wish.wish(line)
                if not w.table and i and slide.blocks[i - 1][0] == "text" and slide.blocks[i - 1][1][-1:] and slide.blocks[i - 1][1][-1][0] == "head":  # a heading right over it is its title
                    w.title = _titled(bare(slide.blocks[i - 1][1].pop()[2]), w.title)
                w.under = " ".join([slide.title, *(bare(x) for k, b in slide.blocks[:i] if k == "text" for how, _, x in b if how == "head")])
                chart, book = copy(w)
                its_own = literal(chart.own), ["left", *["right"] * len(chart.series)]
                slide.blocks[i] = "copied", [("chart", (chart, book)), *([("table", its_own)] if w.table else [])]
    asked = {i: b for i, b in asked.items() if slide.blocks[i][0] == "asked"}
    if asked:
        under, over, head = [], [], ""  # the "### " that each table stands under, and each line
        for k, b in slide.blocks:
            head = next((bare(x) for how, _, x in reversed(b) if how == "head"), head) if k == "text" else head
            under += [head] if k == "table" else []
            over += [head] if k == "asked" else []
        its: dict[int, list[tuple[str, office_wish.Wish]]] = {}
        apart = set()
        for i, line, own, t in zip(asked, asked.values(), over, whose([None if k == "table" else b if k == "asked" else "" for k, b in slide.blocks if k != "copied"],
                                                                      [b[0] for k, b in slide.blocks if k == "table"])):
            with _of(slide, line):
                w = office_wish.wish(line)
                if t < 0:
                    raise office_wish.Cannot("这一页没有表格，没有数可以画。把数写成表格，这一行放在表格下面；数在 Excel 里的，写「文件：费用.xlsx，表：六月」。")
                w.by_its_table()
                its.setdefault(t, []).append((line, w))
                if own != under[t] and own:  # "### 数据" with the table, "### 图表" with the chart: both are to be seen
                    w.table, w.title = True, _titled(own, w.title)
                    apart.add(i)
        parted = len({under[t] for t in its}) > 1  # each of them under its own
        crowd = office_charts.crowd([*range(len(under))], [t for t, some in its.items() for _ in some])
        blocks: list[tuple[str, Any]] = []
        n = -1
        for i, (k, b) in enumerate(slide.blocks):
            n += k == "table"
            if k == "text" and b and b[-1][0] == "head" and i + 1 in apart:  # it has become the title of the chart
                blocks += [(k, b[:-1])] if len(b) > 1 else []
                continue
            if k != "table" or n not in its:
                blocks += [(k, b)] if k != "asked" else []
                continue
            kept = any(w.table for _, w in its[n])
            unit = office_wish.unit_line(bare(blocks[-1][1][-1][2])) if blocks and blocks[-1][0] == "text" and blocks[-1][1] else ""
            if unit and not kept:  # 单位：万元 over the table: it goes with the numbers
                blocks[-1:] = [("text", blocks[-1][1][:-1])] if len(blocks[-1][1]) > 1 else []
            if right := not kept and bool(blocks) and blocks[-1][0] == "text" and bool(blocks[-1][1]) and blocks[-1][1][-1][0] == "head":  # a heading over the chart and nothing else is its title
                blocks[-1:] = [("text", blocks[-1][1][:-1])] if len(blocks[-1][1]) > 1 else []
            for line, w in its[n]:
                w.near = unit
                if right:
                    w.title = _titled(under[n], w.title)
                elif parted and not kept:
                    w.title = w.title if w.title and not office_wish.alike(w.title, under[n]) else under[n]
                with _of(slide, line):
                    blocks.append(("chart", office_charts.alone(b[0], w)))
                blocks[-1][1][0].notes += [crowd] if crowd else []
                crowd = ""
            blocks += [(k, b)] if kept else []
        slide.blocks = blocks
    slide.blocks = [x for k, b in slide.blocks for x in (b if k == "copied" else [(k, b)] if b or k != "text" else [])]
    more = [b for b in slide.blocks if b[0] != "text"]
    says = [x for k, b in slide.blocks if k == "text" for x in b]
    if slide.kind == "page" or not more and len(says) <= SAYS:
        return [slide]
    if len(says) > SAYS:  # so much does not fit there: only what it begins with
        n = next((i for i, (how, _, _) in enumerate(says[:3]) if how != "plain"), 3)
        more, skip = [], n
        for k, b in slide.blocks:
            b, skip = (b[skip:], max(0, skip - len(b))) if k == "text" else (b, skip)
            more += [(k, b)] if b else []
        says = says[:n]
    slide.blocks = [("text", says)] if says else []
    return [slide, _Slide("page", slide.title, more)]


def _titled(head: str, title: str) -> str:
    """The title of a chart that stands under this heading: both, when each says something."""
    if re.fullmatch(r"(?:.{0,2}图表?(?:分析|展示|对比)?|.{1,3}形图|折线图|可视化|chart)", head, re.I) and title:
        return title
    return head if not title or office_wish.alike(title, head) else title if office_wish.alike(head, title) else f"{head}：{title}"


def _listed(how: str) -> bool:
    return how == "point" or how.startswith("count")


def _outside_code(lines: list[str]) -> list[str]:
    out, inside = [], False
    for x in lines:
        if re.match(r"\s*(`{3}|~{3})", x):
            inside = not inside
        elif not inside:
            out.append(x)
    return out


# ---------- how large ----------

def _em(text: str) -> float:
    """How wide it is, in the size of its letters."""
    return sum(1.0 if ord(c) > 0x2E7F else 0.3 if c in "ijl.,:;|'!() " else 0.88 if c in "%@WMmw" else 0.7 if c.isupper() else 0.57 for c in text)


def _height(texts: list[tuple[str, int, str]], size: float, across: float) -> float:
    """How tall these paragraphs are at that size, in inches; `across` is the width of their box."""
    total = 0.0
    for how, level, words in texts:
        own = size - 2 * min(level, 2)
        room = (across - 0.1 - (0.36 * (level + 1) if _listed(how) else 0)) * 72
        rows = sum(max(1, math.ceil(_em(x) * own / room)) for x in bare(words).split("\n"))
        total += (rows * own * 1.22 + size * 0.4) / 72
    return total + 0.1


def _fit(texts: list[list[tuple[str, int, str]]], across: float, down: float) -> int:
    """The largest size at which these texts fit under each other; the two largest are for a few words only."""
    return next((s for s in SIZES if sum(_height(t, s, across) for t in texts) <= (down * 0.62 if s > 24 else down)), SIZES[-1])


def _shares(blocks: list[tuple[str, Any]]) -> tuple[float, float]:
    """How much of the width the words and tables have, and how much the pictures or charts beside them."""
    kinds = {k for k, _ in blocks}
    if "chart" in kinds:
        return (0.47, 0.51) if "table" in kinds else (0.4, 0.57)
    return (0.56, 0.41) if "picture" in kinds else (1, 0)


def _split(slide: _Slide) -> list[_Slide]:
    """The slide, or several when it holds more than fits: a long list goes on, a long table with its header again."""
    out, now = [], _Slide(slide.kind, slide.title, notes=slide.notes)
    across = ACROSS * _shares(slide.blocks)[0]
    room = slide.room[1]

    def turn() -> None:
        nonlocal now, room
        if now.blocks:
            out.append(now)
            now, room = _Slide("page", slide.title), slide.room[1]
    for kind, block in slide.blocks:
        if kind == "text":
            some: list = []
            for t in block:
                if some and _height(some + [t], SIZES[-1], across) > room:
                    now.blocks.append(("text", some))
                    turn()
                    some = []
                some.append(t)
            now.blocks.append(("text", some))
            room -= min(room, _height(some, SIZES[-1], across))
        elif kind == "table":
            rows, aligned = block
            head, body = rows[0], rows[1:]
            while True:
                n = len(body)
                while n > 1 and _table_height([head] + body[:n], 11, across) > room:
                    n -= 1
                if n < len(body) and now.blocks and n < 4:
                    turn()
                    continue
                now.blocks.append(("table", ([head] + body[:n], aligned)))
                room -= min(room, _table_height([head] + body[:n], 11, across) + 0.2)
                body = body[n:]
                if not body:
                    break
                turn()
        elif kind == "code":
            lines = block.split("\n")
            while lines:
                n = max(4, int((room - 0.25) * 72 / 14.5))
                if now.blocks and len(lines) > n:
                    turn()
                    continue
                now.blocks.append(("code", "\n".join(lines[:n])))
                room -= min(room, 0.25 + len(lines[:n]) * 14.5 / 72)
                lines = lines[n:]
                if lines:
                    turn()
        else:
            now.blocks.append((kind, block))
    out.append(now)
    for i, s in enumerate(out[1:], 2):
        s.title = f"{slide.title}（{i}）" if slide.title else ""
    return out


def _columns(rows: list[list[str]], across: float) -> list[float]:
    """The widest words of a column decide; what is far longer than the rest is broken into lines."""
    weight = [min(22, max(2, *(max(_em(bare(x)) for x in r[i].split("<br>")) for r in rows))) + 1.6 for i in range(len(rows[0]))]
    return [across * w / sum(weight) for w in weight]


def _table_height(rows: list[list[str]], size: float, across: float) -> float:
    cols = _columns(rows, across)
    return sum(max(sum(max(1, math.ceil(_em(bare(x)) * size * 1.03 / (72 * (cols[i] - 0.2)))) for x in c.split("<br>")) for i, c in enumerate(r)) * size * 1.2 / 72 + 0.14 for r in rows)


# ---------- the shapes ----------

def _emu(inches: float) -> int:
    return round(inches * INCH)


class _Page:
    def __init__(self, slide: _Slide, number: int, picture: Picture | None, media: dict[str, bytes], charts: list[tuple[str, bytes]]):
        self.slide, self.number, self.picture, self.media, self.charts = slide, number, picture, media, charts
        self.shapes: list[str] = []
        self.rels: list[tuple[str, str, str]] = []

    def rel(self, what: str, target: str) -> str:
        self.rels.append((f"rId{len(self.rels) + 2}", what, target))
        return self.rels[-1][0]

    def runs(self, text: str, size: float, props: str = "", inner: str = "") -> str:
        """props: attributes of the run (b="1"); inner: what stands inside its properties (a colour, a font)."""
        sz = f' sz="{round(size * 100)}"' if size else ""

        def run(words: str, props_: str = props, inner_: str = inner) -> str:
            return "<a:br/>".join(f'<a:r><a:rPr lang="zh-CN" altLang="en-US"{sz}{props_}>{inner_}</a:rPr><a:t>{esc(w)}</a:t></a:r>' if w else ""
                                  for w in words.split("\n")) if words else ""
        out, at = [], 0
        for m in INLINE.finditer(text):
            out.append(run(text[at:m.start()]))
            at = m.end()
            plain, _, code, alt, src, words, url, bold, bold2, strike, italic, italic2 = m.groups()
            if plain is not None:
                out.append(run(plain))
            elif code is not None:
                out.append(run(code, props, inner + MONO))
            elif src is not None:
                out.append(run(f"[{alt or src}]"))
            elif url is not None:
                link = self.rel("hyperlink", url)
                out.append(self.runs(words, size, props, inner + f'<a:hlinkClick r:id="{link}"/>'))
            elif bold or bold2:
                out.append(self.runs(bold or bold2, size, props if 'b="1"' in props else props + ' b="1"', inner))
            elif strike:
                out.append(self.runs(strike, size, props + ' strike="sngStrike"', inner))
            elif italic or italic2:
                out.append(self.runs(italic or italic2, size, props + ' i="1"', inner))
            else:
                out.append("<a:br/>")
        out.append(run(text[at:]))
        return "".join(out)

    def box(self, body: str, at: tuple[float, float, float, float] | None = None, holder: str = "", name: str = "", look: str = "") -> None:
        n = len(self.shapes) + 2
        place = "" if at is None else (f'<a:xfrm><a:off x="{_emu(at[0])}" y="{_emu(at[1])}"/><a:ext cx="{_emu(at[2])}" cy="{_emu(at[3])}"/></a:xfrm>')
        what = f"<p:cNvSpPr><a:spLocks noGrp=\"1\"/></p:cNvSpPr><p:nvPr><p:ph {holder}/></p:nvPr>" if holder else '<p:cNvSpPr txBox="1"/><p:nvPr/>'
        shape = "" if holder else '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>' + (look or "<a:noFill/>")
        inside = ' lIns="144000" tIns="108000" rIns="144000" bIns="108000"' if look else ' lIns="0"'
        frame = "<a:bodyPr><a:normAutofit/></a:bodyPr>" if holder else f'<a:bodyPr wrap="square"{inside}><a:noAutofit/></a:bodyPr>'
        self.shapes.append(f'<p:sp><p:nvSpPr><p:cNvPr id="{n}" name="{esc(name)} {n}"/>{what}</p:nvSpPr><p:spPr>{place}{shape}</p:spPr>'
                           f'<p:txBody>{frame}<a:lstStyle/>{body or "<a:p><a:endParaRPr lang=" + chr(34) + "zh-CN" + chr(34) + "/></a:p>"}</p:txBody></p:sp>')

    def title(self, holder: str = 'type="title"', size: float = 0) -> None:
        self.box(f"<a:p>{self.runs(self.slide.title, size)}</a:p>" if self.slide.title else "", holder=holder, name="标题")

    def paragraphs(self, texts: list[tuple[str, int, str]], size: int, own_marks: bool) -> str:
        """own_marks: the points bring their dots along (a box of its own has none from the layout)."""
        out, counted, wide = [], {}, 1.75 if any(h[5:] and int(h[5:]) > 9 for h, _, _ in texts if h.startswith("count")) else 1.3
        for how, level, words in texts:
            own = size - 2 * min(level, 2)
            space = '<a:lnSpc><a:spcPct val="110000"/></a:lnSpc>' * own_marks + f'<a:spcAft><a:spcPts val="{round(size * 40)}"/></a:spcAft>'
            if not how.startswith("count"):
                counted = {k: v for k, v in counted.items() if how == "point" and k < level}
            if how == "point" and own_marks:
                ppr = f'<a:pPr marL="{_emu(0.32 * (level + 1))}" lvl="{level}" indent="-{_emu(0.27)}">{space}<a:buClr><a:schemeClr val="accent1"/></a:buClr><a:buFont typeface="Arial"/><a:buChar char="{"–" if level % 2 else "•"}"/></a:pPr>'
            elif how == "point":
                ppr = f'<a:pPr lvl="{level}">{space}</a:pPr>'
            elif how.startswith("count"):
                n = int(how[5:] or 1)
                last, first = counted.get(level, (0, 1))
                first = first if n == last + 1 else n  # words stood between: it would begin again at 1 (one list = one startAt)
                start = f' startAt="{first}"' if first > 1 else ""
                counted = {k: v for k, v in counted.items() if k < level} | {level: (n, first)}
                own_indent = wide * own / 72
                ppr = (f'<a:pPr marL="{_emu(0.36 * level + own_indent)}" lvl="{level}" indent="-{_emu(own_indent)}">{space}<a:buClr><a:schemeClr val="accent1"/></a:buClr>'
                       f'<a:buFont typeface="+mj-lt"/><a:buAutoNum type="arabicPeriod"{start}/></a:pPr>')
            else:
                ppr = f'<a:pPr marL="0" indent="0">{space}<a:buNone/></a:pPr>'
            look = {"head": (' b="1"', ACCENT), "quote": (' i="1"', GREY)}.get(how, ("", ""))
            out.append(f"<a:p>{ppr}{self.runs(words, own, *look)}</a:p>")
        return "".join(out)

    def image(self, picture: tuple[bytes, str, int, int], alt: str, at: tuple[float, float, float, float], top: bool) -> None:
        data, ext, w, h = picture
        name = next((n for n, d in self.media.items() if d == data), "") or f"ppt/media/image{len(self.media) + 1}.{ext}"
        self.media[name] = data
        x, y, cx, cy = at
        scale = min(cx / w, cy / h)
        cw, ch = w * scale, h * scale
        y -= (cy - ch) / 2 - 0.05 if top else 0
        n, rid = len(self.shapes) + 2, self.rel("image", "../media/" + name.rsplit("/", 1)[1])
        self.shapes.append(f'<p:pic><p:nvPicPr><p:cNvPr id="{n}" name="图片 {n}" descr="{esc(alt)}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
                           f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="{_emu(x + (cx - cw) / 2)}" y="{_emu(y + (cy - ch) / 2)}"/>'
                           f'<a:ext cx="{_emu(cw)}" cy="{_emu(ch)}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')

    def chart(self, chart: office_charts.Chart, book: bytes, at: tuple[float, float, float, float], alone: bool) -> None:
        """alone: the title of the slide is that of the chart too."""
        look = office_charts.slide_look(at[2], at[3])
        chart.notes.extend(office_charts.crowded(chart, look))
        if alone and office_wish.alike(chart.title, self.slide.title):
            chart = dataclasses.replace(chart, title="")
        self.charts.append((office_charts.xml(chart, look, book="rId1"), book))
        n, rid = len(self.shapes) + 2, self.rel("chart", f"../charts/chart{len(self.charts)}.xml")
        self.shapes.append(f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{n}" name="图表 {n}" descr="{esc(office_charts.said(chart))}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/>'
                           f'</p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr><p:xfrm><a:off x="{_emu(at[0])}" y="{_emu(at[1])}"/><a:ext cx="{_emu(at[2])}" cy="{_emu(at[3])}"/></p:xfrm>'
                           f"{office_charts.frame(rid)}</p:graphicFrame>")

    def table(self, rows: list[list[str]], aligned: list[str], x: float, y: float, across: float, size: float) -> float:
        cols, n = _columns(rows, across), len(self.shapes) + 2
        line = lambda side, colour: f'<a:{side} w="9525"><a:solidFill><a:srgbClr val="{colour}"/></a:solidFill></a:{side}>'
        body, tall = "", 0.0
        for i, r in enumerate(rows):
            high = _table_height([rows[0], r], size, across) - _table_height([rows[0]], size, across) if i else _table_height([r], size, across)
            tall += high
            look = 'anchor="ctr" marL="91440" marR="91440" marT="50800" marB="50800"'
            fill = f'<a:solidFill><a:schemeClr val="{"accent1" if not i else "bg2" if i % 2 == 0 else "bg1"}"/></a:solidFill>'
            edge = "<a:lnL w=\"0\"><a:noFill/></a:lnL><a:lnR w=\"0\"><a:noFill/></a:lnR>" + line("lnT", "D5DCE6") + line("lnB", "D5DCE6")
            body += f'<a:tr h="{_emu(high)}">' + "".join(
                f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr algn="{ {"center": "ctr", "right": "r"}.get(aligned[j], "l") if i else "ctr"}"/>'
                + (self.runs(c, size, "" if i else ' b="1"', "" if i else WHITE) or f'<a:endParaRPr lang="zh-CN" sz="{round(size * 100)}"/>')
                + f"</a:p></a:txBody><a:tcPr {look}>{edge}{fill}</a:tcPr></a:tc>" for j, c in enumerate(r)) + "</a:tr>"
        self.shapes.append(f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{n}" name="表格 {n}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
                           f'<p:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{sum(_emu(c) for c in cols)}" cy="{_emu(tall)}"/></p:xfrm><a:graphic>'
                           '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>'
                           + "".join(f'<a:gridCol w="{_emu(c)}"/>' for c in cols) + f"</a:tblGrid>{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>")
        return tall

    # ---------- where everything goes ----------

    def build(self) -> str:
        s = self.slide
        if s.kind in ("cover", "part"):
            words = [w for k, b in s.blocks if k == "text" for _, _, w in b]
            self.title('type="ctrTitle"' if s.kind == "cover" else 'type="title"', 32 if width(s.title) > 60 else 0)
            self.box("".join(f"<a:p>{self.runs(w, 0)}</a:p>" for w in words), holder='type="subTitle" idx="1"' if s.kind == "cover" else 'type="body" idx="1"', name="副标题")
            return self.done()
        if s.title:
            self.title(size=22 if width(s.title) > 72 else 0)
        found = {b[0]: self.picture(b[0]) if self.picture else None for k, b in s.blocks if k == "picture"}
        blocks = [(k, b) for k, b in s.blocks if k != "picture" or found[b[0]]]
        aside, others = ([(k, b) for k, b in blocks if (k in ("picture", "chart")) == x] for x in (True, False))
        if len(blocks) < len(s.blocks):  # pictures that are not there: what they would have shown stands there in words
            others.append(("text", [("plain", 0, f"[{b[1] or b[0]}]") for k, b in s.blocks if k == "picture" and not found[b[0]]]))
        (y, deep), across = s.room, ACROSS
        if aside:
            words, share = _shares(blocks)
            x, w = (LEFT + ACROSS * (1 - share), ACROSS * share) if others else (LEFT, ACROSS)
            side = 1 if others or len(aside) < 2 else 2 if len(aside) < 5 else 3
            down = math.ceil(len(aside) / side)
            cw, ch = (w - 0.2 * (side - 1)) / side, (deep - 0.2 * (down - 1)) / down
            for i, (k, b) in enumerate(aside):
                at = (x + (i % side) * (cw + 0.2), y + (i // side) * (ch + 0.2), cw, ch)
                if k == "chart":
                    self.chart(*b, at, alone=sum(k == "chart" for k, _ in aside) == 1)
                else:
                    self.image(found[b[0]], b[1], at, top=bool(others) and len(aside) == 1)
            across = ACROSS * words
        parts = _beside(others)
        if parts:
            each = (across - 0.4 * (len(parts) - 1)) / len(parts)
            size = min(24, *(_fit([p], each, deep) for p in parts))
            for i, p in enumerate(parts):
                self.text(p, size, (LEFT + i * (each + 0.4), y, each, deep), first=not i)
            return self.done()
        heights = {id(b): _table_height(b[0], 11, across) + 0.2 if k == "table" else 0.4 + (b.count("\n") + 1) * 14.5 / 72 if k == "code" else 0 for k, b in others}
        left = deep - sum(heights.values())  # for the words
        texts = [b for k, b in others if k == "text"]
        size = min(_fit(texts, across, left), 20 if len(others) > 1 else SIZES[0])
        spare = max(0.0, left - sum(_height(t, size, across) for t in texts))
        for i, (k, b) in enumerate(others):
            if k == "text":
                tall = _height(b, size, across)
                self.text(b, size, (LEFT, y, across, tall if len(others) > 1 else deep), first=not any(x == "text" for x, _ in others[:i]))
                y += tall
            elif k == "table":
                fits = next((z for z in (18, 16, 14, 13, 12, 11) if _table_height(b[0], z, across) <= _table_height(b[0], 11, across) + spare), 11)
                tall = self.table(*b, LEFT, y + 0.05, across, fits)
                spare -= tall - _table_height(b[0], 11, across)
                y += tall + 0.2
            else:
                n, longest = b.count("\n") + 1, max(1, *(width(x) for x in b.split("\n")))
                size_ = max(8.0, min(16.0, (across - 0.35) * 72 / longest / 0.56, (heights[id(b)] + spare - 0.4) * 72 / n / 1.21))
                tall = n * size_ * 1.21 / 72 + 0.25
                spare = max(0.0, spare - (tall + 0.15 - heights[id(b)]))
                self.box("".join(f"<a:p>{self.runs_plain(x, size_)}</a:p>" for x in b.split("\n")), (LEFT, y + 0.05, across, tall), name="代码",
                         look='<a:solidFill><a:schemeClr val="bg2"/></a:solidFill>')
                y += tall + 0.15
        return self.done()

    def runs_plain(self, text: str, size: float) -> str:
        return (f'<a:r><a:rPr lang="en-US" altLang="zh-CN" sz="{round(size * 100)}">{MONO}</a:rPr><a:t>{esc(text)}</a:t></a:r>' if text else
                f'<a:endParaRPr lang="en-US" sz="{round(size * 100)}"/>')

    def text(self, texts: list[tuple[str, int, str]], size: int, at: tuple[float, float, float, float], first: bool) -> None:
        self.box(self.paragraphs(texts, size, not first), at, holder='idx="1"' if first else "", name="内容" if first else "文字")

    def done(self) -> str:
        n = len(self.shapes) + 2
        if self.slide.kind == "page":
            self.shapes.append(f'<p:sp><p:nvSpPr><p:cNvPr id="{n}" name="页码 {n}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="12"/></p:nvPr></p:nvSpPr>'
                               f'<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}}" type="slidenum"><a:rPr lang="zh-CN"/><a:t>{self.number}</a:t></a:fld></a:p></p:txBody></p:sp>')
        return HEAD + f"<p:sld {NS}><p:cSld>{_tree(''.join(self.shapes))}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"


def _beside(blocks: list[tuple[str, Any]]) -> list[list[tuple[str, int, str]]]:
    """Two or three "### " groups with nothing else on the slide stand beside each other."""
    if len(blocks) != 1 or blocks[0][0] != "text" or blocks[0][1][0][0] != "head":
        return []
    out: list[list] = []
    for t in blocks[0][1]:
        out.append([t]) if t[0] == "head" else out[-1].append(t)
    return out if 2 <= len(out) <= 3 and all(len(g) > 1 for g in out) else []


MONO = '<a:latin typeface="Consolas"/><a:ea typeface="微软雅黑"/>'
WHITE = '<a:solidFill><a:schemeClr val="bg1"/></a:solidFill>'
ACCENT = '<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>'
GREY = '<a:solidFill><a:srgbClr val="5B6675"/></a:solidFill>'


def _tree(shapes: str) -> str:
    return ('<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
            f'<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>{shapes}</p:spTree>')


# ---------- the design: one master, five layouts ----------

def _theme(name: str, colour: str = "蓝") -> str:
    dark, main, bar, pale = THEMES[colour]
    colours = (("dk1", "1F2933"), ("lt1", "FFFFFF"), ("dk2", dark), ("lt2", pale), ("accent1", main), ("accent2", bar), *((f"accent{i}", c) for i, c in enumerate(MORE[colour], 3)),
               ("hlink", main), ("folHlink", "8064A8"))
    fonts = '<a:latin typeface="Arial"/><a:ea typeface="微软雅黑"/><a:cs typeface="Arial"/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    return (HEAD + f'<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="{name}"><a:themeElements><a:clrScheme name="{name}">'
            + "".join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k, v in colours) + f'</a:clrScheme><a:fontScheme name="{name}"><a:majorFont>{fonts}</a:majorFont>'
            f'<a:minorFont>{fonts}</a:minorFont></a:fontScheme><a:fmtScheme name="{name}"><a:fillStyleLst>{fill * 3}</a:fillStyleLst><a:lnStyleLst>'
            + "".join(f'<a:ln w="{w}">{fill}<a:prstDash val="solid"/></a:ln>' for w in (6350, 12700, 19050)) + "</a:lnStyleLst><a:effectStyleLst>"
            + "<a:effectStyle><a:effectLst/></a:effectStyle>" * 3 + f"</a:effectStyleLst><a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>")


def _holder(n: int, name: str, what: str, at: tuple[float, float, float, float], words: str, style: str = "", anchor: str = "") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{n}" name="{name}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph {what}/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm>'
            f'<a:off x="{_emu(at[0])}" y="{_emu(at[1])}"/><a:ext cx="{_emu(at[2])}" cy="{_emu(at[3])}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
            f'<p:txBody><a:bodyPr{anchor}><a:normAutofit/></a:bodyPr><a:lstStyle>{style}</a:lstStyle>{words}</p:txBody></p:sp>')


def _bar(n: int, x: float, y: float, w: float, h: float, colour: str = "accent2") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{n}" name="色条 {n}"/><p:cNvSpPr/><p:nvPr userDrawn="1"/></p:nvSpPr><p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="{colour}"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="zh-CN"/></a:p></p:txBody></p:sp>')


_TITLE_WORDS = '<a:p><a:r><a:rPr lang="zh-CN"/><a:t>单击此处编辑标题</a:t></a:r></a:p>'
_BODY_WORDS = "".join(f'<a:p><a:pPr lvl="{i}"/><a:r><a:rPr lang="zh-CN"/><a:t>{w}</a:t></a:r></a:p>' for i, w in enumerate(("单击此处编辑文本", "第二级", "第三级", "第四级")))
_NUMBER = _holder(9, "页码", 'type="sldNum" sz="quarter" idx="12"', (11.4, 6.95, 1.23, 0.35), '<a:p><a:fld id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}" type="slidenum"><a:rPr lang="zh-CN"/><a:t>‹#›</a:t></a:fld></a:p>',
                  '<a:lvl1pPr algn="r"><a:defRPr sz="1100"><a:solidFill><a:srgbClr val="8A94A3"/></a:solidFill></a:defRPr></a:lvl1pPr>', ' anchor="ctr"')


def _layout(name: str, what: str, shapes: str, dark: bool = False) -> str:
    back = '<p:bg><p:bgPr><a:solidFill><a:schemeClr val="tx2"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>' if dark else ""
    return (HEAD + f'<p:sldLayout {NS} type="{what}" preserve="1"><p:cSld name="{name}">{back}{_tree(shapes)}</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')


def _big(size: int, colour: str, bold: bool = True) -> str:
    return f'<a:lvl1pPr marL="0" indent="0" algn="l"><a:buNone/><a:defRPr sz="{size * 100}" b="{int(bold)}"><a:solidFill>{colour}</a:solidFill></a:defRPr></a:lvl1pPr>'


_ON_DARK, _PALE = '<a:schemeClr val="bg1"/>', '<a:schemeClr val="bg1"><a:lumMod val="85000"/></a:schemeClr>'
LAYOUTS = (
    ("cover", _layout("封面", "title", _bar(4, 0, 0, 0.3, 7.5) + _bar(5, 1.0, 3.95, 1.4, 0.07) + _holder(2, "标题", 'type="ctrTitle"', (0.9, 1.7, 11.4, 2.05), _TITLE_WORDS, _big(40, _ON_DARK), ' anchor="b"')
                      + _holder(3, "副标题", 'type="subTitle" idx="1"', (1.0, 4.25, 11.3, 1.6), _BODY_WORDS[:_BODY_WORDS.index("</a:p>") + 6], _big(20, _PALE, False), ' anchor="t"'), dark=True)),
    ("part", _layout("章节", "secHead", _bar(4, 1.0, 3.95, 1.1, 0.07) + _holder(2, "标题", 'type="title"', (0.9, 2.3, 11.4, 1.5), _TITLE_WORDS, _big(36, _ON_DARK), ' anchor="b"')
                     + _holder(3, "说明", 'type="body" idx="1"', (1.0, 4.2, 11.3, 1.3), _BODY_WORDS[:_BODY_WORDS.index("</a:p>") + 6], _big(18, _PALE, False), ' anchor="t"'), dark=True)),
    ("page", _layout("标题和内容", "obj", _holder(2, "标题", 'type="title"', (LEFT - 0.1, 0.42, ACROSS + 0.2, 0.85), _TITLE_WORDS) + _bar(4, LEFT, 1.3, 0.75, 0.05)
                     + _holder(3, "内容", 'idx="1"', (LEFT, TOP, ACROSS, DOWN), _BODY_WORDS) + _NUMBER)),
    ("bare", _layout("仅标题", "titleOnly", _holder(2, "标题", 'type="title"', (LEFT - 0.1, 0.42, ACROSS + 0.2, 0.85), _TITLE_WORDS) + _bar(4, LEFT, 1.3, 0.75, 0.05) + _NUMBER)),
    ("untitled", _layout("仅内容", "obj", _holder(3, "内容", 'idx="1"', (LEFT, TOP - HIGHER, ACROSS, DOWN + HIGHER), _BODY_WORDS) + _NUMBER)),
)


def _master() -> str:
    dark, black = '<a:schemeClr val="tx2"/>', '<a:schemeClr val="tx1"/>'
    font = '<a:latin typeface="+mn-lt"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-cs"/>'
    levels = "".join(f'<a:lvl{i}pPr marL="{_emu(0.32 * i)}" indent="-{_emu(0.27)}" algn="l" defTabSz="914400"><a:lnSpc><a:spcPct val="110000"/></a:lnSpc><a:buClr><a:schemeClr val="accent1"/></a:buClr>'
                     f'<a:buFont typeface="Arial"/><a:buChar char="{"•" if i % 2 else "–"}"/><a:defRPr sz="{size}"><a:solidFill>{black}</a:solidFill>{font}</a:defRPr></a:lvl{i}pPr>'
                     for i, size in enumerate((2000, 1800, 1600, 1600, 1600, 1600, 1600, 1600, 1600), 1))
    others = "".join(f'<a:lvl{i}pPr marL="{457200 * (i - 1)}" algn="l" defTabSz="914400"><a:defRPr sz="1800"><a:solidFill>{black}</a:solidFill>{font}</a:defRPr></a:lvl{i}pPr>' for i in range(1, 10))
    return (HEAD + f'<p:sldMaster {NS}><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            + _tree(_holder(2, "标题", 'type="title"', (LEFT - 0.1, 0.42, ACROSS + 0.2, 0.85), _TITLE_WORDS, "", ' anchor="ctr"') + _holder(3, "内容", 'type="body" idx="1"', (LEFT, TOP, ACROSS, DOWN), _BODY_WORDS, "", ' lIns="0"')
                    + _NUMBER.replace('sz="quarter" idx="12"', 'sz="quarter" idx="4"')) + '</p:cSld>'
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
            '<p:sldLayoutIdLst>' + "".join(f'<p:sldLayoutId id="{2147483649 + i}" r:id="rId{i + 1}"/>' for i in range(len(LAYOUTS))) + "</p:sldLayoutIdLst>"
            f'<p:txStyles><p:titleStyle><a:lvl1pPr algn="l" defTabSz="914400"><a:lnSpc><a:spcPct val="100000"/></a:lnSpc><a:buNone/><a:defRPr sz="2800" b="1"><a:solidFill>{dark}</a:solidFill>'
            '<a:latin typeface="+mj-lt"/><a:ea typeface="+mj-ea"/><a:cs typeface="+mj-cs"/></a:defRPr></a:lvl1pPr></p:titleStyle>'
            f"<p:bodyStyle>{levels}</p:bodyStyle><p:otherStyle>{others}</p:otherStyle></p:txStyles></p:sldMaster>")


def _notes_master() -> str:
    return (HEAD + f'<p:notesMaster {NS}><p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            + _tree('<p:sp><p:nvSpPr><p:cNvPr id="2" name="幻灯片"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg" idx="2"/></p:nvPr></p:nvSpPr>'
                    '<p:spPr><a:xfrm><a:off x="685800" y="1143000"/><a:ext cx="5486400" cy="3086100"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr></p:sp>'
                    + _holder(3, "备注", 'type="body" sz="quarter" idx="3"', (0.75, 4.8, 6.0, 3.6), _BODY_WORDS[:_BODY_WORDS.index("</a:p>") + 6])) + "</p:cSld>"
            '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/></p:notesMaster>')


def _notes(words: list[str]) -> str:
    return (HEAD + f"<p:notes {NS}><p:cSld>" + _tree(
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="幻灯片"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="备注"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>'
        + "".join(f'<a:p><a:r><a:rPr lang="zh-CN"/><a:t>{esc(bare(x))}</a:t></a:r></a:p>' for w in words for x in w.split("\n") if x.strip())
        + "</p:txBody></p:sp>") + "</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>")


def make(text: str, picture: Picture | None, told: list[str] | None = None, copy: office_charts.Copy = _no_file) -> bytes:
    """told: gets a line for every chart. copy: makes one of an Excel file."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    before = text[:m.start()] if (m := re.search(r"^#{1,6}\s", text, re.M)) else ""
    theme = re.search(r"^\s*(?:主题|theme)(?:颜色)?\s*[:：]\s*(\S+)", before, re.M | re.I)
    colour = next((c for c in THEMES if theme and c in theme[1]), "蓝")
    if theme or re.match(r"\s*---\n", before):  # (what other makers of slides put there)
        text = text[len(before):]
    slides = [x for s in _slides(text, copy) for x in (_split(s) if s.kind == "page" else [s])]
    kind = "application/vnd.openxmlformats-officedocument.presentationml."
    media: dict[str, bytes] = {}
    charts: list[tuple[str, bytes]] = []
    parts: dict[str, str | bytes] = {}
    types = {"ppt/presentation.xml": kind + "presentation.main+xml", "ppt/slideMasters/slideMaster1.xml": kind + "slideMaster+xml",
             "ppt/theme/theme1.xml": "application/vnd.openxmlformats-officedocument.theme+xml", "docProps/core.xml": CORE_TYPE}
    order = [name for name, _ in LAYOUTS]
    for i, (_, xml) in enumerate(LAYOUTS, 1):
        parts[f"ppt/slideLayouts/slideLayout{i}.xml"] = xml
        parts[f"ppt/slideLayouts/_rels/slideLayout{i}.xml.rels"] = rels_part([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")])
        types[f"ppt/slideLayouts/slideLayout{i}.xml"] = kind + "slideLayout+xml"
    noted = [i for i, s in enumerate(slides, 1) if s.notes]
    for i, s in enumerate(slides, 1):
        page = _Page(s, i, picture, media, charts)
        parts[f"ppt/slides/slide{i}.xml"] = page.build()
        if told is not None:
            told += [f"第 {i} 页：{b[0].told()}" for k, b in s.blocks if k == "chart"]
        types[f"ppt/slides/slide{i}.xml"] = kind + "slide+xml"
        holds = any('<p:ph idx="1"/>' in x for x in page.shapes)
        layout = s.kind if s.kind != "page" else "untitled" if not s.title else "page" if holds else "bare"
        own = [("rId1", "slideLayout", f"../slideLayouts/slideLayout{order.index(layout) + 1}.xml"), *page.rels]
        if s.notes:
            own.append((f"rId{len(own) + 1}", "notesSlide", f"../notesSlides/notesSlide{i}.xml"))
            parts[f"ppt/notesSlides/notesSlide{i}.xml"] = _notes(s.notes)
            parts[f"ppt/notesSlides/_rels/notesSlide{i}.xml.rels"] = rels_part([("rId1", "notesMaster", "../notesMasters/notesMaster1.xml"), ("rId2", "slide", f"../slides/slide{i}.xml")])
            types[f"ppt/notesSlides/notesSlide{i}.xml"] = kind + "notesSlide+xml"
        parts[f"ppt/slides/_rels/slide{i}.xml.rels"] = rels_part(own)
    parts |= with_books("ppt", charts)
    types |= {f"ppt/charts/chart{i}.xml": office_charts.TYPE for i in range(1, len(charts) + 1)}
    rels = [("rId1", "slideMaster", "slideMasters/slideMaster1.xml"), ("rId2", "theme", "theme/theme1.xml"), *((f"rId{i + 10}", "slide", f"slides/slide{i}.xml") for i in range(1, len(slides) + 1))]
    if noted:
        rels.append(("rId3", "notesMaster", "notesMasters/notesMaster1.xml"))
        parts |= {"ppt/notesMasters/notesMaster1.xml": _notes_master(), "ppt/theme/theme2.xml": _theme("备注", colour),
                  "ppt/notesMasters/_rels/notesMaster1.xml.rels": rels_part([("rId1", "theme", "../theme/theme2.xml")])}
        types |= {"ppt/notesMasters/notesMaster1.xml": kind + "notesMaster+xml", "ppt/theme/theme2.xml": types["ppt/theme/theme1.xml"]}
    return zipped({
        "[Content_Types].xml": types_part({**XML_TYPES, "png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", **({"xlsx": office_charts.BOOK_TYPE} if charts else {})}, types),
        "_rels/.rels": rels_part([(i, t, target or "ppt/presentation.xml") for i, t, target in TOP_RELS]),
        "ppt/presentation.xml": HEAD + f'<p:presentation {NS} saveSubsetFonts="1"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                                + ('<p:notesMasterIdLst><p:notesMasterId r:id="rId3"/></p:notesMasterIdLst>' if noted else "") + "<p:sldIdLst>"
                                + "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 10}"/>' for i in range(1, len(slides) + 1))
                                + f'</p:sldIdLst><p:sldSz cx="{WIDE}" cy="{HIGH}"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels_part(rels),
        "ppt/slideMasters/slideMaster1.xml": _master(),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": rels_part([*((f"rId{i}", "slideLayout", f"../slideLayouts/slideLayout{i}.xml") for i in range(1, len(LAYOUTS) + 1)),
                                                                   (f"rId{len(LAYOUTS) + 1}", "theme", "../theme/theme1.xml")]),
        "ppt/theme/theme1.xml": _theme("voice-claude", colour), "docProps/core.xml": core(slides[0].title), **parts, **media})
