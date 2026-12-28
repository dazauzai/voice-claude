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

from . import office, office_charts, office_edit, office_room
from .office import _get, _kid, _kids, _name
from .office_add import Parts, lines_of, rels_part
from .office_charts import Chart, Look
from .office_choice import listed, number_of, speaks_of
from .office_make import HEAD, esc, is_table, literal, rels_part as rels_text, table_at
from .office_wish import KINDS, Cannot, Wish, alike, unit_line, wish

log = logging.getLogger(__name__)

Rows = list[list[str]]
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_said = lambda s, n=16: s if len(s) <= n else s[:n] + "…"


# ---------- what is asked for ----------

def _rows_of(v: Any) -> Rows | None:
    """A table, in one of the ways a model writes it down: | 店 | 销售额 |, [["店", "销售额"], ["一店", 120]], [{"店": "一店", "销售额": 120}]."""
    text = lambda x: "" if x is None else f"{x:.15g}" if isinstance(x, float) else str(x)
    if isinstance(v, str):
        lines = v.replace("\r\n", "\n").split("\n")
        return next((table_at(lines, i)[0] for i in range(len(lines)) if is_table(lines, i)), None)
    if not isinstance(v, (list, tuple)) or len(v) < 2 and not (v and isinstance(v[0], dict)):
        return None
    if all(isinstance(r, dict) for r in v):
        head = [*dict.fromkeys(k for r in v for k in r)]
        return [[text(k) for k in head], *([text(r.get(k)) for k in head] for r in v)]
    if all(isinstance(r, (list, tuple)) for r in v) and max(map(len, v)) > 1:
        return [[text(x) for x in r] + [""] * (max(map(len, v)) - len(r)) for r in v]
    return None


def asked(charts: Any) -> list[tuple[str, Rows | None]]:
    """The lines 图表：…, each with the table that comes along with it, when there is one: the one above it, or the one below it that no other line stands under."""
    if isinstance(charts, str) and charts.lstrip()[:1] in ("[", "{"):  # a list, handed on as the text of one
        with contextlib.suppress(ValueError, RecursionError):
            charts = json.loads(charts)
    out: list[tuple[str, Rows | None]] = []
    left: Rows | None = None  # a table that is all there is of one entry of the list goes with the next one
    for one in charts if isinstance(charts, (list, tuple)) else [charts]:
        if isinstance(one, dict):
            key = next((k for k, v in one.items() if _rows_of(v)), None)
            out += [(x, _rows_of(one[key]) if key is not None else left) for x in lines_of({k: v for k, v in one.items() if k != key})]
            left = None
            continue
        lines, some, i = str(one or "").replace("\r\n", "\n").split("\n"), [], 0
        its: list[tuple[Rows | None, list[str]]] = [(left, [])]  # each table with the lines under it
        while i < len(lines):
            if is_table(lines, i):
                rows, _, i = table_at(lines, i)
                its.append((rows, []))
            else:
                its[-1][1].append(lines[i])
                i += 1
        some = [(rows, lines_of("\n".join(under))) for rows, under in its]
        left = some[-1][0] if not any(under for _, under in some) else None
        for k, (rows, under) in enumerate(some):
            below = some[k + 1][0] if rows is None and k + 1 < len(some) and not some[k + 1][1] else rows
            out += [(x, below) for x in under]
    return out


_PLACE = re.compile(r"(?:^|[，,；;|。\s])(?:放在|位置|position|anchor|place|location)\s?[:：=]\s?([^，,；;|「“『\"《]{0,16}(?:「[^」]*」|“[^”]*”|『[^』]*』|\"[^\"]*\"|《[^》]*》)[^，,；;|]*)", re.I)


def placed(line: str) -> tuple[str, str]:
    """The line without its place, and the place, when that quotes something: the words of a paragraph may have in them whatever parts one option from the next."""
    m = _PLACE.search(line)
    return (line[:m.start()] + line[m.end():], m[1].strip()) if m else (line, "")


