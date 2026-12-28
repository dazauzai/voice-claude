"""What is to become of a chart that is in a file already: reads the lines "改图：第 3 页的图，换成折线图，标题：各店销售额" and "删图：第 5 页的图", and the other ways in which a model may write them down
(把第 3 页的图换成折线图). office_change.py does it; a line of a chart that is new, 图表：…, is read by office_wish.py."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .office_make import chart_words
from .office_wish import _FLAGS, _KEYS, KINDS, Cannot, Wish, _kind, _said, begins, wish

HOW = "写成「改图：第 3 页的图，换成折线图」；还能写「标题：…」「更新数，表：第 1 张」。不要了写「删图：第 3 页的图」。"
CAN = f"能改的有种类（{KINDS}）、标题、数"


@dataclass
class Order:
    line: str
    which: str = ""  # 第 3 页的图
    kind: str = ""  # 堆积: whatever it is, piled up
    perhaps: str = ""  # a kind that stands there alone: what it is to be, or what it is now
    title: str | None = None  # "": without one
    fresh: bool = False  # its numbers are to be taken anew
    gone: bool = False
    wish: Wish = field(default_factory=Wish)  # where its numbers come from, as a line 图表：… says it

    def numbers(self) -> bool:
        """Is it to have other numbers, or the same ones chosen anew?"""
        w = self.wish
        return bool(self.fresh or w.file or w.area or w.sheet or w.all or w.by)


_QUOTES = "「“『\"《"
_QUOTE = r"(?:「[^」]*」|“[^”]*”|『[^』]*』|\"[^\"]*\"|《[^》]*》)"
_PIECE = re.compile(rf"(?:{_QUOTE}|[^，,；;。{_QUOTES}]|[{_QUOTES}])+")
_POINT = r"\s*(?:[*+•-]\s+|\d{1,2}[.)、]\s*)?"
_IT = r"(?:一下)?(?:已有的?|原有的?|原来的?|现有的?|这|那|第)?\s*[张个]?\s*(?:图表?|图形|chart)\s*(\d{0,2})\s*[:：]\s*"
_CHANGE = re.compile(rf"{_POINT}(?:修改|更改|更换|更新|调整|编辑|改动|改|换|update|edit|change|modify)\s*{_IT}", re.I)
_DELETE = re.compile(rf"{_POINT}(?:删除|删掉|去掉|移除|删|delete|remove)\s*{_IT}", re.I)
_INSTEAD = re.compile(r"[，,；;]\s*(?:改图?|替换掉?|代替|替代|取代|修改|更新|原图|要改的图|replace[sd]?|instead of)\s*[:：]\s*", re.I)  # 图表：折线图，改：第 3 页的图
_PLEASE = re.compile(r"^\s*(?:请|麻烦|帮我|再)*\s*(?:把|将)?\s*")
_TO = r"(?:换成|改成|变成|转成|画成|做成|换为|改为|变为|转为|改用|换用|改画|换|改)"
_TO_KIND = re.compile(rf"(?P<which>.*?)(?:的?(?:图表)?(?:类型|种类|样式|形式))?\s*(?:也|都|全部?|一律)?\s*{_TO}\s*(?:一?[张个])?\s*(?P<kind>[^{_QUOTES}：:]{{1,20}}?)\s*(?:吧|了)?")
_KEY_KIND = re.compile(r"(?:(?:图表)?(?:类型|种类)|新(?:类型|种类)|kind|type|chart\s?type)\s*[:：=]\s*(?P<kind>.+)", re.I)
_TO_TITLE = re.compile(r"(?P<which>.*?)的?(?:图表?)?上?的?(?:标题|名字|题目|名称|title)\s*(?:换成|改成|变成|改为|换为|设为|设成|写成|改|换|叫做?|用|是|[:：=])\s*(?P<title>.+)", re.I)
_NO_TITLE = re.compile(r"(?P<which>.*?)(?:(?:去掉|删掉|删除|不要|取消|拿掉)(?:图表?的?)?标题|的?标题(?:去掉|删掉|删除|不要|取消|拿掉)了?)")
_NUMBERS = r"(?:数据?|数字|数值|内容)"
_NEW = r"(?:更新|刷新|重新取|重取|同步)"
_FRESH = re.compile(rf"(?P<which>.*?)的?(?:{_NUMBERS}\s*(?:也|都)?\s*(?:{_NEW}|换成新的|改成最新的?|换掉|重新算)(?:一下)?|{_NEW}(?:一下)?\s*{_NUMBERS}?|(?:换|用|改成|换成)(?:最新|新)的?{_NUMBERS})\s*了?")
_FRESH_IT = re.compile(rf"{_NEW}(?:一下)?\s*(?P<which>.*?)的?{_NUMBERS}?")
_GONE = re.compile(r"(?:(?:删除|删掉|删去|去掉|移除|拿掉|删)\s*(?P<a>.*?)|(?P<b>.*?)\s*(?:给|都|也)?(?:删除|删掉|删去|去掉|移除|拿掉|删))\s*(?:吧|了)?")
_KEY = "|".join(sorted((k for k in _KEYS if k not in ("类型", "种类")), key=len, reverse=True))
_OPTION = re.compile(rf"(?:{_KEY})\s?[:：=].*|(?:{_FLAGS})|只(?:画|要|看|显示).+", re.I | re.S)
_ANY_KEY = re.compile(r"[A-Za-z\u4e00-\u9fff_ ]{1,10}\s?[:：=].*", re.S)
_ABOUT = re.compile(rf"图|{_QUOTE}|第\s*[\d一二三四五六七八九十]+\s*页")
_NEXT = r"(?=(?:\d{1,2}\s*[.)、]\s*)?(?:(?:改|删)图表?|图表)\s*\d{0,2}\s*[:：])"
_ALSO = re.compile(rf"(?:[；;，,、。]\s*|\s+)(?:(?:然后|并且?|同时|再)\s*)?(?:{_NEXT}|(?=(?:把|将)(?:第\s*[\d一二三四五六七八九十]|[{_QUOTES}])))")
_NOTHING = re.compile(r"(?:无|没有|不要|空|none|no|空白)", re.I)
_PILED = re.compile(r"堆[积叠][式型]?的?")


def _new_kind(said: str) -> str:
    """折线图, as we call it; "" for what is no kind of chart. Cannot: one that we do not draw."""
    said = said.strip(" 的「」“”\"")
    if _PILED.fullmatch(said):
        return "堆积"
    if (found := _kind(said, False)) and found[2] == len(said):
        return found[0]
    w = wish(f"图表：{said}", True) if re.search("图|chart", said, re.I) else None  # says which we can draw, for all others
    return w.kind if w and not w.title else ""


def about(line: str) -> bool:
    """Is this line about a chart that is there, and not one of a new chart?"""
    if _CHANGE.match(line) or _DELETE.match(line):
        return True
    if chart_words(line):
        return bool(_INSTEAD.search(line))
    if len(line) > 400 or not _ABOUT.search(line):
        return False
    said = _PLEASE.sub("", line.strip().rstrip("。.！!"))
    first, *others = [x for m in _PIECE.finditer(said) if (x := m[0].strip())] or [""]
    to = _TO_KIND.fullmatch(first)
    acts = to and re.search(r"图|堆[积叠]", to["kind"]) and _ABOUT.search(to["which"]) or (_TO_TITLE.fullmatch(first) or _NO_TITLE.fullmatch(first)) and not _OPTION.fullmatch(first) or _GONE.fullmatch(first) or _FRESH.fullmatch(first) or _FRESH_IT.fullmatch(first)
    return bool(_ABOUT.search(first) and (acts or any(map(_acts, others))) and not _KEY_KIND.fullmatch(first) and not (others and begins(first)))


def apart(line: str) -> list[str]:
    """Several of them in one line: 改图：…；删图：…"""
    return [x for x in _ALSO.split(line) if x.strip()] if about(line) and not chart_words(line) else [line]


def wants(line: str) -> bool:
    """Does it ask for new numbers without saying where they are? Then they are those of the table that comes along with it."""
    try:
        o = order(line)
    except Cannot:
        return True
    return o.fresh and not (o.wish.file or o.wish.area or o.wish.sheet)


def order(line: str, comes: bool = False) -> Order:
    """What the line asks for. Cannot: what of it makes no sense; nothing of it is passed over. comes: a table comes along with it."""
    o = Order(line.strip())
    said, gone = line.strip().rstrip("。！!"), False
    if m := _CHANGE.match(said):
        said = f"第 {m[1]} 张图，" * bool(m[1]) + said[m.end():]
    elif m := _DELETE.match(said):
        said, gone = f"第 {m[1]} 张图，" * bool(m[1]) + said[m.end():], True
    elif m := _INSTEAD.search(said):
        words = chart_words(said[:m.start()])
        which, comma, rest = said[m.end():].partition("，")
        said = f"{which}，类型：{words.rest}{comma}{rest}"
    said = _PLEASE.sub("", said)
    which: list[str] = []
    rest: list[str] = []
    for m in _PIECE.finditer(said):
        x = _PLEASE.sub("", m[0]).strip()
        if x:
            _read(x, o, which, rest, gone)
    o.gone = o.gone or gone
    if rest:
        o.wish = wish("图表：柱形图，" + "，".join(rest), True) or Wish()
        w = o.wish
        if w.title or w.untitled:
            o.title = "" if w.untitled else w.title
            w.title, w.untitled = "", False
        if w.place:  # 改图，位置：第 3 页
            which.append(w.place)
            w.place = ""
        o.fresh = o.fresh or bool(w.file or w.area)
    o.fresh = o.fresh or comes and not (o.gone or gone)
    o.which = "，".join(which)
    if o.gone and (o.kind or o.title or o.fresh):
        raise Cannot("又要删，又要改，不知道要哪样。分成两行写。")
    if not (o.gone or o.kind or o.perhaps or o.title is not None or o.numbers() or o.wish.only):
        lost = "、".join(f"「{x}」" for x in o.wish.lost)
        raise Cannot(f"{lost}改不了：{CAN}，或者整张删掉。别的请用户自己在 Office 里改。" if lost else f"没看出要改成什么。{HOW}")
    return o


def _read(x: str, o: Order, which: list[str], rest: list[str], gone: bool) -> None:
    """One piece of the line, between two commas."""
    before = lambda m: which.append(m["which"].strip()) if m["which"].strip() else None
    if rest and not _OPTION.fullmatch(x) and not _acts(x):  # it goes on with what stands before it: 标题：一季度，各店
        rest.append(x)
        return
    if gone:
        which.append(x)
    elif m := _KEY_KIND.fullmatch(x):
        _is(o, _known(m["kind"], x))
    elif m := _NO_TITLE.fullmatch(x):
        o.title = ""
        before(m)
    elif _PILED.fullmatch(x):
        o.kind = "堆积"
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
        _is(o, _known(m["kind"], x))
        before(m)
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
    return any(p.fullmatch(x) for p in (_KEY_KIND, _NO_TITLE, _FRESH)) or bool((m := _TO_KIND.fullmatch(x)) and re.search("图", m["kind"])) or bool((m := _TO_TITLE.fullmatch(x)) and not m["which"].strip())


def _is(o: Order, kind: str) -> None:
    if o.kind not in ("", kind):
        raise Cannot(f"一行里又要换成{o.kind}，又要换成{kind}。一行只改一张图，分开写。")
    o.kind = kind


def _known(said: str, x: str) -> str:
    if kind := _new_kind(said):
        return kind
    raise Cannot(f"「{x[:30]}」改不了：{CAN}，或者整张删掉。别的请用户自己在 Office 里改。")


# ---------- as an object ----------

_key = lambda k: re.sub(r"[\s_-]", "", str(k)).lower()
_WHICH = {"改图", "改图表", "修改图表", "更新图表", "编辑图表", "修改", "改", "更新", "编辑", "哪张图", "哪个图", "哪一张", "要改的图", "目标", "原图", "图", "which", "target", "targetchart", "change", "edit", "update", "modify", "changechart", "updatechart", "editchart"}
_AWAY = {"删图", "删除图表", "删图表", "删除", "删", "删掉", "delete", "remove", "deletechart", "removechart"}
_DO = {"action", "op", "operation", "操作", "动作"}


def of_dict(d: dict) -> tuple[str, dict] | None:
    """{"改图": "第 3 页的图", "类型": "折线图"}, {"action": "delete", "page": 5}: how its line begins, and what of it is still to be written; None for a new chart."""
    keys = {_key(k): k for k in d}
    do = str(d[keys[k]]).strip().lower() if (k := next((k for k in _DO if k in keys), None)) else ""
    away = next((k for k in _AWAY if k in keys and d[keys[k]]), None)
    which = away or next((k for k in _WHICH if k in keys and d[keys[k]]), None)
    deletes = bool(away) or _key(do) in _AWAY
    if not which and not deletes and _key(do) not in _WHICH - {"图"}:
        return None
    used = {keys[k] for k in (*_DO & {*keys}, *([which] if which else []), *((away,) if away else ()))}
    said = [str(d[keys[which]])] if which and not isinstance(d[keys[which]], bool) else []
    page = next((k for k in ("page", "slide", "页", "页码", "第几页", "slidenumber", "pagenumber") if k in keys), None)
    if page:
        used.add(keys[page])
        said.insert(0, f"第 {d[keys[page]]} 页" if str(d[keys[page]]).strip().isdigit() else str(d[keys[page]]))
    if not said and "chart" in keys and not isinstance(d[keys["chart"]], (dict, list)):  # {"action": "update", "chart": "第 3 页的图"}
        used.add(keys["chart"])
        said.append(str(d[keys["chart"]]))
    rest: dict[Any, Any] = {k: v for k, v in d.items() if k not in used}
    return ("删图：" if deletes else "改图：") + "，".join(said), {} if deletes else rest
