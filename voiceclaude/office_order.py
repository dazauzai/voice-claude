"""What is to become of a chart that is in a file already: reads the lines "改图：第 3 页的图，换成折线图，标题：各店销售额" and "删图：第 5 页的图", and the other ways in which a model may write them down
(把第 3 页的图换成折线图). office_change.py does it; a line of a chart that is new, 图表：…, is read by office_wish.py."""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from typing import Any

from .office_make import chart_words
from .office_wish import _FLAGS, _KEYS, _MORE, _OTHER_ONES, KINDS, Cannot, Wish, _kind, _said, begins, drawn_so, on_axis, wish

HOW = "写成「改图：第 3 页的图，换成折线图」；还能写「标题：…」「更新数，表：第 1 张」。不要了写「删图：第 3 页的图」。"
CAN = f"能改的有种类（{'、'.join(x for x in KINDS.split('、') if x != '散点图')}）、标题、数"


@dataclass
class Order:
    line: str
    which: str = ""  # 第 3 页的图
    kind: str = ""  # 堆积: whatever it is, piled up; ＋: whatever it is, with some of its series as lines
    perhaps: str = ""  # a kind that stands there alone: what it is to be, or what it is now
    title: str | None = None  # "": without one
    fresh: bool = False  # its numbers are to be taken anew
    gone: bool = False
    bare: bool = False  # what its numbers are in is not to stand behind the title
    less: list[str] = field(default_factory=list)  # these of its series are not to be drawn any more
    parts: list[tuple[str, str]] = field(default_factory=list)  # 增长率改成折线: (what is to be drawn so, how); one of its series, or the chart is called so. Then kind is only what a chart of that name is to be
    right: bool = False  # 用右轴: the lines have an axis of their own
    swap: bool = False  # 柱子和折线换过来
    wish: Wish = field(default_factory=Wish)  # where its numbers come from, as a line 图表：… says it

    def numbers(self) -> bool:
        """Is it to have other numbers, or the same ones chosen anew?"""
        w = self.wish
        return bool(self.fresh or w.file or w.area or w.sheet or w.all or w.by or w.axis or w.each or w.up or w.marks or w.unmarked)

    def only_of_dots(self) -> None:
        """纵轴：客流，标签：城市 mean something for a 散点图 alone. Cannot: the line says nothing else."""
        w = self.wish
        w.lost = [*w.lost, *[f"纵轴：{w.up}"] * bool(w.up), *[f"标签：{w.marks or '无'}"] * bool(w.marks or w.unmarked)]
        w.up, w.marks, w.unmarked = "", "", False
        self.something()

    def something(self) -> None:
        """Cannot: the line asks for nothing that can be done."""
        w = self.wish
        if not (self.gone or self.kind or self.parts or self.swap or w.second is False or self.perhaps or self.title is not None or self.numbers() or w.only or w.unit or self.bare or self.less):
            lost = "、".join(f"「{x}」" for x in w.lost)
            raise Cannot(f"{lost}改不了：{CAN}，或者整张删掉。别的请用户自己在 Office 里改。" if lost else f"没看出要改成什么。{HOW}")