# ---------- its numbers ----------

def one_head(rows: Rows) -> tuple[Rows, str]:
    """A table as it is read, with one row of names on top, and its title, when that goes over all of it in a row of its own."""
    rows, title = [r for r in rows if any(x.strip() for x in r)], ""
    while len(rows) > 2 and len(rows[0]) > 1 and rows[0][0] and not any(rows[0][1:]):
        title, rows = title or rows[0][0], rows[1:]
    if len(rows) > 2 and rows[0] and any(not a and b for a, b in zip(rows[0][1:], rows[1][1:])) and not any(number_of(x) is not None for x in rows[1]):  # 一月 over 销售额 and 成本
        out, over = [], ""
        for i, (a, b) in enumerate(zip(rows[0], rows[1])):
            over = a or (over if i else "")
            out.append(" ".join(dict.fromkeys(x for x in (over if b or a else "", b) if x)))
        rows = [out, *rows[2:]]
    return rows, title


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
        if m := re.fullmatch(r"(表格?|第)?([\dA-Z一二三四五六七八九十]{1,3}(?:[-.–—]\d+)*)[张个]?(?:表格?)?", said):
            its = [t for t in some if (m[1] or "")[:1] == "表" and t.number == m[2]] or [t for i, t in enumerate(some, 1) if m[2] in (str(i), office.chinese_number(i))]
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
    close = [t for t in best if any(t is x for x in near)]
    if len(best) > 1 and len(close) != 1:
        raise Cannot(f"{where}有 {len(its)} 张表格，不知道画哪一张：{_all(some)}。在「图表：…」后面写清楚，例如「，表：第 {next(i for i, t in enumerate(some, 1) if t is best[0])} 张」。")
    return best[0] if len(best) == 1 else close[0]


def _all(some: list[Table]) -> str:
    return "；".join(f"第 {i} 张{t.said()}" for i, t in enumerate(some[:12], 1)) + (f"；还有 {len(some) - 12} 张" if len(some) > 12 else "")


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
            if rows and t is None:
                rows, title = one_head(rows)
            else:
                t = t or meant(tables, w, line, near, where)
                rows, title, w.near, self.of_table = literal(t.rows), t.name, t.unit, True
            chart, book = office_charts.alone(rows, w, title)
            if t is not None and len(tables) > 1:
                chart.notes.insert(0, f"数取自{t.page}的表格" if t.page else f"数取自第 {next(i for i, x in enumerate(tables, 1) if x is t)} 张表格{f'「{_said(t.name, 20)}」' if t.name else ''}")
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


