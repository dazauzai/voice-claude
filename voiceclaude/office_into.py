"""A chart into a Word or PowerPoint file that is there already: the line "图表：柱形图，标题：各店销售额", with the place where it is to stand: "位置：「二、销售情况」后面", "位置：第 3 页". Its
numbers are those of a table in the file, of an Excel file (文件：费用.xlsx), or of a table that comes with the line. All that is there stays as it is, byte for byte: a document gets a
paragraph more, a slide a chart where nothing stands. What cannot be kept so is refused."""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterator
from xml.etree import ElementTree as ET

from . import office, office_charts, office_edit, office_room, office_wish
from .office import _get, _kid, _kids, _name
from .office_add import Parts, lines_of, rels_part
from .office_charts import Chart, Look
from .office_choice import listed, number_of, speaks_of
from .office_make import HEAD, esc, is_table, literal, rels_part as rels_text, table_at
from .office_order import about, order, wants
from .office_wish import KINDS, Cannot, Wish, alike, unit_line, wish

log = logging.getLogger(__name__)

Rows = list[list[str]]
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_said = lambda s, n=16: s if len(s) <= n else s[:n] + "…"


# ---------- what is asked for ----------

_DIGITS = "一二三四五六七八九十百"
_key = lambda k: re.sub(r"[\s_-]", "", str(k)).lower()
_NAMES = {"labels", "label", "categories", "category", "x", "xaxis", "xdata", "xvalues", "names", "name", "类别", "分类", "名称", "标签", "项目", "横轴", "x轴"}  # how others call the lists that a chart is made of
_NUMBERS = {"values", "value", "data", "y", "yaxis", "ydata", "yvalues", "numbers", "数据", "数值", "值", "数", "纵轴", "y轴"}
_SERIES = {"series", "datasets", "dataset", "系列", "数据系列"}
_HEADS = {"headers", "header", "columns", "head", "columnnames", "表头", "列名"}
_A_NUMBER = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?\s*%?")
_YEAR = re.compile(r"(?:19|20)\d\d")
AS_TABLE = "把数写成表格，放在它的「图表：…」那一行上面：第一行写每一列叫什么，下面一行一个，例如 | 店 | 人数 |。"
_text = lambda x: "" if x is None else f"{x:.15g}" if isinstance(x, float) else str(x)


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) or isinstance(x, str) and any(c.isdigit() for c in x) and bool(_A_NUMBER.fullmatch(x.strip()))


def _flat(v: Any) -> bool:
    return isinstance(v, (list, tuple)) and len(v) > 0 and not any(isinstance(x, (dict, list, tuple)) for x in v)


def _all_numbers(v: Any) -> bool:
    return _flat(v) and any(map(_is_number, v)) and all(x in (None, "") or _is_number(x) for x in v)


def _rows_of(v: Any) -> Rows | None:
    """A table, in one of the ways a model writes it down: | 店 | 销售额 |, [["店", "销售额"], ["一店", 120]], [{"店": "一店", "销售额": 120}]."""
    if isinstance(v, str):
        lines = v.replace("\r\n", "\n").split("\n")
        return next((table_at(lines, i)[0] for i in range(len(lines)) if is_table(lines, i)), None)
    if not isinstance(v, (list, tuple)) or len(v) < 2 and not (v and isinstance(v[0], dict)):
        return None
    if all(isinstance(r, dict) and r and _flat([*r.values()]) for r in v):
        head = [*dict.fromkeys(k for r in v for k in r)]
        return [[_text(k) for k in head], *([_text(r.get(k)) for k in head] for r in v)]
    if all(_flat(r) for r in v) and max(map(len, v)) > 1:
        return [[_text(x) for x in r] + [""] * (max(map(len, v)) - len(r)) for r in v]
    return None


def _of(title: str) -> str:
    """What the only column of numbers is called when nobody says it: like the chart. Not 占比: 30, 52 and 8 would be taken for per cents."""
    return title if title and not re.search("占比|比例|比重|百分|率", title) else "数值"


def _in_lists(d: dict, title: str) -> tuple[Rows, set[Any]] | None:
    """The numbers that an entry has in lists: labels and values, a list for each series, {"甲": 12, "乙": 9}; and which of its keys those are. Cannot: numbers that are no table."""
    names: list[Any] | None = None
    series: list[tuple[str, list[Any]]] = []
    used: set[Any] = set()
    for k, v in d.items():
        key, before = _key(k), len(series)
        if key in _NAMES and (its := v if _flat(v) else next((x for x in v.values() if _flat(x)), None) if isinstance(v, dict) else None):
            names = [*its]
            used.add(k)
        elif key in _NUMBERS and _all_numbers(v):
            series.append(("", [*v]))
        elif key in _NUMBERS | _SERIES and isinstance(v, dict) and v:
            if all(map(_is_number, v.values())):
                names = [*v]
                series.append(("", [*v.values()]))
            elif all(map(_all_numbers, v.values())) and not {*map(_key, v)} & (_NAMES | _NUMBERS):
                series += [(str(n), [*x]) for n, x in v.items()]
            elif (its := _in_lists(v, title)) is not None:
                return its[0], {k}
        elif key in _NUMBERS | _SERIES and isinstance(v, (list, tuple)) and v and all(isinstance(x, dict) for x in v):
            some = [(next((str(x) for n, x in one.items() if _key(n) in ("name", "label", "title", "名称", "标题") and not isinstance(x, (dict, list))), ""), next((x for n, x in one.items() if _key(n) in _NUMBERS and isinstance(x, (list, tuple))), None)) for one in v]
            if all(_all_numbers(x) for _, x in some):
                series += [(n, [*x]) for n, x in some]
            elif len(some) == 1 and some[0][1] is not None and (rows := _rows_of(some[0][1])):
                return _headed(rows, some[0][0] or title), {k}
        if len(series) > before:
            used.add(k)
    if not series:
        return None
    if names is None or any(len(x) != len(names) for _, x in series):
        raise Cannot(f"{'只有数，没有说各是谁的' if names is None else f'有 {len(names)} 个名字，数却有 {max(len(x) for _, x in series)} 个，对不上'}。{AS_TABLE}")
    if len(series) > 1 and not all(n for n, _ in series):
        raise Cannot(f"有 {len(series)} 组数，没有写各叫什么。{AS_TABLE}")
    return [["", *(n or _of(title) for n, _ in series)], *([_text(name), *(_text(x[i]) for _, x in series)] for i, name in enumerate(names))], used


def _headed(rows: Rows, title: str, head: Any = None) -> Rows:
    """The table with its names on top: some hand on nothing but [["房租", 30], ["人工", 52]]."""
    if _flat(head) and len(head) == len(rows[0]):
        return rows if rows[0] == [*map(_text, head)] else [[*map(_text, head)], *rows]
    if {*map(_key, rows[0])} <= _NAMES | _NUMBERS and len(rows[0]) == 2:  # {"name": "房租", "value": 30}
        rows = [["", _of(title)] if _key(rows[0][0]) in _NAMES else rows[0], *rows[1:]]
    if not any(_is_number(x) and not (_YEAR.fullmatch(x) and not all(_YEAR.fullmatch(r[c]) for r in rows[1:])) for c, x in enumerate(rows[0]) if c):
        return rows
    if len(rows[0]) != 2 or all(_is_number(r[0]) and not _YEAR.fullmatch(r[0]) for r in rows):
        raise Cannot(f"带来的表格没有列名：第一行「{'、'.join(rows[0][:4])}」是数。{AS_TABLE}")
    return [["", _of(title)], *rows]


def _brought(one: dict) -> tuple[Rows | None, dict]:
    """The table that an entry brings along, however it is written down, and the rest of the entry."""
    one = {k: v["text"] if isinstance(v, dict) and isinstance(v.get("text"), str) else v for k, v in one.items()}  # "title": {"text": …}
    title = next((v for k, v in one.items() if _key(k) in ("标题", "图表标题", "title", "charttitle") and isinstance(v, str)), "")
    kinds = lambda d: any(_key(k) in ("类型", "种类", "图表", "图表类型", "kind", "type", "charttype", "chart") for k in d)
    if not kinds(one):  # it stands with the series
        one |= next(({"type": x["type"]} for k, v in one.items() if _key(k) in _SERIES and isinstance(v, (list, tuple)) for x in v[:1] if isinstance(x, dict) and isinstance(x.get("type"), str)), {})
    if (own := _in_lists(one, title)) is not None:
        return own[0], {k: v for k, v in one.items() if k not in own[1] and not isinstance(v, dict)}  # (options of other tools)
    key = next((k for k, v in one.items() if _rows_of(v)), None)
    if key is None:
        return None, one
    rows, rest = _rows_of(one[key]), {k: v for k, v in one.items() if k != key}
    if not isinstance(one[key], str):
        head = next((k for k, v in rest.items() if _key(k) in _HEADS and _flat(v) and len(v) == len(rows[0])), None)
        rows = _headed(rows, title, rest.pop(head) if head is not None else None)
    return rows, rest


_ITS_OWN = re.compile(r"[，,；;|\s](?:数据)?(?:文件|表格?|工作表|file|sheet|table)\s?[:：=]", re.I)


def _matched(some: list[Rows | list[str]]) -> list[tuple[str, Rows | None]]:
    """The lines, each with its table: the one above it, or the one below it when the first line comes before all tables. some: the tables, and what stands between them, as lists of lines."""
    is_lines = lambda x: isinstance(x[0], str)
    needs_none = lambda line: not wants(line) if about(line) else _ITS_OWN.search(line)
    its: dict[int, Rows] = {}
    if not all(map(is_lines, some)):
        clear = lambda x: (o := [*map(is_lines, x)]) and o[0] != o[-1] and not any(not a and not b for a, b in zip(o, o[1:]))
        needy = next((x for x in ([x for x in some if not is_lines(x) or not all(map(needs_none, x))], some) if clear(x)), None)  # 表：第 1 张 needs none that comes along
        if needy is None:
            raise Cannot("分不清哪张表格是哪张图的。先写一张表格，紧接着写它的那一行「图表：…」，再写下一张。")
        below, now = is_lines(needy[0]), None
        for x in needy[::-1] if below else needy:
            if is_lines(x):
                its[id(x)] = now
            else:
                now = x
    return [y for x in some if is_lines(x) for y in _shared(x, its.get(id(x)))]


def _shared(lines: list[str], rows: Rows | None) -> list[tuple[str, Rows | None]]:
    """The lines under one table: it is for those that draw a new chart or ask for new numbers, and not for one that only wants another title."""
    others = [x for x in lines if about(x) and not order(x).gone and not wants(x)] if rows is not None and len(lines) > 1 and any(map(about, lines)) else []
    if len(others) > 1 and len(others) == len([x for x in lines if not about(x) or not order(x).gone]):
        raise Cannot(f"上面那张表格是给哪张图的，说不清：在「{others[0].strip()}」还是「{others[1].strip()}」里写上「更新数」。")
    return [(x, None if x in others and any(y not in others and (not about(y) or not order(y).gone) for y in lines) else rows) for x in lines]