_QUOTES = "「“『\"《"
_QUOTE = r"(?:「[^」]*」|“[^”]*”|『[^』]*』|\"[^\"]*\"|《[^》]*》)"
_PIECE = re.compile(rf"(?:{_QUOTE}|[^，,；;。{_QUOTES}]|[{_QUOTES}])+")
_POINT = r"\s*(?:[*+•-]\s+|\d{1,2}[.)、]\s*)?"
_IT = r"(?:一下)?(?:已有的?|原有的?|原来的?|现有的?|这|那|第)?\s*[张个]?\s*(?:图表?|图形|chart)\s*(\d{0,2})\s*[:：]\s*"
_NO = r"[\d一二两三四五六七八九十]{1,4}"
_REF = rf"(?:第\s*{_NO}\s*[页张个幅]|最后(?:面的?)?一?[页张个幅]|倒数第|封面|图\s?\d)"  # what a word that names a chart begins with
_HERE = rf"(?:{_IT}|[:：]\s*(?={_REF}|[{_QUOTES}]|(?:工作)?表))"  # 修改：第 3 页的图
_CHANGE = re.compile(rf"{_POINT}(?:修改|更改|更换|更新|调整|编辑|改动|改|换|update|edit|change|modify)\s*{_HERE}", re.I)
_DELETE = re.compile(rf"{_POINT}(?:删除|删掉|去掉|移除|删|delete|remove)\s*{_HERE}", re.I)
_INSTEAD = re.compile(rf"[，,；;]\s*(?:(?:改图?|替换掉?|换掉|代替|替代|取代|修改|更新|原图|要改的图|replace[sd]?|instead of)\s*[:：]\s*|(?:替换掉?|换掉|代替|替代|取代|replace[sd]?|instead of)\s*(?={_REF}|原来|[{_QUOTES}]|slide|page))", re.I)  # 图表：折线图，改：第 3 页的图
_THEN = re.compile(r"\s*[；;。]\s*(?=(?:修?改|删除?)图表?\s*\d{0,2}\s*[:：])")  # 图表：…；改图：…
_ANEW = re.compile(rf"(?:[，,\s]|请|麻烦|帮我|给我|再|另外?)*(?:新增|新建|新加|增加|添加|创建|插入|生成|绘制|制作|加|画|做|add|create|insert|draw|make|new)\s*[上了出]?\s*一?\s*[张个幅]?\s*(?:新的?)?\s*[^，,；;。:：第{_QUOTES}]{{0,12}}?(?:图|chart)", re.I)
_PLEASE = re.compile(r"^\s*(?:请|麻烦|帮我|给我|再|并且?|然后|同时|另外|顺便)*\s*(?:把|将)?\s*")
_EDIT = re.compile(rf"(?:修改|更改|调整|编辑|改动|改)(?:一下)?\s*(?={_REF}|[{_QUOTES}])")  # 修改第 3 页的图，换成折线图
_TO = r"(?:换成|改成|变成|转成|画成|做成|换为|改为|变为|转为|改用|换用|改画|(?:调整|设置|转换|修改|更改|更换|替换|切换|设)[为成]|变更为|切换到|改作|换作|换|改)"
_TO_KIND = re.compile(rf"(?P<which>.*?)(?:的?(?:图表)?(?:类型|种类|样式|形式))?\s*(?:也|都|全部?|一律)?\s*{_TO}\s*[:：]?\s*(?:一?[张个])?\s*(?P<kind>[^{_QUOTES}：:]{{1,20}}?)\s*(?:吧|了)?")
_TO_BOTH = re.compile(rf"(?P<which>[^（()）]{{0,80}}?)\s*{_TO}\s*[:：]?\s*(?P<both>[^（()），,]{{2,12}}[（(][^（()）]{{1,80}}[)）][^（()），,]{{2,12}}[（(][^（()）]{{1,80}}[)）])\s*(?:吧|了)?")  # 换成柱形图（销售额）＋折线图（增长率）
_USING = re.compile(r"(?P<which>.*(?:图|chart))?\s*(?:采|使)?用\s*(?P<kind>[^，,；;。：:用]{2,12})", re.I)  # 第 3 页的图用折线图
_SWAP = re.compile(r"(?:交换|互换|对调|调换)(?:一下)?\s*(?:柱[子形状]|折线)图?\s*[和与跟及、]\s*(?:柱[子形状]|折线)图?|(?:柱[子形状]|折线)图?\s*[和与跟及、]\s*(?:柱[子形状]|折线)图?\s*(?:互相|相互)?(?:对?换|对?调|交换|调换|互换|颠倒|反|倒)(?:一下|过来|位置|个?位)*")
_KEY_KIND = re.compile(r"(?:(?:图表)?(?:类型|种类)|新(?:类型|种类)|kind|type|chart\s?type)\s*[:：=]\s*(?P<kind>.+)", re.I)
_TO_TITLE = re.compile(r"(?P<which>.*?)的?(?:图表?)?上?的?(?:标题|名字|题目|名称|title)\s*(?:(?:换成|改成|变成|改为|换为|写成|定为|(?:调整|设置|修改|更改|设)[为成]|改|换|叫做?|用|是|为)\s*[:：=]?|[:：=])\s*(?P<title>.+)", re.I)
_TITLED = re.compile(rf"(?:图表?的?)?(?:标题|名字|题目|名称)\s*(?:(?:(?:是|为|叫做?)|[:：=])?\s*(?P<q>{_QUOTE})|(?:是|为|叫做?)\s*(?P<bare>[^，,；;。:：{_QUOTES}]{{1,40}}?))\s*的\s*(?=(?:那|这)?一?[张个幅]?\s*[^，,；;。:：的{_QUOTES}]{{0,6}}图)")  # 标题是「各店销售额」的图
_NO_TITLE = re.compile(r"(?P<which>.*?)(?:(?:去掉|删掉|删除|不要|取消|拿掉)(?:图表?的?)?标题|的?标题(?:去掉|删掉|删除|不要|取消|拿掉)了?)")
_NUMBERS = r"(?:数据?|数字|数值|内容)"
_NEW = r"(?:更新|刷新|重新取|重取|同步)"
_FRESH = re.compile(rf"(?P<which>.*?)的?(?:{_NUMBERS}\s*(?:也|都)?\s*(?:{_NEW}|换成新的|改成最新的?|换掉|重新算)(?:一下)?|{_NEW}(?:一下)?\s*{_NUMBERS}?|(?:换|用|改成|换成)(?:最新|新)的?{_NUMBERS})\s*了?")
_FRESH_IT = re.compile(rf"{_NEW}(?:一下)?\s*(?P<which>.*?)的?{_NUMBERS}?")
_FROM = re.compile(rf"(?:{_NEW}\s*{_NUMBERS}?|{_NUMBERS}\s*(?={_NEW}|换成|改成|改用|换用|换为|改为|用|[:：]))\s*(?:{_NEW}|换成|改成|改用|换用|换为|改为|为|成)?\s*[:：]?\s*(?:用|取自|来自|照着?|按照?|根据)?\s*"
                   rf"(?:(?P<yes>是的?|对|要|yes|true|1)|(?:文件里的?)?第\s*(?P<n>{_NO})\s*[张个]\s*(?:表格?)?|表格?\s*[:：]\s*(?P<table>.+?))\s*(?:里?的?数据?)?", re.I)  # 数据换成第 4 张表格