_DIGITS = "一二三四五六七八九十百"
_RANKS = [(11 + i, re.compile(x)) for i, x in enumerate((rf"第[{_DIGITS}\d]{{1,4}}(?:[章篇]|部分)", rf"第[{_DIGITS}\d]{{1,4}}节", rf"[{_DIGITS}]{{1,3}}[、.．]", rf"[（(][{_DIGITS}]{{1,3}}[)）]"))]
_COUNTED = re.compile(r"\d{1,2}(?:[、.．)）]|(?:\.\d{1,2})+)|[（(]\d{1,2}[)）]")
_CAPTION = re.compile(r"(?:续?表|图)\s*[\dA-Z一二三四五六七八九十]")
_NAMED = re.compile(r"^续?表\s*([\dA-Z一二三四五六七八九十]+(?:[-.–—]\d+)*)\s*[:：、.．]?\s*")
_NUMBER = re.compile(rf"第?\s*([{_DIGITS}]{{1,3}}|\d{{1,2}})\s*(?:[章节篇、.．\s]|部分|$)")
_BELOW = re.compile(r"[（(]?\s*(?:注|备注|说明|数据来源|资料来源|来源)\s*[:：]")  # what still belongs to the table above it
_norm = lambda s: re.sub(r"[\s#*_`「」『』“”\"'‘’《》:：，,。.、;；!！?？（）()\[\]【】—–\-…|]", "", s).lower()
_QUOTED = re.compile(r"「([^」]+)」|“([^”]+)”|『([^』]+)』|\"([^\"]+)\"|《([^》]+)》")
_ALL = r"(?:整?[个份篇]?(?:文档|报告|文件|全文|正文|文章|word|ppt|幻灯片|演示文稿)\s*的?)?\s*"
_END = re.compile(_ALL + r"(?:最后面?|末尾|结尾|文末|文尾|最下面|尾部|后面)处?", re.I)
_START = re.compile(_ALL + r"(?:开头|最前面?|最上面|开始|文首|顶部|(?:大|总|主)?标题的?下面?)处?", re.I)
_TABLE = re.compile(r"(?:(?:这|那|该|原来?的?|它的?|数据|对应的?)*[张个]?(?:表格?|数据)的?)?(?:正|紧接着)?(?:(下面?|下方|后面?|之后|旁边|右[边侧面])|(上面|上方|前面?|之前))")
_SIDE = re.compile(r"(?:\s|的){0,3}[这那本该]?一?(?:小?节|章|段话?|部分|句话?|标题|表格|张图)?的?\s*(?:最?(前面?|上面|之前|上方)|(最?后面?|末尾|结尾|之后|以后)|(下面?|下方|之下|里面?|中间?|旁边))\s*$")
_NTH = re.compile(rf"第\s*([{_DIGITS}]{{1,3}}|\d{{1,2}})\s*(?:个?小?节|章|个?部分|个?标题|大?点|项)")
_NTH_TABLE = re.compile(rf"第\s*([\d{_DIGITS}]{{1,4}})\s*[张个]\s*(?:表格?|数据)")