def asked(charts: Any) -> list[tuple[str, Rows | None]]:
    """The lines 图表：…, each with the table that comes along with it, when there is one."""
    if isinstance(charts, str) and charts.lstrip()[:1] in ("[", "{"):  # a list, handed on as the text of one
        with contextlib.suppress(ValueError, RecursionError):
            charts = json.loads(charts)
    out: list[tuple[str, Rows | None]] = []
    open_: list[Rows | list[str]] = []  # entries of the list that are nothing but a table, or nothing but lines
    for one in charts if isinstance(charts, (list, tuple)) else [charts]:
        if isinstance(one, dict):
            rows, rest = _brought(one)
            some = [x for x in (rows, lines_of(rest)) if x]
        elif isinstance(one, (list, tuple)):
            some = [rows] if (rows := _rows_of(one)) else [x for x in [lines_of([*one])] if x]
        else:
            lines, i = str(one or "").replace("\r\n", "\n").split("\n"), 0
            parts: list[Any] = [[]]
            while i < len(lines):
                if is_table(lines, i):
                    rows, _, i = table_at(lines, i)
                    parts += [rows, []]
                else:
                    parts[-1].append(lines[i])
                    i += 1
            some = [y for k, x in enumerate(parts) if (y := x if k % 2 else lines_of("\n".join(x)))]
        if len(some) > 1:  # it has both: nothing of it belongs to another entry
            out += _matched(open_) + _matched(some)
            open_ = []
        else:
            open_ += some
    return out + _matched(open_)


_QUOTE = r"(?:「[^」]*」|“[^”]*”|『[^』]*』|\"[^\"]*\"|《[^》]*》)"
_PLACE = re.compile(rf"(?:^|[，,；;|。\s])(?:放在|位置|position|anchor|place|location)\s?[:：=]\s?([^，,；;|「“『\"《:：]{{0,16}}{_QUOTE}[^，,；;|]*)", re.I)
_PUT = re.compile(rf"(?:^|[，,；;|。])\s?(?:请?把?图?)(?:放|加|插|画)(?:在|到|入)\s?((?:[^，,；;|「“『\"《:：]{{0,16}}{_QUOTE})?[^，,；;|:：「“『\"《]*)(?=[，,；;|]|$)")  # without a colon
_SOMEWHERE = re.compile(rf"{_QUOTE}|第\s*[\d{_DIGITS}]{{1,4}}\s*(?:页|张|章|节|部分|段)|文末|文尾|开头|末尾|最后|结尾|封面|[前后上下左右旁](?:面|边|方|侧)")
_PIECE = re.compile(rf"\s*[，,；;|]\s*((?:{_QUOTE}|[^，,；;|:：「“『\"《]){{1,80}})(?=[，,；;|]|$)")
_OF = re.compile(rf"(?:^|(?<=[，,；;|\s]))(?:用|取自?|根据|按照?|来自)\s?(第\s*[\d{_DIGITS}]{{1,3}}\s*[张个]\s*表格?|表\s?[\d{_DIGITS}]{{1,3}}(?:[-.–—]\d{{1,3}})*)(?:的?数据?)?(?:来?画)?(?=[，,；;|]|$)")


def placed(line: str) -> tuple[str, str, list[str]]:
    """The line without its place; the place, when that quotes something (the words of a paragraph may have in them whatever parts one option from the next) or has no colon; what stands behind it and says nothing."""
    line, lost = _OF.sub(r"表：\1", line), []
    m = _PLACE.search(line)
    if m is None and not re.search(r"(?:放在|位置|position|anchor|place|location)\s?[:：=]", line, re.I):
        m = next((m for m in _PUT.finditer(line) if _SOMEWHERE.search(m[1])), None)
    if m is None:
        return line, "", lost
    place, end = m[1].strip(), m.end()
    while (more := _PIECE.match(line, end)) and not re.fullmatch(rf"{office_wish._FLAGS}|{office_wish._TREND.pattern}", more[1].strip(), re.I) and not re.match("只[画要看]", more[1]):
        if _SOMEWHERE.search(more[1]):
            place += "，" + more[1].strip()
        else:
            lost.append(more[1].strip())
        end = more.end()
    return line[:m.start()] + line[end:], place, lost


# ---------- its numbers ----------

_REMARK = re.compile(r"[^:：（(]{1,12}[:：].*|(?:19|20)\d\d\s*(?:年.*|[-/.]\d{1,2}.*)?")  # 填报单位：总公司, 2024年6月
_TIME = re.compile(r"(?:19|20)\d\d\s*(?:年度?|财年)?(?:\s*\d{1,2}\s*月)?|\d{1,2}\s*月份?|第?[一二三四1-4]\s*季度?|Q[1-4]", re.I)
_COUNT = {office.chinese_number(i): str(i) for i in range(1, 200)}
_digits = lambda s: re.sub(rf"[{_DIGITS}]+", lambda m: _COUNT.get(m[0], m[0]), s)  # 表二 is 表 2


def _is_over(first: list[str], second: list[str]) -> bool:
    """Is the first row a title with 单位：万元 or a date in its last cells, and no names over those of the second one?"""
    more = [x for x in first[1:] if x]
    return (not all(first) and second[0] not in ("", first[0]) and all(_REMARK.fullmatch(x) for x in more) and bool(more) and (len(more) == 1 and bool(first[0]) or all(re.search("[:：]", x) for x in more))
            and all(number_of(x) is None or _TIME.fullmatch(x.strip()) for x in second))


def one_head(rows: Rows) -> tuple[Rows, str, str]:
    """A table as it is read, with one row of names on top; its title, when that stands in a row of its own; 万元, when that says 单位：万元."""
    rows, title, unit = [r for r in rows if any(x.strip() for x in r)], "", ""
    while len(rows) > 2 and len(rows[0]) > 1 and (rows[0][0] and not any(rows[0][1:]) or _is_over(*rows[:2])):
        unit = unit or next(filter(None, map(unit_line, rows[0])), "")
        title, rows = title or ("" if _REMARK.fullmatch(rows[0][0]) else rows[0][0]), rows[1:]
    if m := re.search(r"[（(]?\s*单位\s*[:：]\s*[^（()）]{1,8}[)）]?\s*$", title):  # 各店销售额（单位：万元）
        title, unit = (title[:m.start()].strip(), its) if (its := unit_line(m[0])) else (title, unit)
    names = lambda r: all(number_of(x) is None or not (rows[0][0] and rows[1][0]) and _TIME.fullmatch(x.strip()) for x in r)
    if len(rows) > 2 and rows[0] and any(not a and b for a, b in zip(rows[0][1:], rows[1][1:])) and names(rows[1]):  # 一月 over 销售额 and 成本
        out, over = [], ""
        for i, (a, b) in enumerate(zip(rows[0], rows[1])):
            over = a or (over if i else "")
            out.append(" ".join(dict.fromkeys(x for x in (over if b or a else "", b) if x)))
        rows = [out, *rows[2:]]
    return rows, title, unit


@dataclass
class Table:
    """A table of the file."""
    rows: Rows
    name: str  # what it is called there, by the line above it or its heading
    unit: str = ""  # 万元, when 单位：万元 stands above it
    at: int = 0  # which block, or which slide
    head: str = ""  # the heading of its section, the title of its slide
    number: str = ""  # 2-1, of 表 2-1 各店销售额
    page: str = ""  # 第 3 页

    def said(self) -> str:
        where = f"在{self.page}" if self.page else f"「{_said(self.name, 20)}」" if self.name else f"在「{_said(self.head, 20)}」下面" if self.head else ""
        return f"{where}（{listed([x for x in self.rows[0] if x], 5)}）"


_ANY = {"情况", "占比", "对比", "比较", "分析", "统计", "数据", "汇总", "总体", "明细", "一览", "变化", "走势", "趋势", "各个", "本月", "今年"}  # words that say nothing of what a table is about


def meant(some: list[Table], w: Wish, line: str, near: list[Table], where: str) -> Table:
    """The table that the line means: the one that it names, the only one that has what it names, the only one at the place where the chart is to stand, the only one."""
    count = lambda t: sum(number_of(x) is not None for r in t.rows[1:] for x in r)
    if w.sheet:
        said = re.sub(r"[\s「」“”\"]", "", w.sheet)
        numbered = lambda n: [t for t in some if t.number and _digits(t.number) == _digits(n)]
        if m := re.fullmatch(r"(表格?|第)?([\dA-Z一二三四五六七八九十]{1,3}(?:[-.–—]\d+)*)[张个]?(?:表格?)?", said) or re.match(r"(第)([\d一二三四五六七八九十]{1,3})[张个](?:表格?)?", said):
            its = numbered(m[2]) if (m[1] or "")[:1] == "表" and any(t.number for t in some) else [t for i, t in enumerate(some, 1) if _digits(m[2]) == str(i)]
        elif (m := _NAMED.match(w.sheet.strip())) and numbered(m[1]):  # 表 2 各店面积
            its = numbered(m[1])
        elif (m := re.fullmatch(rf"第?([\d{_DIGITS}]{{1,4}})页(?:[上里中]面?)?的?(?:那?一?[张个])?(?:表格?)?", said)) and any(t.page for t in some):
            its = [t for t in some if _digits(m[1]) == str(t.at + 1)]
        else:
            its = [t for t in some if alike(said, t.name)] or [t for t in some if alike(said, t.head)] or [t for t in some if any(alike(said, x) for x in t.rows[0])]
        if len(its) != 1:
            raise Cannot(f"{'有好几张' if its else '没有叫'}「{w.sheet}」的表格。{where}有：{_all(some)}。写「表：第 1 张」这样也行。")
        return its[0]
    its = [t for t in some if len(t.rows) > 1 and count(t)]
    if not its:
        raise Cannot(f"{where}没有带数的表格，没有数可以画。把数写成表格，和「图表：…」一起放在 charts 里；数在 Excel 里的，写「文件：费用.xlsx，表：六月」。")
    about = lambda name: bool(w.title and name) and (alike(name, w.title) or alike(w.title, name))
    pairs = lambda s: {s[i:i + 2] for i in range(len(s) - 1)} - _ANY
    score = [2 * speaks_of(line, t.rows) + (4 * about(t.name) or 3 * about(t.head)) + bool(pairs(w.title) & (pairs(t.name) | pairs(t.head))) for t in its]
    best = [t for t, n in zip(its, score) if n == max(score)]
    here = [(t, n) for t, n in zip(its, score) if any(t is x for x in near)]
    if len(here) == 1 and here[0][1] and not any(about(t.name) for t in its):  # the one table at the place where it is to stand, and there is something in the line that speaks for it
        return here[0][0]
    close = [t for t in best if any(t is x for x in near)]
    if len(best) > 1 and len(close) != 1:
        raise Cannot(f"{where}有 {len(its)} 张表格，不知道画哪一张：{_all(some)}。在「图表：…」后面写清楚，例如「，表：第 {next(i for i, t in enumerate(some, 1) if t is best[0])} 张」。")
    return best[0] if len(best) == 1 else close[0]


def _all(some: list[Table]) -> str:
    return "；".join(f"第 {i} 张{t.said()}" for i, t in enumerate(some[:12], 1)) + (f"；还有 {len(some) - 12} 张" if len(some) > 12 else "")


_SAID = re.compile(r"(?:(?:^|[，,、；;])\s*[^\s\d，,、；;:：]{1,12}\s?[:：]?\s?(?!(?:19|20)\d\d(?!\d))[-+]?\d[\d,.]{0,20}\s*(?:%|[\u4e00-\u9fff]{1,2})?(?=[，,、；;]|$)){2,}")  # 甲店 7，乙店 9