_GONE = re.compile(r"(?:(?:删除|删掉|删去|去掉|移除|拿掉|删)\s*(?P<a>.*?)|(?P<b>.*?)\s*(?:给|都|也)?(?:删除|删掉|删去|去掉|移除|拿掉|删))\s*(?:吧|了)?")
_KEY = "|".join(sorted((k for k in _KEYS if k not in ("类型", "种类")), key=len, reverse=True))
_OPTION = re.compile(rf"(?:{_KEY})\s?[:：=].*|(?:{_FLAGS})|只(?:画|要|看|显示).+", re.I | re.S)
_ANY_KEY = re.compile(r"[A-Za-z\u4e00-\u9fff_ ]{1,10}\s?[:：=].*", re.S)
_ABOUT = re.compile(rf"图|{_QUOTE}|第\s*[\d一二三四五六七八九十]+\s*页")
_NEXT = r"(?=(?:\d{1,2}\s*[.)、]\s*)?(?:(?:改|删)图表?|图表)\s*\d{0,2}\s*[:：])"
_ALSO = re.compile(rf"(?:[；;，,、。]\s*|\s+)(?:(?:然后|并且?|同时|再)\s*)?(?:{_NEXT}|(?=(?:把|将)(?:第\s*[\d一二三四五六七八九十]|[{_QUOTES}])))|[；;。]\s*(?=(?:修改|更改|调整|删除|删掉)\s*[:：]|{_REF})")
_ANOTHER = re.compile(rf"(?:第\s*{_NO}\s*[页张个幅]|最后(?:面的?)?一?[页张个幅]|倒数第)[^，,:：]*图|第\s*{_NO}\s*页")
_NOTHING = re.compile(r"(?:无|没有|不要|空|none|no|空白)", re.I)
_PILED = re.compile(r"堆[积叠][式型]?的?")
_BARE = re.compile(r"(?:标题里?)?(?:不要|去掉|不写|不带)单位|单位\s*[:：=]\s*(?:无|没有|不要|空|none|no)", re.I)