class _Document(_File):
    ext, main = "docx", "Word"

    def __init__(self, data: bytes, copy: office_charts.Copy, track: bool = False):
        super().__init__(data, copy)
        for s in self.pack.related(self.pack.main, "settings"):
            lock = _kid(s, "documentProtection")
            if _get(lock, "enforcement") in ("1", "true", "on") and _get(lock, "edit", "none") not in ("none", "trackedChanges"):
                raise office.Unreadable("设了「限制编辑」，加不了图表。请用户先在 Word 里停止保护")
        self.part, self.track = self.pack.main, track
        self.xml = self.text(self.part)
        d = self.reader = office._Docx(self.pack)
        body = _kid(d.root, "body")
        if body is None:
            raise office.Unreadable("文件坏了，改不了")
        self.node = _paired(d.root, self.xml)
        self.body = self.node[id(body)]
        self.blocks = [self._block(e) for e in _blocks(body)]
        real = [b for b in self.blocks if b.rank is not None and b.rank < 11]
        for b in self.blocks if len(real) > 1 else ():
            b.rank = None if b.rank is None or b.rank > 10 else b.rank
        if (first := next((b for b in self.blocks if not b.empty), None)) is not None and first.rank == 1 and sum(b.rank == 1 for b in real) == 1 and len(real) > 1:
            first.rank = 0  # the only one of its level, and it begins the document
        self.tables = [self._table(i) for i, b in enumerate(self.blocks) if b.rows]
        self.sections = [n for n in self._all("sectPr") if n.up.name != "sectPrChange"]
        self.edits: list[tuple[int, int, str]] = []
        numbers = [int(x) for part in self.pack.names if part.startswith(self.folder + "/") and part.endswith(".xml") and part.count("/") == 1
                   for x in re.findall(r"<(?:[\w.-]+:)?docPr\b[^>]*?\sid\s*=\s*[\"'](\d{1,10})[\"']", self.text(part) if part == self.part else self.z.read(part).decode("utf-8", "replace"))]
        self.taken = {*numbers}
        self.next_mark = max((int(x) for x in re.findall(r"<(?:[\w.-]+:)?(?:ins|del|moveFrom|moveTo|comment\w*|bookmark\w*|\w+Change|\w+Range(?:Start|End))\b[^>]*?:id\s*=\s*[\"'](\d{1,9})[\"']", self.xml)), default=0)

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
        rows, title = one_head(self.blocks[i].rows)
        name, unit = office_charts._called(marks, 0)
        if title and (m := re.search(r"[（(]?\s*单位\s*[:：]\s*[^（()）]{1,8}[)）]?\s*$", title)) and (its := unit_line(m[0])):  # 各店销售额（单位：万元）
            title, unit = title[:m.start()].strip(), unit or its
        head = next((self.blocks[k].text for k in range(i, -1, -1) if self.blocks[k].rank), "")
        over = _NAMED.match(self.blocks[self.above(i)].text)
        return Table(rows, _NAMED.sub("", title, 1) or name, unit, i, head, over[1] if over and self.above(i) != i else "")

    # ---------- where it goes ----------

    def heads(self) -> str:
        """The headings, for a model that has to name one."""
        some = [f"「{_said(b.text, 24)}」" for b in self.blocks if b.rank is not None and not b.index]
        return f"这份文件里有这些标题：{listed(some, 12)}。" if some else ""

    def find(self, what: str) -> int:
        """The block with these words: a heading rather than a paragraph, and one that says just that rather than one that has it among others."""
        want = _norm(re.split(r"…|\.{3}", what)[0] or what)
        there = [(i, b) for i, b in enumerate(self.blocks) if b.text and not b.index]
        bare = lambda b: (_norm(b.text), _norm(office_edit._MARKS.sub("", b.text, 1)))
        for fits in (lambda b: want in bare(b), lambda b: want in _norm(b.text)) if want else ():
            some = [i for i, b in there if fits(b)]
            for its in ([i for i in some if self.blocks[i].rank is not None], [i for i in some if not self.blocks[i].rows], some):
                if len(its) == 1:
                    return its[0]
            if some:
                raise Cannot(f"「{_said(what, 24)}」在文件里有 {len(some)} 处，不知道放在哪一处。写那一处的一句话，多带几个字。")
        raise Cannot(f"文件里没有「{_said(what, 24)}」。{self.heads()}写「位置：「标题或者那段话里的几个字」后面」。")

    def nth(self, said: str) -> int | None:
        """第二节: the heading that has this number, else the second of the highest that there are several of."""
        n = next((i for i in range(1, 100) if said in (str(i), office.chinese_number(i))), 0)
        heads = [(i, b.rank) for i, b in enumerate(self.blocks) if b.rank and not b.index]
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
        """The table of this block with the notes under it: 注：…"""
        k = next((k for k in range(i + 1, len(self.blocks)) if not self.blocks[k].empty), i)
        return k if k != i and self.blocks[k].rows is None and _BELOW.match(self.blocks[k].text) else i

    def above(self, i: int) -> int:
        """The table of this block with what is written over it: 表 1 各店销售额, 单位：万元."""
        while i and self.blocks[i - 1].rows is None and (_CAPTION.match(self.blocks[i - 1].text) or unit_line(self.blocks[i - 1].text)):
            i -= 1
        return i

    def spot(self, place: str) -> tuple[int, bool, str, range] | None:
        """(the block; before it, not after; in words; the blocks of the section that it is in). None: at its table."""
        said = re.sub(r"^(?:放?在|到|从)\s*", "", place.strip())
        its = range(len(self.blocks))
        if not self.blocks:
            return -1, False, "", its
        if _END.fullmatch(said):
            return self.last(0, len(self.blocks)), False, "在文件的最后", its
        if _START.fullmatch(said):
            first = self.last(-1, next((k for k, b in enumerate(self.blocks) if not b.empty), 0) + 1)
            return first, self.blocks[max(0, first)].rank is None, "在文件的开头", its
        if re.search(rf"第\s*[\d{_DIGITS}]{{1,4}}\s*页", said) and not _QUOTED.search(said):
            raise Cannot(f"Word 文件里没有页码：哪段在第几页，要打开时才排。写「位置：「标题或者那段话里的几个字」后面」。{self.heads()}")
        quoted = _QUOTED.search(said)
        side = _SIDE.search(said if not quoted else said[quoted.end():] or "")
        before, behind = bool(side and side[1]) or bool(quoted and re.search(r"前|上", said[:quoted.start()])), bool(side and side[2])
        what = next(filter(None, quoted.groups())) if quoted else said[:side.start()] if side else said
        m = _NTH.match(said) if not quoted else None
        i = self.nth(m[1]) if m and (not said[m.end():] or _SIDE.fullmatch(said[m.end():])) else None
        if (t := _NTH_TABLE.search(said)) and not quoted:
            i = self.numbered(t[1]).at
        i = self.find(what if not m else said[:m.end()]) if i is None else i
        b = self.blocks[i]
        if b.rank is None:
            if b.rows is None and _NAMED.match(b.text) and not before:  # the name of a table, above it
                k = next((k for k in range(i + 1, len(self.blocks)) if not self.blocks[k].empty and not unit_line(self.blocks[k].text)), i)
                i = k if self.blocks[k].rows else i
            table = self.blocks[i].rows is not None
            words = f"在表格「{_said(self._table(i).name or b.text)}」" if table else f"在「{_said(b.text)}」"
            i = self.above(i) if table and before else self.below(i) if table else i
            return i, before, words + ("上下" if table else "前后")[not before] + "面", self.around(i)
        its = range(i, next((k for k in range(i + 1, len(self.blocks)) if self.blocks[k].rank is not None and self.blocks[k].rank <= b.rank), len(self.blocks)))
        if before:
            return i, True, f"在「{_said(b.text)}」前面", its
        stop = its.stop if behind else next((k for k in its[1:] if self.blocks[k].rank is not None), its.stop)
        k = self.last(i, stop)
        return k, False, f"在「{_said(b.text)}」" + ("下面" if k == i else "这一节的最后" if stop == its.stop else "下面、它的第一个小标题前面"), its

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
        line, place = placed(line)
        w = wish(line, True)
        if w is None or not w.kind:
            raise Cannot(f"没看出要画哪种图。写成「图表：柱形图，标题：各店销售额」，能画的有{KINDS}。")
        place = place or w.place
        at_table = _TABLE.fullmatch(re.sub(r"^(?:放?在|到|从)\s*", "", place)) if place else None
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
        at = self.edge(spot[0], spot[1])
        across, down = self.room(at)
        look = office_charts.paper_look(chart, across, down * 0.9, self.letters(), self.theme)
        chart.notes += office_charts.crowded(chart, look)
        self.edits.append((at, at, self.paragraph(chart, look, self.put(self.part, chart, look, book))))
        return f"加了图表{f'，{spot[2]}' if spot[2] else ''}：{chart.told()}。"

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
_PAGE = re.compile(rf"(?:(?:倒数)?第\s*([\d{_DIGITS}]{{1,4}})\s*(?:页|张(?!\s*(?:表|数据)))|\bP\s?(\d{{1,3}})\b|\bslide\s*(\d{{1,3}})\b|^\s*(\d{{1,3}})\s*页?\s*$)(?:\s*(?:幻灯片|PPT))?", re.I)
_LAYOUTS = tuple((k, re.compile(words, re.I)) for k, words in (("titleOnly", r"仅标题|只有标题|title\s*only"), ("obj", r"标题(?:和|与)内容|title\s*(?:and|&|\+)\s*content"),
                                                                ("title", r"标题幻灯片|封面|title\s*slide|cover"), ("secHead", r"节标题|章节|过渡|section|divider"), ("title", r"封底|结束|致谢|closing|thank")))  # those without a type have a name