class _File(Parts):
    """What both kinds have in common."""
    ext = main = ""
    tables: list[Table]

    def __init__(self, data: bytes, copy: office_charts.Copy):
        self.z = office_edit._opened(data, (self.ext,))[0]
        self.pack = office._Pack(self.z)
        if b"purl.oclc.org/ooxml" in self.z.read(self.pack.main)[:4000]:
            raise office.Unreadable(f"是「严格 Open XML」格式，加不了图表。请用户在 {self.main} 里另存为普通的 .{self.ext}")
        self.counted()
        self.copy, self.folder = copy, self.pack.main.rpartition("/")[0]
        self.out: dict[str, str | bytes] = {}
        self.types: list[tuple[str, str]] = []
        self.of_table = False  # one of the charts is of a table in the file
        self.theme = any(kind == "theme" and part in self.pack.names for kind, part in self.pack.rels(self.pack.main).values())

    def chart(self, line: str, w: Wish, rows: Rows | None, tables: list[Table], near: list[Table], where: str) -> tuple[Chart, bytes, Table | None]:
        """The chart, its workbook, and the table in the file that it is of."""
        t = None
        if w.file and not (w.remark and (rows or tables)):
            chart, book = self.copy(w)
        else:
            w.by_its_table()
            w.lost += [f"区域：{w.area}"] * bool(w.area)
            if rows and w.sheet:  # 表：…: one of the file, when there is such a one
                with contextlib.suppress(Cannot):
                    t = meant(tables, w, line, near, where)
            if rows is None and (m := _SAID.search("，".join([w.title, *w.lost]))):
                raise Cannot(f"「{m[0].strip('，, ')}」是数，写在这一行里画不了。{AS_TABLE}")
            if rows and t is None:
                rows, title, unit = one_head(rows)
                w.near = unit or w.near
            else:
                t = t or meant(tables, w, line, near, where)
                rows, title, w.near, self.of_table = literal(t.rows), t.name, t.unit, True
            chart, book = office_charts.alone(rows, w, title)
            if t is not None and len(tables) > 1:
                chart.notes.insert(0, f"数取自第 \0{t.at}\0 页的表格" if t.page else f"数取自第 {next(i for i, x in enumerate(tables, 1) if x is t)} 张表格{f'「{_said(t.name, 20)}」' if t.name else ''}")
        chart.notes = [x.replace("能写的有 标题、", "能写的有 标题、位置、表、") for x in chart.notes]
        if w.table is not None:
            chart.notes.append("只加了图：往已有的文件里还加不了表格" if w.table and t is None else "" if w.table else "原来的表格没有动")
        chart.notes = [x for x in chart.notes if x]
        return chart, book, t

    def numbered(self, text: str) -> Table:
        """The second table: 2, 二."""
        if t := next((t for i, t in enumerate(self.tables, 1) if text in (str(i), office.chinese_number(i))), None):
            return t
        raise Cannot(f"没有第 {text} 张表格：文件里{f'一共 {len(self.tables)} 张' if self.tables else '一张也没有'}。")

    def put(self, part: str, chart: Chart, look: Look, book: bytes, boxed: bool = False) -> str:
        """The parts of a chart, and the id of its relation to the part that shows it."""
        name = self.free(self.folder + "/charts/chart{}.xml")
        held = self.free(self.folder + "/embeddings/Microsoft_Excel_Worksheet{}.xlsx")
        rid, self.out[rels_part(name)] = self.related(name, "package", held)
        self.out[name], self.out[held] = office_charts.xml(chart, look, boxed, book=rid), book
        self.types.append((name, office_charts.TYPE))
        if self.known_types.get("xlsx") != office_charts.BOOK_TYPE:
            self.types.append((held, office_charts.BOOK_TYPE))
        own = self.pack.real(rels_part(part))
        rid, self.out[own] = self.related(part, "chart", name, self.out.get(own))
        return rid

    def written(self) -> dict[str, str | bytes]:
        self.out["[Content_Types].xml"] = self.typed(self.types, self.out)
        for x in self.out.values():
            if isinstance(x, str):
                ET.fromstring(x)
        return self.out


def _paired(root: ET.Element, xml: str) -> dict[int, office_edit._Node]:
    """Where in the text each element stands, by its id()."""
    def all_of(n: office_edit._Node) -> Iterator[office_edit._Node]:
        for k in n.kids:
            yield k
            yield from all_of(k)
    nodes, its = [*all_of(office_edit._tree(xml))], [*root.iter()]
    if len(nodes) != len(its) or any(_name(e) != n.name for e, n in zip(its, nodes)):
        raise office.Unreadable("文件坏了，改不了")
    return dict(zip(map(id, its), nodes))


# ---------- a document ----------

@dataclass
class _Block:
    """A paragraph or a table of a document."""
    node: office_edit._Node
    text: str  # as it is read; of a table all its words
    rank: int | None = None  # of a heading: 0 for the title of it all, 1 …; from 11 on it only looks like one
    rows: Rows | None = None
    empty: bool = False
    index: bool = False  # a line of the table of contents


class _Reader(office._Docx):
    """The words and numbers as they stand there: without the marks that are for the model, [批注1] and [图], and in a cell also without ### and the numbers of a list."""
    in_table = False

    def picture(self, words: str, charts: bool) -> str:
        return ""

    def note(self, what: str, text: str, who: str = "") -> str:
        return ""

    def paragraph(self, p: ET.Element) -> str:
        line = super().paragraph(p)  # (it counts the lists)
        return self.inline(p).strip("\n") if self.in_table and line.lstrip()[:1] in "#-0123456789（(第一二三四五六七八九十" else line

    def rows(self, table: ET.Element) -> Rows:
        before, self.in_table = self.in_table, True
        try:
            return super().rows(table)
        finally:
            self.in_table = before


_RANKS = [(11 + i, re.compile(x)) for i, x in enumerate((rf"第[{_DIGITS}\d]{{1,4}}(?:[章篇]|部分)", rf"第[{_DIGITS}\d]{{1,4}}节", rf"[{_DIGITS}]{{1,3}}[、.．]", rf"[（(][{_DIGITS}]{{1,3}}[)）]"))]
_COUNTED = re.compile(r"\d{1,2}(?:[、.．)）]|(?:\.\d{1,2})+)|[（(]\d{1,2}[)）]")
_CAPTION = re.compile(r"(?:续?表|图)\s*[\dA-Z一二三四五六七八九十]")
_NAMED = re.compile(r"^续?表\s*([\dA-Z一二三四五六七八九十]+(?:[-.–—]\d+)*)\s*[:：、.．]?\s*")
_number = lambda s: int(x) if (x := _digits(m[0] if (m := re.search(rf"[{_DIGITS}]{{1,4}}|\d{{1,3}}", s)) else "")).isdigit() else 0
_NUMBER = re.compile(rf"第?\s*([{_DIGITS}]{{1,3}}|\d{{1,2}})\s*(?:[章节篇、.．\s]|部分|$)")
_BELOW = re.compile(r"[（(]?\s*(?:注|备注|说明|数据来源|资料来源|来源)\s*[\d一二三四五①②③④⑤]{0,2}\s*[:：]")  # what still belongs to the table above it
_norm = lambda s: re.sub(r"[\s#*_`「」『』“”\"'‘’《》:：，,。.、;；!！?？（）()\[\]【】—–\-…|]", "", s).lower()
_QUOTED = re.compile(r"「([^」]+)」|“([^”]+)”|『([^』]+)』|\"([^\"]+)\"|《([^》]+)》")
_ALL = r"(?:整?[个份篇]?(?:文档|报告|文件|全文|正文|文章|word|ppt|幻灯片|演示文稿)\s*的?)?\s*"
_END = re.compile(_ALL + r"(?:最后面?|末尾|结尾|文末|文尾|最下面|尾部|后面)处?", re.I)
_TITLE = re.compile(_ALL + r"(?:大|总|主|报告)?标题的?(?:正?下面?|下方|后面?|之后)处?", re.I)
_START = re.compile(_ALL + r"(?:开头|最前面?|最上面|开始|文首|顶部)处?", re.I)
_TABLE = re.compile(r"(?:(?:这|那|该|原来?的?|它的?|数据|对应的?)*[张个]?(?:表格?|数据)的?)?(?:正|紧接着)?(?:(下面?|下方|下边|后面?|后边|之后|旁边|右[边侧面])|(上面|上方|上边|前面?|前边|之前))")
_AT_IT = r"(?:这|那|本|该|一|个|小?节|章|段落?|段话|部分|句话?|小?标题|表格?|张|图|的|话|行|正|紧接着|紧挨着|处){0,6}"
_SIDE = re.compile(rf"[\s，,]*{_AT_IT}\s*(?:(最前面|最上面|开头|开始处?|顶部)|(前面?|前边|前方|上面|上边|上方|之前|以前|之上)|(最?后面?|后边|后方|末尾|结尾|结束处?|之后|以后|最末尾?)|(下面?|下边|下方|底下|之下|里面?|之内|中间?|旁边))?"
                   r"(?:的|那)?(?:空白)?(?:位置|地方|处|那里)?\s*(?:单独|另起)?(?:一[段行])?(?:插入?|加入?|添加|放|新增)?(?:进去|一?[张个]?图表?)?\s*[。.！!，,]*\s*")
_TAIL = re.compile(_AT_IT + r"\s*(?:最?前面|前边|前方|上面|上边|上方|之前|以前|之上|最?后面?|后边|后方|末尾|结尾|之后|以后|下面|下边|下方|底下|之下|里面?|旁边|开头|前|下|中间?)(?:的?(?:位置|地方|处))?\s*[。.！!]*\s*$")
_BESIDE = {"before": "前", "above": "前", "after": "后", "behind": "后", "following": "后", "below": "", "under": "", "in": "", "at": "", "紧接着": "", "紧接": "", "紧跟": ""}
_REF = re.compile(rf"(?P<quote>「[^」]+」|“[^”]+”|『[^』]+』|\"[^\"]+\"|《[^》]+》|‘[^’]+’|'[^']+')|第\s*(?P<n>[{_DIGITS}]{{1,4}}|\d{{1,3}})\s*(?P<what>[张个]\s*(?:表格?|数据表?)|个?自然段|段落?话?|个?小?节|章|篇|个?部分|个?标题|大?点|项)"
                  rf"|(?P<last>最后(?:面的?)?一)\s*(?P<whats>[张个]\s*(?:表格?|数据表?)|个?自然段|段落?话?|个?小?节|章|篇|个?部分|个?标题)|(?P<name>(?:续?表|图)\s*(?:[\dA-Z]{{1,3}}|[一二三四五六七八九十]{{1,3}})(?:[-.–—]\d{{1,3}})*)(?![\w\u4e00-\u9fff]*(?:情况|店))")


def _side(s: str) -> str | None:
    """前, 后, 头, "" for 下面 and for nothing at all; None: that is something else."""
    if s.strip().lower() in _BESIDE:
        return _BESIDE[s.strip().lower()]
    m = _SIDE.fullmatch(" ".join(s.split()))
    return None if m is None else "头" if m[1] else "前" if m[2] else "后" if m[3] else ""


def _plain(place: str) -> str:
    """Without the marks around all of it, and without 放在."""
    said = re.sub(r"[。.！!\s]+$", "", re.sub(r"^\s*(?:请?(?:放|插入?|加)?(?:在|到|于)|从)\s*", "", place.strip()))
    if (m := re.fullmatch(r"[\"“'‘](.+)[\"”'’]", said)) and (_QUOTED.search(m[1]) or re.search(rf"^第\s*[\d{_DIGITS}]{{1,4}}\s*[页张]|(?:文末|开头|末尾|最后|[前后下上]面)$", m[1])) and not re.search("[\"“”]", m[1]):
        return _plain(m[1])  # "文末"
    return said