def _hidden(line: str) -> tuple[str, list[str]]:
    """The line with a sign for each thing that stands in quotes, and those things: a title is no order, whatever it says („「换成新系统以后」，换成折线图")."""
    kept: list[str] = []
    line = re.sub(r"\s{4,}", "   ", line.replace("**", ""))

    def said(m: re.Match) -> str:  # 标题：各店销售额（单位：万元）
        kept.append(m[0][1:-1])
        return m[0][0] + chr(0xE000 + len(kept) - 1) + m[0][-1]

    def one(m: re.Match) -> str:
        inner = m[0][1:-1]
        if (kind := _kind(inner, False)) and kind[2] == len(inner) and re.search(rf"(?:{_TO}|(?:类型|种类|kind|type)\s*[:：=])\s*$", line[max(0, m.start() - 12):m.start()], re.I):
            return inner  # 换成「折线图」
        kept.append(inner)
        return m[0][0] + chr(0xE000 + len(kept) - 1) + m[0][-1]
    return (line, []) if re.search("[\ue000-\uf8ff]", line) or line.count("」") + line.count("”") + line.count('"') + line.count("》") + line.count("』") + line.count("）") + line.count(")") > 6000 else (re.sub(r"[（(][^（）()]{0,200}[:：=，,；;][^（）()]{0,200}[）)]", said, re.sub(_QUOTE, one, line)), kept)


def _shown(x: Any, kept: list[str]) -> Any:
    """With what stood in the quotes."""
    if isinstance(x, list):
        return [_shown(y, kept) for y in x]
    for _ in range(2 if isinstance(x, str) and kept else 0):  # (a quote in brackets)
        x = re.sub("[\ue000-\uf8ff]", lambda m: kept[i] if (i := ord(m[0]) - 0xE000) < len(kept) else m[0], x)
    return x


def _names_it(said: str) -> str:
    """标题是「各店」的图换成折线图: which chart, and not a new title."""
    return _TITLED.sub(lambda m: f"{m['q'] or '「' + m['bare'] + '」'}的", said)


def _new_kind(said: str) -> str:
    """折线图, as we call it; "" for what is no kind of chart. Cannot: one that we do not draw."""
    said = said.strip(" 的「」“”\"")
    if _PILED.fullmatch(said):
        return "堆积"
    if said == "柱子":
        return "柱形图"
    if (found := _kind(said, False)) and found[2] == len(said):
        return found[0]
    w = wish(f"图表：{said}", True) if re.search("图|chart", said, re.I) else None  # says which we can draw, for all others
    return w.kind if w and not w.title else ""


def about(line: str) -> bool:
    """Is this line about a chart that is there, and not one of a new chart?"""
    line = _hidden(line)[0]
    if _CHANGE.match(line) or _DELETE.match(line):
        return True
    if chart_words(line):
        return bool(_INSTEAD.search(line))
    if len(line) > 400 or not _ABOUT.search(line) or _ANEW.match(line):
        return False
    said = _EDIT.sub("", _names_it(_PLEASE.sub("", line.strip().rstrip("。.！!"))), count=1)
    first, *others = [x for m in _PIECE.finditer(said) if (x := m[0].strip())] or [""]
    to = _TO_KIND.fullmatch(first)
    acts = to and re.search(r"图|堆[积叠]|^(?:折线|曲线|柱[子形状])$", to["kind"]) and _ABOUT.search(to["which"]) or (_TO_TITLE.fullmatch(first) or _NO_TITLE.fullmatch(first)) and not _OPTION.fullmatch(first) or _GONE.fullmatch(first) or _FRESH.fullmatch(first) or _FRESH_IT.fullmatch(first)
    title = _TO_TITLE.fullmatch(first)
    if to and not to["which"].strip() and re.search(r"图|堆[积叠]", to["kind"]) and any(map(_ANOTHER.match, others)):  # 换成折线图，第 3 页的图
        return True
    if title and not title["which"].strip() and any("图" in x and _ANOTHER.match(x) for x in others):  # 标题：甲，第 3 页的图
        return True
    return bool(_ABOUT.search(first) and (acts or any(map(_acts, others))) and not _KEY_KIND.fullmatch(first) and not (others and begins(first)))


def orders(line: str) -> bool:
    """改图：第 3 页的图，换成折线图: written the way that the tools are told, and not words that somebody wants in his text (改图：小王，周三前)."""
    m = re.match(r"\s*(?:[-*+•]\s+)?(?:\*\*)?([改删])图(?:\*\*)?\s*[:：]\s*(?=\S)", line)
    if not m:
        return False
    try:
        o = order(line)
    except Cannot:
        return False
    return bool(re.search(r"图|第\s*\S{1,4}\s*[页张]|「", line[m.end():] if o.gone else o.which or "图"))