_PAGE_NUMBER = re.compile(r"(<a:fld\b[^>]*\stype\s*=\s*[\"']slidenum[\"'][^>]*>(?:(?!</a:fld).)*?<a:t>)[^<]*<", re.S)  # what is shown until the program has counted again
_LAST = re.compile(r"(?:最后|末尾?)\s*(?:的)?一?(?:页|张)|最末页")
_COVER = re.compile(r"封面|首页|标题页")
_FRESH = re.compile(r"(?:新|另|单独|再)(?:开|建|加|增|起|做|放)*(?:一)?(?:页|张)|(?:加|插入?|新增)一?(?:页|张)|新的一?(?:页|张)")
_AFTER = re.compile(r"(?:之后|以后|后面?|后边)(?!的?(?:空白|位置))|[和与跟、到至].*(?:之间|中间)")
_BEFORE = re.compile(r"(?:之前|以前|前面?|前边)")
_SIDES = (("右", re.compile(r"右")), ("左", re.compile(r"左")), ("下", re.compile(r"下")), ("上", re.compile(r"上")))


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
                rows, title = one_head([[" ".join(office._slide_words(_kid(tc, "txBody"))) for tc in _kids(tr, "tc")] for tr in _kids(tbl, "tr")])
                if rows:
                    yield Table(rows, title or s.title, unit, i, s.title, page=f"第 {i + 1} 页")

    def pages(self) -> str:
        some = [f"第 {i} 页{f'「{_said(s.title, 20)}」' if s.title else ''}" for i, s in enumerate(self.slides, 1)]
        return f"这份 PPT 有 {len(some)} 页：{listed(some, 15)}。" if some else "这份 PPT 里一页也没有。"

    # ---------- where it goes ----------

    def spot(self, place: str) -> tuple[int | None, str, str]:
        """(which slide; after or before it on a new one, "" on itself; the side of it: 右 左 下 上)"""
        said, quoted = place.strip(), _QUOTED.search(place)
        rest = said[:quoted.start()] + said[quoted.end():] if quoted else said
        fresh, rest = bool(_FRESH.search(rest)), _FRESH.sub("", rest)
        n: int | None = None
        m = _PAGE.search(rest)
        if t := _NTH_TABLE.search(rest) if not m and not quoted else None:
            n, rest = self.numbered(t[1]).at + 1, rest[:t.start()] + "表格" + rest[t.end():]
        elif m:
            text = next(filter(None, m.groups()))
            n = next((i for i in range(1, len(self.slides) + 1) if text in (str(i), office.chinese_number(i))), 0)
            if not n:
                raise Cannot(f"没有{m[0].strip()}。{self.pages()}")
            n, rest = len(self.slides) + 1 - n if m[0].startswith("倒数") else n, rest[:m.start()] + rest[m.end():]
        elif _LAST.search(rest) or not quoted and rest.strip() not in ("后面", "后边") and _END.fullmatch(re.sub(r"^(?:请?放?在|到)", "", rest.strip())):
            n, rest = len(self.slides), _LAST.sub("", rest) if _LAST.search(rest) else "后面"
        elif _COVER.search(rest):
            n, rest = 1, _COVER.sub("", rest)
        elif quoted:
            n = self.find(next(filter(None, quoted.groups())))
        if n is None and not fresh and not re.fullmatch(r"[在放到的这那该张页个所原来表格数据对应空白地方处位置旁边面右左下上侧部半前后之以中间\s]*", rest):
            what = re.sub(r"^(?:放?在|到)?(?:讲|写着?|说|介绍|关于)?|(?:的?(?:这|那))?一?(?:页|张)?(?:的)?(?:之?[前后上下左右](?:面|边|侧|方)?|旁边|里面?)?$", "", rest)
            n, rest = self.find(what), rest[rest.find(what) + len(what):]
        table = bool(re.search(r"表", rest))
        new = "before" if _BEFORE.search(rest) else "after" if _AFTER.search(rest) or fresh else ""
        if new and not fresh and (table or n is None):  # 表格后面 is a place on the slide
            new, rest = "", rest + "下"
        side = "" if new else next((side for side, words in _SIDES if words.search(rest)), "")
        return n - 1 if n else None, new, side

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
        line, place = placed(line)
        w = wish(line, True)
        if w is None or not w.kind:
            raise Cannot(f"没看出要画哪种图。写成「图表：柱形图，标题：各店销售额」，能画的有{KINDS}。")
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
        held = s.page.empty() if not side else None
        at = held[1] if held else s.page.place(self.natural(chart), side)
        if at is None:
            raise Cannot(f"第 {s.number} 页{f'「{_said(s.title, 20)}」' if s.title else ''}没有空的地方放得下图，原来的内容不动。写「位置：第 {s.number} 页后面新开一页」，图就单独放一页。")
        nodes = _paired(s.root, s.xml)
        if held:
            s.page.without.add(id(held[0]))
            node = nodes[id(held[0])]
            start, end = node.start, node.end
        else:
            tree = nodes[id(_kid(s.root, "cSld", "spTree"))]
            start = end = next((k.start for k in tree.kids if k.name == "extLst"), tree.close)
        s.edits.append((start, end, self.frame(s, chart, book, at, held[0] if held else None)))
        s.page.more.append(at)
        where = s.page.where(at)
        other = f"（{side}{'边' if side in '左右' else '面'}没有空的地方）" if side and side not in where else ""
        return lambda: f"加了图表，在第 {self.now(s)} 页{where}{other}：{chart.told()}。"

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

    def on_a_new_one(self, chart: Chart, book: bytes, n: int, before: bool) -> Any:
        if not self.slides:
            raise Cannot("这份 PPT 里一页也没有，不知道照哪一页的样子新开。")
        like = self.slides[max(0, n)]
        if n == 0 and not before and len(self.slides) > 1:  # after a cover: it is to look like what follows
            like = self.slides[1]
        part = self.free(self.folder + "/slides/slide{}.xml")
        s, at = next((x for layout in self.layouts(like) if (x := self.fresh(part, like, layout, chart))[1] is not None), (None, None))
        if s is None:
            raise Cannot("照这份 PPT 的版式新开一页，也没有空的地方放得下图。请用户自己加一页空白的，再说放在那一页。")
        tree = _paired(s.root, s.xml)[id(_kid(s.root, "cSld", "spTree"))]
        s.edits.append((tree.close, tree.close, self.frame(s, chart, book, at)))
        self.types.append((part, "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"))
        self.after.setdefault(n - before, []).append(s)
        moved = n - before + 1 < len(self.slides)
        return lambda: f"新开了第 {self.now(s)} 页放图表{'，后面的页往后顺延' if moved else ''}：{chart.told()}。"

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
        return s, s.page.place(self.natural(chart))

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


def charts_into(data: bytes, charts: Any, copy: office_charts.Copy, track: bool = False) -> tuple[bytes, list[str]]:
    """The file with these charts in it, and what has become of each. office.Unreadable, Cannot: why not; then nothing is changed. copy: the chart of a line that names an Excel file."""
    lines = asked(charts)
    if not lines:
        raise Cannot("要画什么图？写一行「图表：柱形图，标题：各店销售额」。")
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
        return after, [x() if callable(x) else x for x in notes] + ["图里的数抄自文件里的表格，以后改了表格，图不会跟着变"] * f.of_table
    except (Cannot, office.Unreadable):
        raise
    except (*office.BROKEN, LookupError, AttributeError, TypeError, RecursionError) as e:
        log.info("no chart into this file", exc_info=True)
        raise office.Unreadable("文件坏了，改不了") from e