class _Document(_File):
    ext, main = "docx", "Word"

    def __init__(self, data: bytes, copy: office_charts.Copy, track: bool = False):
        super().__init__(data, copy)
        for s in self.pack.related(self.pack.main, "settings"):
            lock = _kid(s, "documentProtection")
            if _get(lock, "enforcement") in ("1", "true", "on") and _get(lock, "edit", "none") not in ("none", "trackedChanges"):
                raise office.Unreadable("设了「限制编辑」，加不了图表。请用户先在 Word 里停止保护")
            if any(k.rpartition("}")[2] in ("hash", "hashValue") for x in _kids(s, "writeProtection") for k in x.attrib):
                raise office.Unreadable("设了修改密码，加不了图表。请用户先在 Word 里去掉")
            track = track or _get(lock, "enforcement") in ("1", "true", "on") and _get(lock, "edit") == "trackedChanges"  # nothing else is allowed in it
        self.part, self.track = self.pack.main, track
        self.xml = self.text(self.part)
        d = self.reader = _Reader(self.pack)
        body = _kid(d.root, "body")
        if body is None:
            raise office.Unreadable("文件坏了，改不了")
        self.node = _paired(d.root, self.xml)
        self.body = self.node[id(body)]
        self.blocks = [self._block(e) for e in _blocks(body)]
        real = [b for b in self.blocks if b.rank is not None and b.rank < 11]
        if len(real) > 1:
            self._by_hand(real)
        self.open, now = [], 0  # behind each block: how many fields are not at their end yet
        for e in _blocks(body):
            for c in (x for x in e.iter() if _name(x) == "fldChar"):
                now = max(0, now + {"begin": 1, "end": -1}.get(_get(c, "fldCharType"), 0))
            self.open.append(now)
        tables = {i for i, b in enumerate(self.blocks) if b.rows}
        over = [(self._next(i, -1), self._next(i, 1)) for i, b in enumerate(self.blocks) if b.rows is None and _NAMED.match(b.text)]
        self.under = sum(a in tables and b not in tables for a, b in over) > sum(a not in tables and b in tables for a, b in over)  # do the names of the tables stand below them here?
        if (first := next((b for b in self.blocks if not b.empty), None)) is not None and first.rank == 1 and sum(b.rank == 1 for b in real) == 1 and len(real) > 1:
            first.rank = 0  # the only one of its level, and it begins the document
        self.tables = [self._table(i) for i, b in enumerate(self.blocks) if b.rows]
        self.sections = [n for n in self._all("sectPr") if n.up.name != "sectPrChange"]
        self.edits: list[tuple[int, int, str]] = []
        self.ends: dict[int, tuple[bool, str]] = {}  # what ends a page or a section, and goes to the last chart at this place: is it of the section?
        numbers = [int(x) for part in self.pack.names if part.startswith(self.folder + "/") and part.endswith(".xml") and part.count("/") == 1
                   for x in re.findall(r"<(?:[\w.-]+:)?docPr\b[^>]*?\sid\s*=\s*[\"'](\d{1,10})[\"']", self.text(part) if part == self.part else self.z.read(part).decode("utf-8", "replace"))]
        self.taken = {*numbers}
        self.next_mark = max((int(x) for x in re.findall(r"<(?:[\w.-]+:)?(?:ins|del|moveFrom|moveTo|comment\w*|bookmark\w*|\w+Change|\w+Range(?:Start|End))\b[^>]*?:id\s*=\s*[\"'](\d{1,9})[\"']", self.xml)), default=0)

    def _next(self, i: int, step: int) -> int | None:
        """The block after (1) or before (-1) this one in which there is something."""
        return next((k for k in range(i + step, len(self.blocks) if step > 0 else -1, step) if not self.blocks[k].empty), None)

    def _by_hand(self, real: list[_Block]) -> None:
        """In a document with headings a line that only looks like one is text, unless it has the number that is missing between them: 二、 between 一、 and 三、."""
        said = lambda b: next(((n, x) for n, words in _RANKS if words.match(b.text) and (x := _number(b.text))), (0, 0))
        level = {said(b)[0]: b.rank for b in reversed(real) if said(b)[0]}
        its, follows, then = [b for b in self.blocks if b.rank is not None], [], {}
        for b in reversed(its):
            what, n = said(b)
            follows.append(then.get(what))
            then[what] = n
        last: dict[int, int] = {}
        for b, after in zip(its, reversed(follows)):
            what, n = said(b)
            if b.rank > 10:
                b.rank = level[what] if what in level and n == last.get(what, 0) + 1 and after in (None, 1, n + 1) and not b.index else None
            if b.rank is not None and what:
                last = {k: v for k, v in last.items() if k <= what} | {what: n}

    def _all(self, name: str) -> Iterator[office_edit._Node]:
        return iter(sorted((n for n in self.node.values() if n.name == name), key=lambda n: n.start))

    def _block(self, e: ET.Element) -> _Block:
        d, node = self.reader, self.node[id(e)]
        if _name(e) == "tbl":
            rows = d.rows(e)
            return _Block(node, " ".join(x for r in rows for x in r if x), rows=rows)
        level = d.level(e)
        text = d.paragraph(e)
        text = re.sub(r"^#{1,6} ", "", text) if level else text
        style = _get(_kid(d.styles.get(_get(_kid(e, "pPr", "pStyle"), "val")), "name"), "val").lower()
        text = text.strip()
        shows = text or any(_name(x) in ("drawing", "pict", "object", "oMath") for x in e.iter())
        rank = (0 if style == "title" else level) if level and text else None
        if rank is None and text and len(text) <= 40 and text[-1] not in "。；;，,：:！!？?" and not _CAPTION.match(text):
            bold = all(_kid(r, "rPr", "b") is not None and _get(_kid(r, "rPr", "b"), "val", "1") not in ("0", "false", "off") for r in e.iter() if _name(r) == "r" and any(_name(t) == "t" and t.text for t in r))
            rank = next((n for n, words in _RANKS if words.match(text)), None) or (15 if _COUNTED.match(text) else 16) * bold or None
        return _Block(node, text, rank, empty=not shows, index=style.startswith("toc") or "目录" in style)

    def _table(self, i: int) -> Table:
        """The table of this block, with what it is called: office_charts._called, for a document that is there."""
        marks: dict[int, tuple[str, Any]] = {}
        for k, j in enumerate(j for j in range(i, -1, -1) if j == i or not self.blocks[j].empty):
            b = self.blocks[j]
            marks[-k] = ("table", b.rows) if b.rows else ("head", literal([[b.text]])[0][0]) if b.rank is not None else ("words", literal([b.text.split("\n")])[0])
            if k == 3:
                break
        rows, title, its = one_head(self.blocks[i].rows)
        name, unit = office_charts._called(marks, 0)
        head = next((self.blocks[k].text for k in range(i, -1, -1) if self.blocks[k].rank), "")
        its_name = next((self.blocks[k].text for k in ((self._next(i, 1),) if self.under else range(self.above(i), i)) if k is not None and self.blocks[k].rows is None and _NAMED.match(self.blocks[k].text)), "")
        if self.under:
            name = _NAMED.sub("", its_name, 1).strip() or ("" if (k := self._next(i, -1)) is not None and _NAMED.match(self.blocks[k].text) else name)
        return Table(rows, _NAMED.sub("", title, 1) or name, unit or its, i, head, m[1] if (m := _NAMED.match(its_name)) else "")

    # ---------- where it goes ----------

    def heads(self) -> str:
        """The headings, for a model that has to name one."""
        some = [f"「{_said(b.text, 24)}」" for b in self.blocks if b.rank is not None and not b.index]
        return f"这份文件里有这些标题：{listed(some, 12)}。" if some else ""

    def find(self, what: str, among: range | None = None) -> int:
        """The block with these words: a heading rather than a paragraph, and one that says just that rather than one that has it among others."""
        what = office_edit._NOTES.sub("", what)
        want = _norm(re.split(r"…|\.{3}", what)[0] or what)
        there = [(i, b) for i, b in enumerate(self.blocks) if b.text and not b.index and (among is None or i in among)]
        bare = lambda b: (_norm(b.text), _norm(office_edit._MARKS.sub("", b.text, 1)))
        for fits in (lambda b: want in bare(b), lambda b: want in _norm(b.text)) if want else ():
            some = [i for i, b in there if fits(b)]
            for its in ([i for i in some if self.blocks[i].rank is not None], [i for i in some if not self.blocks[i].rows], some):
                if len(its) == 1:
                    return its[0]
            if some:
                raise Cannot(f"「{_said(what, 24)}」在文件里有 {len(some)} 处，不知道放在哪一处。写那一处的一句话，多带几个字。")
        raise Cannot(f"文件里没有「{_said(what, 24)}」。{self.heads()}写「位置：「标题或者那段话里的几个字」后面」。")

    def nth(self, said: str, what: str = "", among: range | None = None) -> int | None:
        """第二节: the heading that begins like this, else the one that has this number, else the second of the highest that there are several of."""
        n = _number(said)
        heads = [(i, b.rank) for i, b in enumerate(self.blocks) if b.rank and not b.index and (among is None or i in among)]
        if what in ("章", "节", "篇", "部分") and (its := [i for i, _ in heads if (m := re.match(rf"第\s*([\d{_DIGITS}]{{1,4}})\s*{what}", self.blocks[i].text)) and _number(m[1]) == n]):
            if len(its) > 1:
                raise Cannot(f"有 {len(its)} 个第 {n} {what}，不知道放在哪一个里。连同它上面的标题一起写：「第一章」的「第二节」后面。{self.heads()}")
            return its[0]
        if what and any(re.match(rf"第\s*[\d{_DIGITS}]{{1,4}}\s*{what}", self.blocks[i].text) for i, _ in heads):  # there are some that are called so, this one is not among them
            return None
        its = [(i, r) for i, r in heads if (m := _NUMBER.match(self.blocks[i].text)) and m[1] in (str(n), office.chinese_number(n))]
        its = [i for i, r in its if r == min(r for _, r in its)]
        if len(its) == 1:
            return its[0]
        count = collections.Counter(r for _, r in heads)
        level = next((r for r in sorted(count) if count[r] > 1), None)
        its = [i for i, r in heads if r == level]
        return its[n - 1] if not any(_NUMBER.match(self.blocks[i].text) for i in its) and 0 < n <= len(its) else None

    def last(self, i: int, stop: int) -> int:
        """The last of the blocks from i on, before stop, in which there is something."""
        return next((k for k in range(stop - 1, i, -1) if not self.blocks[k].empty), i)

    def below(self, i: int) -> int:
        """The table of this block with what stands under it: its name, where that is the way here, 注：…, 数据来源：…"""
        named = not self.under
        while (k := self._next(i, 1)) is not None and self.blocks[k].rows is None and (_BELOW.match(self.blocks[k].text) or not named and _NAMED.match(self.blocks[k].text)):
            i, named = k, named or bool(_NAMED.match(self.blocks[k].text))
        return i

    def above(self, i: int) -> int:
        """The table of this block with what is written over it: 表 1 各店销售额, 单位：万元."""
        while i and self.blocks[i - 1].rows is None and (_NAMED.match(self.blocks[i - 1].text) and not self.under or unit_line(self.blocks[i - 1].text)):
            i -= 1
        return i

    def spot(self, place: str) -> tuple[int, bool, str, range]:
        """(the block; before it, not after; in words; the blocks of the section that it is in)"""
        said, its = _plain(place), range(len(self.blocks))
        if not self.blocks:
            return -1, False, "", its
        if _END.fullmatch(said):
            return self.last(0, len(self.blocks)), False, "在文件的最后", its
        if (at_title := bool(_TITLE.fullmatch(said))) or _START.fullmatch(said):
            top = self.title()
            if top is None and at_title:
                raise Cannot(f"没看出哪一行是这份文件的标题。写「位置：「那一行的几个字」后面」，或者「位置：开头」。{self.heads()}")
            first = top if top is not None else self.last(-1, next((k for k, b in enumerate(self.blocks) if not b.empty), 0) + 1)
            return first, top is None, f"在标题「{_said(self.blocks[top].text)}」下面" if at_title else "在文件的开头", its
        if re.search(rf"第\s*[\d{_DIGITS}]{{1,4}}\s*页", _QUOTED.sub("", said)):
            raise Cannot(f"Word 文件里没有页码：哪段在第几页，要打开时才排。写「位置：「标题或者那段话里的几个字」后面」。{self.heads()}")
        i, side = self.named(said)
        b, before, behind = self.blocks[i], side == "前", side == "后"
        if b.rank is None:
            if b.rows is None and _NAMED.match(b.text) and not before and not self.under:  # the name of a table, above it
                k = next((k for k in range(i + 1, len(self.blocks)) if not self.blocks[k].empty and not unit_line(self.blocks[k].text)), i)
                i = k if self.blocks[k].rows else i
            table = self.blocks[i].rows is not None
            words = f"在表格「{_said(self._table(i).name or b.text)}」" if table else f"在「{_said(b.text)}」"
            if not table and before and re.match(r"图\s*[\d一二三四五六七八九十]", b.text) and (k := self._next(i, -1)) is not None and not self.blocks[k].text:  # the name of a picture, below it
                i = k
            if not table and _norm(b.text) in ("目录", "目次", "contents"):
                i = max(i, next((k - 1 for k in range(i + 1, len(self.blocks)) if not self.blocks[k].index and not self.blocks[k].empty), i))
            i = self.above(i) if table and before else self.below(i) if table else i
            return i, before, words + ("上下" if table else "前后")[not before] + "面", self.around(i)
        its = self.section(i)
        if before:
            return i, True, f"在「{_said(b.text)}」前面", its
        stop = its.stop if behind else next((k for k in its[1:] if self.blocks[k].rank is not None), its.stop)
        k = i if side == "头" else self.last(i, stop)
        return k, False, f"在「{_said(b.text)}」" + ("下面" if k == i else "这一节的最后" if stop == its.stop else "下面、它的第一个小标题前面"), its

    def title(self) -> int | None:
        """The line that says what the whole document is: with a style, or a short one in the middle before all else."""
        some = [i for i, b in enumerate(self.blocks) if not b.empty][:6]
        if (i := next((i for i in some if self.blocks[i].rank == 0), None)) is not None:
            return i
        centred = lambda i: (n := self.blocks[i].node.kid("pPr", "jc")) is not None and office_edit._attr(self.xml, n, "val") == "center"
        short = [i for i in some[:4] if self.blocks[i].rows is None and 4 <= len(self.blocks[i].text) <= 60 and self.blocks[i].text[-1] not in "。；;，,：:" and not _NAMED.match(self.blocks[i].text)]
        counted = lambda b: any(words.match(b.text) for _, words in _RANKS)
        ranked = [i for i in some[:3] if self.blocks[i].rank is not None and not counted(self.blocks[i]) and (
            i == some[0] or all(counted(b) for k, b in enumerate(self.blocks) if k != i and b.rank == self.blocks[i].rank))]  # (内部资料 stands over it)
        return next((i for i in short if centred(i)), None) if not ranked else ranked[0]

    def section(self, i: int) -> range:
        """What belongs to this heading, with all that is below it."""
        return range(i, next((k for k in range(i + 1, len(self.blocks)) if self.blocks[k].rank is not None and self.blocks[k].rank <= self.blocks[i].rank), len(self.blocks)))

    def named(self, said: str) -> tuple[int, str]:
        """Which block a place names, and where at it: 前, 后, 头 (right below a heading), or nothing. All of its words have to make sense: those that do not would be passed over, and the chart stand somewhere else."""
        puzzled = Cannot(f"没看懂「{_said(said, 40)}」是哪里。写「位置：「标题或者那段话里的几个字」后面」，或者前面、下面。{self.heads()}")
        refs, among, at = [*_REF.finditer(said)], range(len(self.blocks)), None
        lead, _, first = said[:refs[0].start()].rpartition("在") if refs else ("", "", "")
        if not refs or lead.strip():
            first = said[:refs[0].start()] if refs else said
        side = _BESIDE.get(first.strip().lower(), "") if refs else ""
        for k, m in enumerate(refs):
            gap = said[refs[k - 1].end():m.start()] if k else "" if side else first
            if k == 0 and gap.strip():  # 二、费用情况里的第 1 张表格: the first part of it is not quoted
                if not (w := re.fullmatch(r"\s*(.+?)\s*(?:(?:里|中|下|之中|里面|下面)的?|的)?[，,\s]*", gap)):
                    raise puzzled
                at = self.find(w[1], among)
                among = self.section(at) if self.blocks[at].rank is not None else among
            elif k and (w := re.fullmatch(r"\s*(?:和|与|跟|、|到|至|，|,)\s*", gap)) and k == len(refs) - 1 and re.fullmatch(r"\s*(?:这?两[节章段个])?(?:的?之间|(?:的?正?中间))(?:的?(?:位置|地方))?\s*", said[m.end():]) or (
                    k and _side(re.sub(r"[，,、和]\s*$", "", gap)) == "后" and k == len(refs) - 1 and _side(said[m.end():]) == "前"):  # between two of them
                to = self.at(m, range(len(self.blocks)))
                end = self.section(at).stop if self.blocks[at].rank is not None else self._next(self.below(at) if self.blocks[at].rows else at, 1)
                if to <= at or self.last(at, to) != self.last(at, end if end is not None else to) and self._next(self.last(at, end or to), 1) != to:
                    raise Cannot(f"「{_said(self.blocks[at].text)}」和「{_said(self.blocks[to].text)}」不是挨着的，不知道放在中间哪里。写其中一个的前面或者后面。")
                return to, "前"
            elif k:
                if not re.fullmatch(r"\s*(?:(?:这?一?[章节部分]{0,2})(?:里面?|中|下面?|之中|底下)?的?|，|,)\s*", gap) or self.blocks[at].rank is None:
                    raise puzzled
                among = self.section(at)
            at = self.at(m, among)
        rest = said[refs[-1].end():] if refs else said
        if (its := _side(rest)) is not None and refs:
            return at, its or side
        m = _TAIL.search(rest)  # 费用情况后面; 「二、华南区」的小结后面
        what = re.sub(r"^\s*(?:里面?|中|下面?)?的" if refs else r"^\s*(?:请?放?在|到|从)\s*", "", rest[:m.start()] if m else rest).strip()
        if not what or refs and (self.blocks[at].rank is None or not re.match(r"\s*(?:里面?|中|下面?)?的", rest)):
            raise puzzled
        return self.find(what, self.section(at) if refs else None), (_side(m[0]) or "") if m else ""

    def at(self, m: re.Match, among: range) -> int:
        """The block that one part of a place means: 「小结」, 第二节, 第 1 张表格, 表 2, 第一段, 最后一张表格."""
        its = [t for t in self.tables if t.at in among]
        if m["quote"]:
            words = next(filter(None, _QUOTED.fullmatch(m["quote"]).groups()))
            if not (k := re.fullmatch(r"续?表\s*([\dA-Z一二三四五六七八九十]+(?:[-.–—]\d+)*)", words.strip())) or not any(t.number for t in its):
                return self.find(words, among)
        else:
            k = re.fullmatch(r"(?:续?表|图)\s*([\dA-Z一二三四五六七八九十]+(?:[-.–—]\d+)*)", m["name"]) if m["name"] else None
        if k:  # 表 2, 图 1
            if k[0].startswith("图"):
                return self.find(re.sub(r"\s", "", k[0]), range(0)) if not (some := [i for i in among if (x := re.match(r"图\s*([\dA-Z一二三四五六七八九十]+(?:[-.–—]\d+)*)", self.blocks[i].text)) and _digits(x[1]) == _digits(k[1])]) else some[0]
            if some := [t for t in its if _digits(t.number) == _digits(k[1])]:
                return some[0].at
            n = _number(k[1])
        else:
            n = -1 if m["last"] else _number(m["n"])
        what = m["what"] or m["whats"] or ""
        if k or "表" in what or "数据" in what:
            if n > len(its) or not n or not its or k and any(t.number for t in its):
                raise Cannot(f"没有{re.sub(r'(?<=[第张个])|(?=[张个表])', '', m[0]).strip()}：{'文件' if len(among) == len(self.blocks) else '这一节'}里{f'一共 {len(its)} 张：{_all(its)}' if its else '一张也没有'}。")
            return its[n - 1 if n > 0 else -1].at
        if "段" in what:
            some = [i for i in among if (b := self.blocks[i]).text and b.rank is None and b.rows is None and not b.index and not _CAPTION.match(b.text) and not _BELOW.match(b.text) and i != self.title()]
            if not some or n > len(some):
                raise Cannot(f"没有{m[0].strip()}：一共 {len(some)} 段。写那段话里的几个字：「位置：「…」后面」。")
            return some[n - 1 if n > 0 else -1]
        heads = [i for i in among if self.blocks[i].rank is not None and not self.blocks[i].index]
        if n < 0:
            level = min((self.blocks[i].rank for i in heads if self.blocks[i].rank), default=None)
            its_ = [i for i in heads if self.blocks[i].rank == level]
            if its_:
                return its_[-1]
        elif (i := self.nth(m["n"], re.sub(r"^[个小大]+", "", what), among if len(among) < len(self.blocks) else None)) is not None:
            return i
        raise Cannot(f"没有{m[0].strip()}。{self.heads()}写「位置：「标题里的几个字」后面」。")

    def around(self, i: int) -> range:
        """The section that this block stands in."""
        head = next((k for k in range(i, -1, -1) if self.blocks[k].rank is not None), 0)
        return range(head, next((k for k in range(i + 1, len(self.blocks)) if self.blocks[k].rank is not None), len(self.blocks)))

    def edge(self, i: int, before: bool) -> int:
        """Where in the text a paragraph goes that comes before or after this block: outside of what holds it, when it is the first or the last of that."""
        if i < 0:
            return next((n.start for n in self.body.kids if n.name == "sectPr"), self.body.close)
        n = self.blocks[i].node
        while n.up is not None and n.up.name in ("sdtContent", "sdt", "customXml", "ins", "moveTo", "smartTag"):
            its = [k for k in n.up.kids if k.name in ("p", "tbl", "sdt", "customXml", "sdtContent")]
            if n.name != "sdtContent" and its and n is not its[0 if before else -1]:
                break
            n = n.up
        up = n.up
        while up is not None:
            if up.name == "sdt" and (lock := up.kid("sdtPr", "lock")) and office_edit._attr(self.xml, lock, "val") in ("contentLocked", "sdtContentLocked"):
                raise Cannot("那里是锁住的内容控件，加不进去。换个位置，或者请用户先在 Word 里取消锁定。")
            up = up.up
        return n.start if before else n.end

    def room(self, at: int) -> tuple[float, float]:
        """How wide and how high the text is there, in inches."""
        s = next((n for n in self.sections if n.start >= at), None)
        inch = lambda n, name, other: int(x) / 1440 if n is not None and (x := office_edit._attr(self.xml, n, name)).lstrip("-").isdigit() else other
        if s is None:
            return 5.76, 8.7
        page, edges, columns = s.kid("pgSz"), s.kid("pgMar"), s.kid("cols")
        across = inch(page, "w", 8.27) - abs(inch(edges, "left", 1.25)) - abs(inch(edges, "right", 1.25)) - inch(edges, "gutter", 0)
        down = inch(page, "h", 11.69) - abs(inch(edges, "top", 1)) - abs(inch(edges, "bottom", 1))
        n = int(x) if columns and (x := office_edit._attr(self.xml, columns, "num")).isdigit() else 1
        if columns and (own := [inch(c, "w", 0) for c in columns.kids if c.name == "col"]) and min(own) > 0:
            across = min(own)
        elif n > 1:
            across = (across - (n - 1) * inch(columns, "space", 0.5)) / n
        return max(1.5, across), max(2.0, down)

    def letters(self) -> str:
        """The font of its text, for a chart; "": that of its theme."""
        styles = next(iter(self.pack.related(self.part, "styles")), None)
        base = next((s for s in _kids(styles, "style") if _get(s, "type") == "paragraph" and _get(s, "default") in ("1", "true", "on")), None)
        some = [x for x in (_kid(base, "rPr", "rFonts"), _kid(styles, "docDefaults", "rPrDefault", "rPr", "rFonts")) if x is not None]
        its = lambda name: next(("" if _get(f, name + "Theme") else _get(f, name) for f in some if _get(f, name + "Theme") or _get(f, name)), "")
        return "".join(f'<a:{tag} typeface="{esc(x)}"/>' for tag, x in (("latin", its("ascii")), ("ea", its("eastAsia"))) if x)

    def add(self, line: str, rows: Rows | None) -> str:
        """One chart; what has become of it, for the model."""
        line, place, lost = placed(line)
        w = wish(line, True)
        if w is None or not w.kind:
            raise Cannot(f"没看出要画哪种图。写成「图表：柱形图，标题：各店销售额」，能画的有{KINDS}。")
        place, w.lost = place or w.place, w.lost + lost
        at_table = _TABLE.fullmatch(_plain(place)) if place else None
        spot = self.spot(place) if place and not at_table else None
        near = [t for t in self.tables if spot and t.at in spot[3]]
        if spot is not None and spot[0] >= 0:
            w.under = next((self.blocks[k].text for k in range(spot[0], -1, -1) if self.blocks[k].rank is not None), "")
        chart, book, t = self.chart(line, w, rows, self.tables, near, "这份 Word 里")
        if spot is None:
            if t is None:
                raise Cannot(f"要放在哪里？写「位置：「标题或者那段话里的几个字」后面」，或者「位置：文末」。{self.heads()}")
            over = bool(at_table and at_table[2])
            spot = self.above(t.at) if over else self.below(t.at), over, f"在{f'「{_said(t.name)}」这张' if t.name else '它的'}表格{'上面' if over else '下面'}", range(0)
        i = self.outside(spot[0], spot[1])
        at, end = self.edge(i, spot[1]), self.ending(i) if i >= 0 and not spot[1] else None
        across, down = self.room(end.start if end is not None and not self.track else at)
        look = office_charts.paper_look(chart, across, down * 0.9, self.letters(), self.theme)
        chart.notes += office_charts.crowded(chart, look)
        if end is not None and self.track:
            chart.notes.append("前面那一段的末尾就换页，图在下一页")
        elif end is not None and at not in self.ends:  # the page ends behind the chart then
            self.ends[at] = end.name == "sectPr", self.xml[end.start:end.end]
            self.edits.append((end.start, end.end, ""))
        self.edits.append((at, at, self.paragraph(chart, look, self.put(self.part, chart, look, book))))
        return f"加了图表{f'，{spot[2]}' if spot[2] else ''}：{chart.told()}。"

    def outside(self, i: int, before: bool) -> int:
        """The same place outside of a field (a table of contents, a list of references): what is inside is made anew when that is brought up to date."""
        if i < 0:
            return i
        if before:
            return next((k for k in range(i, -1, -1) if not k or not self.open[k - 1]), i)
        return next((k for k in range(i, len(self.open)) if not self.open[k]), i)

    def ending(self, i: int) -> office_edit._Node | None:
        """What ends the page or the section at the end of this paragraph."""
        n = self.blocks[i].node
        if n.name != "p":
            return None
        if (s := n.kid("pPr", "sectPr")) is not None:
            return s
        breaks = [x for x in n.all("br") if office_edit._attr(self.xml, x, "type") == "page"]
        return breaks[-1] if breaks and not any(x.start > breaks[-1].start for name in ("t", "drawing", "pict", "object", "oMath") for x in n.all(name)) else None

    def paragraph(self, chart: Chart, look: Look, rid: str) -> str:
        """A paragraph with the chart and nothing else. It says for itself how it stands: that of the text may have lines of a fixed height, and then nothing but a strip of the chart is seen."""
        n = next(i for i in range(max(self.taken, default=0) + 1 if max(self.taken, default=0) < 2 ** 31 - 1000 else 1, 2 ** 31) if i not in self.taken)
        self.taken.add(n)
        run = (f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{round(look.across * 914400)}" cy="{round(look.down * 914400)}"/>'
               f'<wp:docPr id="{n}" name="图表 {n}" descr="{esc(office_charts.said(chart))}"/><wp:cNvGraphicFramePr/>{office_charts.frame(rid)}</wp:inline></w:drawing></w:r>')
        mark = ""
        if self.track:
            who = lambda: f'w:id="{self.next_mark}" w:author="{office_edit.AUTHOR}" w:date="{office_edit.now()}"'
            self.next_mark += 1
            mark = f"<w:rPr><w:ins {who()}/></w:rPr>"
            self.next_mark += 1
            run = f"<w:ins {who()}>{run}</w:ins>"
        return (f'<w:p xmlns:w="{WORD}" xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"><w:pPr><w:spacing w:before="120" w:after="120" w:line="240" w:lineRule="auto"/>'
                f'<w:ind w:left="0" w:right="0" w:firstLineChars="0" w:firstLine="0"/><w:jc w:val="center"/>{mark}</w:pPr>{run}</w:p>').encode("ascii", "xmlcharrefreplace").decode()

    def written(self) -> dict[str, str | bytes]:
        for at, (section, raw) in self.ends.items():
            k = max(k for k, x in enumerate(self.edits) if x[0] == x[1] == at)
            text = self.edits[k][2]
            where = text.index("</w:pPr>") if section else text.rindex("</w:p>")
            self.edits[k] = at, at, text[:where] + (raw if section else f"<w:r>{raw}</w:r>") + text[where:]
        self.out[self.part] = office_edit._put(self.xml, self.edits)
        return super().written()