def apart(line: str) -> list[str]:
    """Several of them in one line: 改图：…；删图：…"""
    its, kept = _hidden(line)
    if chart_words(its):  # a new one, and what is to become of another behind it
        return [_shown(x, kept) for x in _THEN.split(its) if x.strip()] if _THEN.search(its) else [line]
    if not about(line):
        return [line]
    first, *others = [x for x in _ALSO.split(its) if x.strip()] or [its]
    head = "删图：" if _DELETE.match(its) else "改图：" if _CHANGE.match(its) else ""  # 删图：第 3 页的图；第 5 页的图
    return [_shown(x, kept) for x in (first, *(head * bool(re.match(_REF, x) and not (head == "删图：" and about(x))) + x for x in others))]


def wants(line: str) -> bool:
    """Does it ask for new numbers without saying where they are? Then they are those of the table that comes along with it."""
    try:
        o = order(line)
    except Cannot:
        return True
    return o.fresh and not (o.wish.file or o.wish.area or o.wish.sheet)


def order(line: str, comes: bool = False) -> Order:
    """What the line asks for. Cannot: what of it makes no sense; nothing of it is passed over. comes: a table comes along with it."""
    its, kept = _hidden(line)
    try:
        o = _order(its, comes)
    except Cannot as e:
        raise Cannot(_shown(str(e), kept)) from None
    o.line, o.which, o.title, o.less = line.strip(), _shown(o.which, kept), _shown(o.title, kept), _shown(o.less, kept)
    o.parts = [(_shown(name, kept), kind) for name, kind in o.parts]
    o.wish = dataclasses.replace(o.wish, **{f.name: _shown(getattr(o.wish, f.name), kept) for f in dataclasses.fields(o.wish)})
    return o


def _order(line: str, comes: bool) -> Order:
    o = Order(line.strip())
    said, gone = line.strip().rstrip("。！!"), False
    anew = re.match(rf"{_POINT}(?:更新|update)", said, re.I) is not None  # 更新：第 3 页的图
    if m := _CHANGE.match(said):
        said = f"第 {m[1]} 张图，" * bool(m[1]) + said[m.end():]
    elif m := _DELETE.match(said):
        said, gone = f"第 {m[1]} 张图，" * bool(m[1]) + said[m.end():], True
    elif (m := _INSTEAD.search(said)) and (words := chart_words(said[:m.start()])):
        which, comma, rest = said[m.end():].partition("，")
        said = f"{which}，类型：{words.rest}{comma}{rest}"
    said = _EDIT.sub("", _names_it(_PLEASE.sub("", said)), count=1)
    which: list[str] = []
    rest: list[str] = []
    for m in _PIECE.finditer(said):
        if m[0].strip():
            _read(m[0].strip(), o, which, rest, gone)
    o.gone = o.gone or gone
    if o.right and not (o.parts or any(re.match("右|次|副", x) for x in rest)):
        rest.append("右轴：")
    if rest:
        lost = o.wish.lost
        both = any(re.match(r"柱|折?线|曲线|[左右主次副]|y\d|第[一二]", x, re.I) for x in rest)  # 折线：增长率
        o.wish = wish(f"图表：{o.kind if '＋' in o.kind else '柱形图＋折线图' if both else '柱形图'}，" + "，".join(rest), True) or Wish()
        w = o.wish
        if o.right:
            w.second, w.lost = True, [x for x in w.lost if x != "右轴："]
        if (w.bars or w.lines or w.second) and not o.parts:  # 折线：增长率
            if o.kind == "折线图" and not w.bars or o.kind in ("柱形图", "堆积柱形图") and w.bars and not w.lines:
                its, (one, other) = "、".join(w.lines or w.bars) or "增长率", ("折线", "柱子") if o.kind == "折线图" else ("柱子", "折线")
                raise Cannot(f"「{its}」画成{one}，别的画成{other}，写「换成柱形图＋折线图，{one}：{its}」；整张都换成{one}、只画它，写「换成{o.kind}，数据：{its}」。")
            if o.kind in ("", "堆积", "柱形图", "堆积柱形图", "折线图"):
                o.kind = "堆积柱形图＋折线图" if "堆积" in o.kind else "柱形图＋折线图" if o.kind else "＋"
            elif "＋" not in o.kind:
                lost = [*lost, *(f"{x}：{'、'.join(its)}" for x, its in (("柱子", w.bars), ("折线", w.lines)) if its)]
                w.bars, w.lines, w.second = [], [], None
        if w.title or w.untitled:
            if o.title is not None or sum(bool(re.match(r"(?:图?表?标题|题目|名称|title)\s?[:：=]", x, re.I)) for x in rest) > 1:
                raise Cannot("一行里写了两个标题。一行只改一张图，分开写。")
            o.title = "" if w.untitled else w.title
            w.title, w.untitled = "", False
        if w.place and not which:  # 改图，位置：第 3 页
            which.append(w.place)
            w.place = ""
        for x in [x for x in w.lost if (its := wish(f"图表：散点图，{x}", True)) and (its.marks or its.unmarked)]:  # 标签：城市
            its = wish(f"图表：散点图，{x}", True)
            w.marks, w.unmarked, w.lost = its.marks, its.unmarked, [y for y in w.lost if y != x]
        w.lost = [*lost, *w.lost, *([f"位置：{w.place}"] if w.place else ()), *([] if w.table is None else ["带表格" if w.table else "不带表格"])]
        w.place, w.table = "", None
        o.fresh = o.fresh or bool(w.file or w.area)
    o.fresh = o.fresh or comes and not (o.gone or gone)
    o.which = "，".join(which)
    if anew and which and not (rest or gone or o.gone or o.kind or o.perhaps or o.title is not None or o.wish.lost or o.bare or o.less):
        o.fresh = True
    if o.gone and (o.kind or o.title or o.fresh or o.less):
        raise Cannot("又要删，又要改，不知道要哪样。分成两行写。")
    if o.less and (o.wish.only or o.numbers()):
        raise Cannot(f"去掉「{'、'.join(o.less)}」和别的取数写在了一起。只写要留下的：「数据：…」。")
    o.something()
    return o