def _blocks(e: ET.Element) -> Iterator[ET.Element]:
    """Its paragraphs and tables, as office._Docx.blocks finds them."""
    for c in e:
        if (n := _name(c)) in ("p", "tbl"):
            yield c
        elif n in ("sdt", "sdtContent", "customXml", "ins", "moveTo", "smartTag"):
            yield from _blocks(c)


# ---------- slides ----------

@dataclass
class _Slide:
    part: str
    title: str
    root: ET.Element
    xml: str
    page: office_room.Page
    number: int  # as it was when the file came
    edits: list[tuple[int, int, str]] = field(default_factory=list)
    new: bool = False


_NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
       'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
_PAGE = re.compile(rf"(?:(?:倒数)?第\s*([\d{_DIGITS}]{{1,4}})\s*(?:页|张(?!\s*(?:表|数据|图|照)))|(?<![A-Za-z\d])P\s?(\d{{1,3}})(?![A-Za-z\d])|(?<![A-Za-z\d])(?:slide|page)\s*(\d{{1,3}})(?![A-Za-z\d])|^\s*(\d{{1,3}})\s*页?\s*$)(?:\s*(?:幻灯片|PPT))?", re.I)
_LAYOUTS = tuple((k, re.compile(words, re.I)) for k, words in (("titleOnly", r"仅标题|只有标题|(?:title|heading)\s*only"), ("obj", r"标题(?:和|与)内容|title\s*(?:and|&|\+)\s*content"),
                                                                ("title", r"标题幻灯片|封面|title\s*slide|cover"), ("secHead", r"节标题|章节|过渡|section|divider"), ("title", r"封底|结束|致谢|closing|thank")))  # those without a type have a name