def _read(piece: str, o: Order, which: list[str], rest: list[str], gone: bool) -> None:
    """One piece of the line, between two commas."""
    before = lambda m: which.append(m["which"].strip()) if m["which"].strip() else None
    x = _PLEASE.sub("", piece).strip() or piece
    if not (gone or any(re.match("(?:图?表?标题|题目|名称|title)", y, re.I) for y in rest)):
        if (m := _TO_BOTH.fullmatch(x)) and (w := wish(f"图表：{m['both']}", True)) and w.bars and w.lines:
            _is(o, w.kind)
            before(m)
            rest += [f"柱子：{'、'.join(w.bars)}", f"折线：{'、'.join(w.lines)}"]
            return
        if (its := on_axis(x)) and not re.search("[图页]", its[0]):  # 增长率用右轴
            o.right = o.right or its[1] == "右轴"
            rest += [f"{its[1]}：{its[0]}"] * bool(its[0])
            return
        if (m := _USING.fullmatch(x)) and (m["which"] or "图" in m["kind"]) and (kind := _new_kind(m["kind"])):
            _is(o, kind)
            which += [m["which"].strip()] if m["which"] else []
            return
        if _SWAP.fullmatch(x):
            o.swap = True
            return
        if (its := drawn_so(x)) and not _TO_TITLE.fullmatch(x) and _of_it(o, which, m["which"] if (m := _TO_KIND.fullmatch(x)) else its[0], "折线图" if its[1] == "折线" else "柱形图"):  # (改为折线图 and 类型改成折线图 name none of them)
            return
    if not gone and _ANOTHER.match(x) and (rest or o.kind or o.title is not None or o.fresh or o.gone or o.less):
        if which:
            raise Cannot(f"一行只改一张图，「{x[:30]}」那张另起一行写。")
        if not _acts(x) and not _TO_KIND.fullmatch(x):  # 换成折线图，第 3 页的图
            which.append(x)
            return
    if rest and not _OPTION.fullmatch(x) and not _FROM.fullmatch(x) and not _acts(x):  # it goes on with what stands before it: 标题：一季度，各店
        rest.append(piece)
        return
    if gone:
        which.append(x)
    elif m := _FROM.fullmatch(x):
        o.fresh = True
        if table := m["table"] or m["n"] and f"第 {m['n']} 张":
            rest.append(f"表：{table}")
    elif m := _KEY_KIND.fullmatch(x):
        _is(o, _known(m["kind"], x, o))
    elif m := _NO_TITLE.fullmatch(x):
        o.title = ""
        before(m)
    elif _PILED.fullmatch(x):
        o.kind = "堆积" + o.kind * (o.kind in _CAN_PILE)
    elif _BARE.fullmatch(x):
        o.bare = True
    elif _OPTION.fullmatch(x):
        rest.append(x)
    elif m := _TO_TITLE.fullmatch(x):
        title = _said(m["title"])
        o.title = "" if _NOTHING.fullmatch(title) else title
        before(m)
    elif m := _FRESH.fullmatch(x) or _FRESH_IT.fullmatch(x):
        o.fresh = True
        before(m)
    elif (m := _TO_KIND.fullmatch(x)) and (m["which"].strip() or re.search(r"图|堆[积叠]", m["kind"]) or not which):
        kind = _known(m["kind"], x, o)
        if not (kind in ("柱形图", "折线图") and _of_it(o, which, m["which"], kind)):
            _is(o, kind)
            before(m)
    elif _MORE.fullmatch(x) and which:  # 去掉图例
        o.wish.lost.append(x)
    elif which and (m := _GONE.fullmatch(x)) and (what := (m["a"] or m["b"] or "").strip()) and not re.search(rf"图|^{_REF}|标题", what):  # 去掉「三月」: of its series
        o.less += [y for z in re.findall(rf"{_QUOTE}|[^、和与及/{_QUOTES}]+", what) if (y := _said(re.sub(r"^(?:这|那)|(?:这|那)?一?(?:组数?|列|行|条|根)$", "", z.strip())))]
    elif (m := _GONE.fullmatch(x)) and (what := (m["a"] or m["b"] or "").strip() or which):
        o.gone = True
        which += [what] if isinstance(what, str) else []
    elif (which or o.title is not None or o.fresh) and (kind := _kind(x, False)) and kind[2] == len(x):
        o.perhaps = kind[0]
    elif _ANY_KEY.fullmatch(x) and not re.match(rf"(?:图表?|第|{_QUOTE})", x):
        o.wish.lost.append(x)
        rest += [x] if rest else []
    elif o.kind or o.title is not None or o.fresh:
        raise Cannot(f"「{x[:30]}」没看懂。{CAN}。{HOW}")
    else:
        which.append(x)


def _acts(x: str) -> bool:
    return any(p.fullmatch(x) for p in (_KEY_KIND, _NO_TITLE, _FRESH, _BARE, _FROM)) or bool((m := _TO_KIND.fullmatch(x)) and re.search("图", m["kind"])) or bool((m := _TO_TITLE.fullmatch(x)) and not m["which"].strip())


_CAN_PILE = ("柱形图", "条形图", "面积图", "柱形图＋折线图")


def _of_it(o: Order, which: list[str], name: str, kind: str) -> bool:
    """增长率改成折线: notes down what is to be drawn so, and that the chart has it. False: that is a chart."""
    of, _, name = m.groups() if (m := re.fullmatch(r"(?:(.*[图页])(里面?|中|上)?的)?(?:其中的?|里面?的)?(.*)", name.strip(), re.S)) else ("", "", name)
    if not name.strip() or re.search(rf"[图页张幅]|chart|^{_REF}", name, re.I):
        return False
    rest = bool(o.parts) and _OTHER_ONES.fullmatch(name.strip())  # 增长率画折线，其他画柱子
    which += [x.strip() for x in (of, name) if x and not (rest and x is name)]
    if rest:
        name = ""
    o.parts.append((_said(name), kind))
    o.kind = kind if len({k for _, k in o.parts}) == 1 and o.kind in ("", kind) else ""
    return True


def _is(o: Order, kind: str) -> None:
    if o.kind == "堆积" and kind in _CAN_PILE:
        kind, o.kind = "堆积" + kind, ""
    if o.kind not in ("", kind):
        raise Cannot(f"一行里又要换成{o.kind}，又要换成{kind}。一行只改一张图，分开写。")
    o.kind = kind