_PAGE_NUMBER = re.compile(r"(<a:fld\b[^>]*\stype\s*=\s*[\"']slidenum[\"'][^>]*>(?:(?!</a:fld).)*?<a:t>)[^<]*<", re.S)  # what is shown until the program has counted again
_LAST = re.compile(r"(?:最后|末尾?)\s*(?:的)?一?(?:页|张(?!\s*(?:表|数据|图|照)))|最末页")
_NTH_TABLE = re.compile(rf"第\s*([\d{_DIGITS}]{{1,4}})\s*[张个]\s*(?:表格?|数据)")
_LAST_TABLE = re.compile(r"最后(?:的)?一?[张个]\s*表格?")
_COVER = re.compile(r"封面|首页|标题页")
_FRESH = re.compile(r"(?:新|另|单独|再)(?:开|建|加|增|起|做|放)*(?:一)?(?:页|张)|(?:加|插入?|新增)一?(?:页|张)|新的一?(?:页|张)")
_AFTER = re.compile(r"(?:之后|以后|后面?|后边)(?!的?(?:空白|位置))")
_BETWEEN = re.compile(rf"第?\s*([\d{_DIGITS}]{{1,4}})\s*页?\s*(?:和|与|跟|、|到|至|[-~—～])\s*第?\s*([\d{_DIGITS}]{{1,4}})\s*页\s*(?:这?两页)?的?(?:之间|正?中间)")
_ENGLISH = [(re.compile(rf"\b{a}\s+(?:the\s+)?((?:slide|page)\s*\d{{1,3}}|「[^」]*」|“[^”]*”|\"[^\"]*\"|第\s*[\d{_DIGITS}]{{1,4}}\s*[页张])", re.I), rf"\1 {b}") for a, b in (("(?:after|behind|following)", "后面"), ("before", "前面"), ("(?:below|under)", "下面"), ("above", "上面"))] + [
    (re.compile(rf"\b(?:{a})\b", re.I), b) for a, b in ((r"last\s+(?:slide|page)", "最后一页"), (r"first\s+(?:slide|page)", "第 1 页"), (r"(?:a\s+)?(?:new|separate|own)\s+(?:slide|page)", "新开一页"), ("right", "右边"), ("left", "左边"),
                                                           ("bottom|below|under", "下面"), ("top|above", "上面"), ("at the end|end", "最后"), ("on|at|the|of|in|side|to|an?|beside", ""))]
_FILL = re.compile(r"(?:标题|文字|正文|要点|列表|内容|图片|照片|占位符|居中|中央|剩下|留白|附近|边上|靠近|紧挨|挨着|适合|合适|对齐|[在放到的这那该当目前现页面张个所原来空白着地方处位置旁边侧部分半角之以中间里内容区域上下左右后最表格数据对应图幻灯片加插入另再请给把一单独起和与新开建做紧接跟讲说有靠偏近顶底正大小幅\s，,。.、：:；;（）()“”\"'！!—\-])+")
_BEFORE = re.compile(r"(?:之前|以前|前面?|前边)")
_SIDES = (("右", re.compile(r"右")), ("左", re.compile(r"左")), ("下", re.compile(r"下|底")), ("上", re.compile(r"上(?!的)|顶")))


class _Deck(_File):
    ext, main = "pptx", "PowerPoint"

    def __init__(self, data: bytes, copy: office_charts.Copy, track: bool = False):
        super().__init__(data, copy)
        self.show, self.shown = self.pack.xml(self.pack.main), self.text(self.pack.main)
        if _kid(self.show, "modifyVerifier") is not None:
            raise office.Unreadable("设了修改密码，加不了图表。请用户先在 PowerPoint 里去掉")
        size = _kid(self.show, "sldSz")
        self.wide, self.high = (max(1.0, int(_get(size, k, str(other))) / office_room.INCH) for k, other in (("cx", 9144000), ("cy", 6858000)))
        rels = self.pack.rels(self.pack.main)
        self.entries = [*_kids(_kid(self.show, "sldIdLst"), "sldId")]
        self.slides: list[_Slide] = []
        for i, e in enumerate(self.entries, 1):
            part = rels.get(next((v for k, v in e.attrib.items() if k.endswith("}id")), ""), ("", ""))[1]
            root = self.pack.xml(part)
            if root is None:
                raise office.Unreadable("文件坏了，改不了")
            self.slides.append(self.slide(part, root, i))
        self.after: dict[int, list[_Slide]] = {}  # the new ones: after which of the old ones
        self.tables = [t for i, s in enumerate(self.slides) for t in self._tables(i, s)]

    def slide(self, part: str, root: ET.Element, number: int, layout: str = "", xml: str = "") -> _Slide:
        layout = layout or next((t for k, t in self.pack.rels(part).values() if k == "slideLayout"), "")
        master = next((t for k, t in self.pack.rels(layout).values() if k == "slideMaster"), "") if layout in self.pack.names else ""
        page = office_room.Page(root, self.pack.xml(layout), self.pack.xml(master), self.wide, self.high)
        t = page.title()
        return _Slide(part, " ".join(" ".join(office._slide_words(_kid(t, "txBody"))).split()) if t is not None else "", root, xml or self.text(part), page, number, new=bool(xml))

    def _tables(self, i: int, s: _Slide) -> Iterator[Table]:
        unit = next((u for e in s.page.its if _name(e) == "sp" for x in office._slide_words(_kid(e, "txBody")) if (u := unit_line(x))), "")
        for e in s.page.its:
            for tbl in (x for x in e.iter() if _name(x) == "tbl"):
                rows, title, its = one_head([[" ".join(office._slide_words(_kid(tc, "txBody"))) for tc in _kids(tr, "tc")] for tr in _kids(tbl, "tr")])
                if rows:
                    yield Table(rows, title or s.title, unit or its, i, s.title, page=f"第 {i + 1} 页")

    def pages(self) -> str:
        some = [f"第 {i} 页{f'「{_said(s.title, 20)}」' if s.title else ''}" for i, s in enumerate(self.slides, 1)]
        return f"这份 PPT 有 {len(some)} 页：{listed(some, 15)}。" if some else "这份 PPT 里一页也没有。"

    # ---------- where it goes ----------

    def spot(self, place: str) -> tuple[int | None, str, str]:
        """(which slide; after or before it on a new one, "" on itself; the side of it: 右 左 下 上). Words that say nothing of all this and do not stand on that slide: refused, not passed over."""
        said = _plain(place)
        for words, ours in _ENGLISH if re.search("[A-Za-z]{2}", _QUOTED.sub("", said)) else ():
            said = words.sub(ours, said)
        puzzled = Cannot(f"没看懂「{_said(said, 40)}」是哪里。写「位置：第 3 页」，或者「位置：第 3 页后面新开一页」。{self.pages()}")
        apart = lambda a, b: Cannot(f"第 {a} 页和第 {b} 页不是挨着的，不知道放在哪两页中间。写「位置：第 {a} 页后面新开一页」。")
        number = lambda m, text: _number(text) if 0 < _number(text) <= len(self.slides) else self._none(m)
        bare = _QUOTED.sub(lambda m: "「" + "\0" * (len(m[0]) - 2) + "」", said)
        if m := _BETWEEN.search(bare):
            a, b = sorted((number(m, m[1]), number(m, m[2])))
            if b != a + 1:
                raise apart(a, b)
            return a - 1, "after", ""
        spans: list[tuple[int, int, int]] = []  # what names a slide, and which one
        for m in _PAGE.finditer(bare):
            n = number(m, next(filter(None, m.groups())))
            spans.append((m.start(), m.end(), len(self.slides) + 1 - n if m[0].startswith("倒数") else n))
        spans += [(m.start(), m.end(), n) for words, n in ((_LAST, len(self.slides)), (_COVER, 1)) for m in words.finditer(bare) if not any(a <= m.start() < b for a, b, _ in spans)]
        page = spans[0][2] if len({n for *_, n in spans}) == 1 else 0
        tables = [(m, self.numbered(m[1])) for m in _NTH_TABLE.finditer(bare)] if not page else [(m, None) for m in _NTH_TABLE.finditer(bare)]
        if (m := _LAST_TABLE.search(bare)) and not page:
            tables.append((m, self.tables[-1] if self.tables else self.numbered("1")))
        spans += [(m.start(), m.end(), t.at + 1 if t else page) for m, t in tables]
        for m in _QUOTED.finditer(said):
            text = next(filter(None, m.groups()))
            if page and _norm(text) not in _norm(office_room.words(self.slides[page - 1].root)):
                raise Cannot(f"第 {page} 页上没有「{_said(text, 24)}」。{self.pages()}")
            spans.append((m.start(), m.end(), page or self.find(text)))
        spans.sort()
        behind = [bare[b:c] for (_, b, _), c in zip(spans, [a for a, *_ in spans[1:]] + [len(bare)])]
        some = [n for *_, n in spans]
        if len({*some}) > 1:  # 第 2 页之后、第 3 页之前; 「甲」和「乙」之间
            if len(some) != 2 or not (_AFTER.search(behind[0]) and _BEFORE.search(behind[1]) or re.fullmatch(r"\s*[和与跟、到至]\s*", behind[0]) and re.search("之间|中间", behind[1])):
                raise puzzled
            if some[1] != some[0] + 1:
                raise apart(*some)
            return some[0] - 1, "after", ""
        n = some[0] if some else None
        rest = said[:spans[0][0]] + "".join(said[b:c] for (_, b, _), c in zip(spans, [a for a, *_ in spans[1:]] + [len(said)])) if spans else said
        on = n and not tables and re.match(r"\s*上(面?)\s*(?:$|[，,。]|放|加|插|画)", behind[0])  # 第 2 页上面: on it, as people say it; or at its top
        if on:
            rest = rest.replace(on[0].strip()[:2] if on[1] else "上", "", 1)
        table = bool(tables)
        if n is None and rest.strip() not in ("后面", "后边") and _END.fullmatch(_FRESH.sub("", rest).strip()):
            n, rest = len(self.slides), "后面"
        elif n:
            rest = self._known(rest, n, puzzled)
        fresh, rest = bool(_FRESH.search(rest)), _FRESH.sub("", rest)
        if n is None and not fresh and _FILL.sub("", rest):
            what = re.sub(r"^(?:放?在|到)?(?:讲|写着?|说|介绍|关于)?|(?:的?(?:这|那))?一?(?:页|张)?(?:的)?(?:之?[前后上下左右](?:面|边|侧|方)?|旁边|里面?)?$", "", rest)
            n, rest = self.find(what), rest[rest.find(what) + len(what):]
        table = table or bool(re.search(r"表", rest))
        new = "before" if _BEFORE.search(rest) else "after" if _AFTER.search(rest) or fresh else ""
        if _BEFORE.search(rest) and _AFTER.search(rest):
            raise puzzled
        if new and not fresh and (table or n is None):  # 表格后面 is a place on the slide
            new, rest = "", rest + "下"
        side = "" if new else next((side for side, words in _SIDES if words.search(rest)), "顶" if on and on[1] else "")
        return n - 1 if n else None, new, side

    def _none(self, m: re.Match) -> int:
        raise Cannot(f"没有{m[0].strip()}。{self.pages()}")

    def _known(self, rest: str, n: int, puzzled: Cannot) -> str:
        """What is said besides the number of the slide, without its title (第 2 页：售后情况) and what else stands on it."""
        s = self.slides[n - 1]
        rest = re.sub("当前|目前", "", rest.replace(s.title, "", 1) if s.title else rest)
        for words in () if len(rest) > 300 else (_norm(s.title), _norm(office_room.words(s.root))):
            for piece in [x for x in re.split(r"[\s，,。、：:；;（）()]+", rest) if _FILL.sub("", x)]:
                its = next((piece[i:i + size] for size in range(min(len(piece), 40), 0, -1) for i in range(len(piece) - size + 1) if _FILL.sub("", piece[i:i + size]) and _norm(piece[i:i + size]) in words), "") if words else ""
                rest = rest.replace(its, "", 1) if its else rest
        if len(rest) > 300 or _FILL.sub("", _FRESH.sub("", rest).replace("…", "")):
            raise puzzled
        return rest

    def find(self, what: str) -> int:
        """The slide with this title, else the one that has these words."""
        want = _norm(re.split(r"…|\.{3}", what)[0] or what)
        words = [_norm(office_room.words(s.root)) for s in self.slides]
        for some in ([i for i, s in enumerate(self.slides, 1) if want == _norm(s.title)], [i for i, s in enumerate(self.slides, 1) if want in _norm(s.title)], [i for i, x in enumerate(words, 1) if want in x]) if want else ():
            if len(some) == 1:
                return some[0]
            if some:
                raise Cannot(f"「{_said(what, 24)}」在第 {'、'.join(map(str, some[:8]))} 页都有，不知道放在哪一页。写「位置：第 {some[0]} 页」这样。")
        raise Cannot(f"没有哪一页写着「{_said(what, 24)}」。{self.pages()}写「位置：第 3 页」这样。")

    def add(self, line: str, rows: Rows | None) -> Any:
        """One chart; what has become of it, for the model, as soon as all of them are there."""
        line, place, lost = placed(line)
        w = wish(line, True)
        if w is None or not w.kind:
            raise Cannot(f"没看出要画哪种图。写成「图表：柱形图，标题：各店销售额」，能画的有{KINDS}。")
        w.lost += lost
        n, new, side = self.spot(place or w.place) if place or w.place else (None, "", "")
        w.under = self.slides[n].title if n is not None else ""
        chart, book, t = self.chart(line, w, rows, self.tables, [x for x in self.tables if x.at == n], "这份 PPT 里")
        if n is None and t is not None:
            n = t.at
        if new or n is None and re.search(r"页|张", place or w.place):
            return self.on_a_new_one(chart, book, len(self.slides) - 1 if n is None else n, new == "before")
        if n is None:
            raise Cannot(f"要放在哪一页？写「位置：第 3 页」，或者「位置：第 3 页后面新开一页」。{self.pages()}")
        return self.onto(self.slides[n], chart, book, side)

    def natural(self, chart: Chart) -> float:
        look = office_charts.sheet_look(chart)
        return look.across / look.down

    def onto(self, s: _Slide, chart: Chart, book: bytes, side: str = "") -> Any:
        held, at = s.page.room_for(self.natural(chart), side)
        if at is None:
            raise Cannot(f"第 {s.number} 页{f'「{_said(s.title, 20)}」' if s.title else ''}没有空的地方放得下图，原来的内容不动。写「位置：第 {s.number} 页后面新开一页」，图就单独放一页。")
        nodes = _paired(s.root, s.xml)
        if held is not None:
            s.page.without.add(id(held))
            node = nodes[id(held)]
            start, end = node.start, node.end
        else:
            tree = nodes[id(_kid(s.root, "cSld", "spTree"))]
            start = end = next((k.start for k in tree.kids if k.name == "extLst"), tree.close)
        s.edits.append((start, end, self.frame(s, chart, book, at, held)))
        s.page.more.append(at)
        there, name = bool(side) and s.page.on(at, side), {"左": "左边", "右": "右边", "下": "下面"}.get(side, "上面")
        where, other = name if there else s.page.where(at), f"（{name}没有空的地方）" if side not in ("", "顶") and not there else ""
        return lambda: f"加了图表，在第 {self.now(s)} 页{where}{other}：{self.told(chart)}。"

    def told(self, chart: Chart) -> str:
        """With the numbers that the slides have when all of it is there."""
        return re.sub(r"\0(\d+)\0", lambda m: str(self.now(self.slides[int(m[1])])), chart.told())

    def frame(self, s: _Slide, chart: Chart, book: bytes, at: office_room.Box, held: ET.Element | None = None) -> str:
        """The chart on this slide, as a shape. held: the empty holder that it takes the place of."""
        across, down = at[2] - at[0], at[3] - at[1]
        look = office_charts.slide_look(across, down)
        if self.wide > 14.5:  # a slide of a metre: letters as large in proportion
            look = dataclasses.replace(office_charts.slide_look(across * 13.333 / self.wide, down * 13.333 / self.wide), across=across, down=down)
            look = dataclasses.replace(look, size=round(look.size * self.wide / 13.333))
        chart.notes += office_charts.crowded(chart, look)
        bare = dataclasses.replace(chart, title="") if chart.title and s.title and (alike(chart.title, s.title) or _norm(chart.title) == _norm(s.title)) else chart
        rid = self.put(s.part, bare, look, book, s.page.taken()[2] or not s.page.light())
        ids = {int(x) for x in re.findall(r"<(?:[\w.-]+:)?cNvPr\b[^>]*?\sid\s*=\s*[\"'](\d{1,10})[\"']", s.xml + "".join(x for _, _, x in s.edits))} | {int(x) for x in re.findall(r"\bspid\s*=\s*[\"'](\d{1,10})[\"']", s.xml)}
        n = int(_get(_kid(next(k for k in held if _name(k).startswith("nv")), "cNvPr"), "id", "0")) if held is not None else 0
        n = n or next(i for i in range(max(ids, default=1) + 1 if max(ids, default=1) < 2 ** 31 - 1000 else 2, 2 ** 31) if i not in ids)
        ph = office_room.holder(held) if held is not None else None
        kept = "" if ph is None else "<p:ph" + "".join(f' {k}="{esc(v)}"' for k in ("type", "orient", "sz", "idx") if (v := _get(ph, k))) + "/>"
        emu = lambda x: round(x * office_room.INCH)
        return (f'<p:graphicFrame xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:nvGraphicFramePr>'
                f'<p:cNvPr id="{n}" name="图表 {n}" descr="{esc(office_charts.said(chart))}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
                f'{f"<p:nvPr>{kept}</p:nvPr>" if kept else "<p:nvPr/>"}</p:nvGraphicFramePr><p:xfrm><a:off x="{emu(at[0])}" y="{emu(at[1])}"/><a:ext cx="{emu(across)}" cy="{emu(down)}"/></p:xfrm>'
                f'{office_charts.frame(rid)}</p:graphicFrame>').encode("ascii", "xmlcharrefreplace").decode()

    # ---------- a slide more ----------

    def layouts(self, like: _Slide) -> list[str]:
        """For a slide with a title and a chart: those of the same master, the best one first."""
        own = next((t for k, t in self.pack.rels(like.part).values() if k == "slideLayout"), "")
        master = next((t for k, t in self.pack.rels(own).values() if k == "slideMaster"), "")
        some = [t for k, t in self.pack.rels(master).values() if k == "slideLayout" and t in self.pack.names]

        def key(t: str) -> tuple[int, bool, int]:
            root = self.pack.xml(t)
            name = _get(_kid(root, "cSld"), "name", "")
            what = _get(root, "type") or next((k for k, words in _LAYOUTS if words.search(name)), "")
            titled = any(office_room.kind(office_room.holder(e)) == "title" for e in office_room.shapes(_kid(root, "cSld", "spTree")))
            fits = ("titleOnly", "obj", "chart", "tx")
            return (7 if what in ("title", "secHead") else fits.index(what) if titled and what in fits else 4 if t == own else 5 if titled else 6), t != own, int(x[1]) if (x := re.search(r"(\d+)\.xml$", t)) else 0
        return sorted(some, key=key) or [own]

    def _what(self, s: _Slide) -> str:
        root = self.pack.xml(next((t for k, t in self.pack.rels(s.part).values() if k == "slideLayout"), ""))
        return _get(root, "type") or next((k for k, words in _LAYOUTS if words.search(_get(_kid(root, "cSld"), "name", ""))), "")

    def on_a_new_one(self, chart: Chart, book: bytes, n: int, before: bool) -> Any:
        if not self.slides:
            raise Cannot("这份 PPT 里一页也没有，不知道照哪一页的样子新开。")
        near = [k for i in range(len(self.slides)) for k in dict.fromkeys((max(0, n) - i, max(0, n) + i)) if 0 <= k < len(self.slides)]
        if n == 0 and not before and len(self.slides) > 1:  # after a cover: it is to look like what follows
            near = [1, *near]
        like = self.slides[next((k for k in near[:9] if self._what(self.slides[k]) not in ("title", "secHead")), near[0])]  # not like a cover, or a page that says no more than what comes next
        part = self.free(self.folder + "/slides/slide{}.xml")
        s, at = next((x for layout in self.layouts(like) if (x := self.fresh(part, like, layout, chart))[1] is not None), (None, None))
        if s is None:
            raise Cannot("照这份 PPT 的版式新开一页，也没有空的地方放得下图。请用户自己加一页空白的，再说放在那一页。")
        tree = _paired(s.root, s.xml)[id(_kid(s.root, "cSld", "spTree"))]
        s.edits.append((tree.close, tree.close, self.frame(s, chart, book, at)))
        self.types.append((part, "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"))
        self.after.setdefault(n - before, []).append(s)
        moved = n - before + 1 < len(self.slides)
        return lambda: f"新开了第 {self.now(s)} 页放图表{'，后面的页往后顺延' if moved else ''}：{self.told(chart)}。"

    def fresh(self, part: str, like: _Slide, layout: str, chart: Chart) -> tuple[_Slide, office_room.Box | None]:
        """A slide in this layout with the title of the chart, and where on it the chart has room."""
        tree = _kid(self.pack.xml(layout), "cSld", "spTree")
        holder = next((e for e in office_room.shapes(tree) if office_room.kind(office_room.holder(e)) == "title"), None)
        titled, shapes = bool(chart.title) and holder is not None, []
        if titled:
            shapes.append(f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="标题 1"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr/>'
                          f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" altLang="en-US"/><a:t>{esc(chart.title)}</a:t></a:r></a:p></p:txBody></p:sp>')
        nodes = _paired(like.root, like.xml)
        has = {office_room.kind(office_room.holder(e)) for e in office_room.shapes(tree)}
        for e in like.page.its:  # its number, its foot, its date, as the slides beside it have them
            raw = like.xml[(node := nodes[id(e)]).start:node.end]
            if office_room.kind(office_room.holder(e)) in {"dt", "ftr", "sldNum"} & has and not re.search(r"\br:\w+\s*=", raw):
                with contextlib.suppress(ET.ParseError):
                    ET.fromstring(f"<x {_NS}>{raw}</x>")
                    shapes.append(re.sub(r"(<p:cNvPr\b[^>]*?\sid\s*=\s*[\"'])\d+", rf"\g<1>{len(shapes) + 2}", raw, 1))
        body = "".join(shapes).encode("ascii", "xmlcharrefreplace").decode()
        xml = (HEAD + f'<p:sld {_NS}><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
               f'<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>{body}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')
        self.out[rels_part(part)] = rels_text([("rId1", "slideLayout", "../" + layout.removeprefix(self.folder + "/"))])
        s = self.slide(part, ET.fromstring(xml), 0, layout, xml)
        return s, s.page.room_for(self.natural(chart))[1]

    def order(self) -> list[_Slide]:
        return [x for i in range(-1, len(self.slides)) for x in ([self.slides[i]] if i >= 0 else []) + self.after.get(i, [])]

    def now(self, s: _Slide) -> int:
        return next(i for i, x in enumerate(self.order(), 1) if x is s)

    def written(self) -> dict[str, str | bytes]:
        first = int(_get(self.show, "firstSlideNum", "1"))
        for i, s in enumerate(self.order()):
            if s.edits:
                self.out[s.part] = office_edit._put(s.xml, s.edits)
            if s.new:  # its own number, not that of the slide it was made like
                self.out[s.part] = _PAGE_NUMBER.sub(rf"\g<1>{first + i}<", self.out[s.part])
        if self.after:
            self.listed()
        return super().written()

    def listed(self) -> None:
        """The new slides in the list of all slides, and in the section that the one before them is in."""
        nodes, part, edits = _paired(self.show, self.shown), self.pack.main, []
        own = self.pack.real(rels_part(part))
        ids = [int(_get(e, "id")) if len(e.attrib) < 2 else int(next(v for k, v in e.attrib.items() if not k.startswith("{"))) for e in self.entries]
        top = max([255, *ids])
        sections = {office_edit._attr(self.shown, k, "id"): k for n in nodes.values() if n.name == "section" for k in n.all("sldId")}
        tag = lambda n: re.match(r"<([\w.:-]+)", self.shown[n.start:])[1]
        rel = re.search(r"\s([\w.-]+):id\s*=", self.shown[nodes[id(self.entries[0])].start:nodes[id(self.entries[0])].inner])[1]
        for i, some in sorted(self.after.items()):
            near = nodes[id(self.entries[max(0, i)])]
            at = near.start if i < 0 else near.end
            for s in some:
                top += 1
                rid, self.out[own] = self.related(part, "slide", s.part, self.out.get(own))
                edits.append((at, at, f'<{tag(near)} id="{top}" {rel}:id="{rid}"/>'))
                if (beside := sections.get(str(ids[max(0, i)]))) is not None:
                    where = beside.start if i < 0 else beside.end
                    edits.append((where, where, f'<{tag(beside)} id="{top}"/>'))
        self.out[part] = office_edit._put(self.shown, edits)


def charts_into(data: bytes, charts: Any, copy: office_charts.Copy, track: bool = False, before: bytes | None = None) -> tuple[bytes, list[str]]:
    """The file with these charts in it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed. copy: the chart of a line that names an Excel file.
    before: the file as it was, when its words have been changed as well."""
    lines, told = asked(charts), []
    if not lines:
        raise Cannot("要画什么图？写一行「图表：柱形图，标题：各店销售额」。")
    if there := [x for x in lines if about(x[0])]:
        from . import office_change
        lines = [x for x in lines if not about(x[0])]
        its = lambda line, rows: rows if wants(line) or not any(rows is x for _, x in lines) else None  # one table, a chart made of it and another change: is it for that as well?
        data, told = office_change.changed(data, [(line, its(line, rows)) for line, rows in there], copy, track, before, more=before is not None or bool(lines))
        if not lines:
            return data, told
    try:
        f = (_Deck if office.kind(data) == "pptx" else _Document)(data, copy, track)
        with f.z:
            notes = []
            for line, rows in lines:
                try:
                    notes.append(f.add(line, rows))
                except Cannot as e:
                    raise Cannot(f"「{line.strip()}」：{e}") from None
            after = office_edit.rezipped(data, f.written())
        office.read(after)  # it can still be read
        return after, [*dict.fromkeys([*told, *(x() if callable(x) else x for x in notes)] + ["图里的数抄自文件里的表格，以后改了表格，图不会跟着变"] * f.of_table)]
    except (Cannot, office.Unreadable):
        raise
    except (*office.BROKEN, LookupError, AttributeError, TypeError, RecursionError) as e:
        log.info("no chart into this file", exc_info=True)
        raise office.Unreadable("文件坏了，改不了") from e