def _known(said: str, x: str, o: Order) -> str:
    if m := re.fullmatch(r"([^（(]*图)\s*[（(](.*)[）)]", said.strip(), re.S):  # 折线图（带标记）
        said, more = m[1], m[2].strip()
        o.wish.lost += [more] * bool(more)
    if re.match(r"3\s?D|三维|立体", said.strip(), re.I):
        raise Cannot("立体的图画不了，换成平面的可以：把「3D」去掉再写一次，并告诉用户。")
    if kind := _new_kind(said):
        return kind
    raise Cannot(f"「{x[:30]}」改不了：{CAN}，或者整张删掉。别的请用户自己在 Office 里改。")


# ---------- as an object ----------

_key = lambda k: re.sub(r"[\s_-]", "", str(k)).lower()
_WHICH = ("改图", "改图表", "修改图表", "更新图表", "编辑图表", "修改", "改", "更新", "编辑", "哪张图", "哪个图", "哪一张", "要改的图", "目标", "原图", "图", "which", "target", "targetchart", "change", "edit", "update", "modify", "changechart", "updatechart", "editchart")
_AWAY = ("删图", "删除图表", "删图表", "删除", "删", "删掉", "delete", "remove", "deletechart", "removechart")
_DO = ("action", "op", "operation", "操作", "动作")
_DOES = (*(x for x in _WHICH if x != "图"), "replace", "替换", "换", "convert", "set", "alter", "adjust", "调整", "转换", "modifychart", "replacechart", "changetype", "changekind", "settitle")
_CALLED = ("标题", "图表标题", "名称", "名字", "title", "charttitle", "name", "caption")
_SHEET = ("工作表", "sheet", "sheetname", "worksheet")


def of_dict(d: dict) -> tuple[str, dict] | None:
    """{"改图": "第 3 页的图", "类型": "折线图"}, {"action": "delete", "page": 5}: how its line begins, and what of it is still to be written; None for a new chart."""
    keys = {_key(k): k for k in d}
    do = str(d[keys[k]]).strip().lower() if (k := next((k for k in _DO if k in keys), None)) else ""
    away = next((k for k in _AWAY if k in keys and d[keys[k]]), None)
    which = away or next((k for k in _WHICH if k in keys and d[keys[k]]), None)
    deletes = bool(away) or _key(do) in _AWAY
    if not which and not deletes and _key(do) not in _DOES:
        return None
    used = {keys[k] for k in (*(k for k in _DO if k in keys), *([which] if which else []))}
    nth = lambda v: f"第 {str(v).strip()} 张图" if str(v).strip().isdigit() else str(v)
    said = [nth(d[keys[which]])] if which and not isinstance(d[keys[which]], bool) else []
    if not said and "chart" in keys and not isinstance(d[keys["chart"]], (dict, list, bool)) and d[keys["chart"]]:  # {"action": "update", "chart": "第 3 页的图"}
        used.add(keys["chart"])
        said.append(nth(d[keys["chart"]]))
    for k in ("page", "slide", "页", "页码", "第几页", "slidenumber", "pagenumber"):
        if k in keys and d[keys[k]] not in (None, "", False):
            used.add(keys[k])
            said.insert(0, f"第 {v} 页" if (v := str(d[keys[k]]).strip()).isdigit() else v)
            break
    rest: dict[Any, Any] = {k: v for k, v in d.items() if k not in used}
    there = {_key(k): k for k, v in rest.items() if v not in (None, "", False, [], {})}
    where_from = [k for k in there if k in ("文件", "file", "workbook", "区域", "范围", "range", "area", "datarange") or re.match(rf"{_NEW}|refresh", k)]
    if (k := next((k for k in _SHEET if k in there), None)) and not where_from:  # on which sheet it is, and not where its numbers come from
        said.insert(0, f"表「{rest.pop(there[k])}」")
    if not deletes:
        return "改图：" + "，".join(said), rest
    for k, v in rest.items():  # {"action": "delete", "title": "费用构成"}: nothing of it is passed over
        if v not in (None, "", False, True, [], {}):
            said.append(f"「{v}」" if _key(k) in _CALLED else str(v) if _key(k) in ("类型", "种类", "type", "kind", "charttype", "图表类型", "where", "位置", "which") else f"{k}：{v}")
    return "删图：" + "，".join(said), {}
