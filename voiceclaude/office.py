"""Word, Excel and PowerPoint files as text, with nothing but the standard library: headings, lists with their numbers,
tables, comments and notes from a .docx, the rows of every sheet from an .xlsx, the slides of a .pptx.

What a file is, is decided by what is in it and not by its name: an ".xls" from a website is often a web page, and the old
kinds (.doc .xls .ppt, and .wps .et .dps of WPS) are told apart and refused with what to do about it."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterator
from urllib.parse import unquote
from xml.etree import ElementTree as ET

TYPES = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm", ".ppsx", ".potx"}
OLD_TYPES = {".doc": ".docx", ".wps": ".docx", ".xls": ".xlsx", ".et": ".xlsx", ".ppt": ".pptx", ".pps": ".pptx", ".dps": ".pptx"}
MAIN = {"word": "docx", "xl": "xlsx", "ppt": "pptx"}
MAX_PART = 80 * 1024 * 1024  # one part of the file, unpacked
MAX_COLUMNS = 60
BROKEN = (ET.ParseError, ValueError, KeyError, OverflowError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError)  # what a damaged part of a file leads to


class Unreadable(ValueError):
    """Why this file cannot be read as text, for the user."""


def _file(source: Path | str | bytes) -> BinaryIO:
    return io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb")


def kind(source: Path | str | bytes) -> str:
    """"docx" / "xlsx" / "pptx" by its content; "old" (the binary kinds before 2007), "locked" (with a password), "" (none of these)."""
    with _file(source) as f:
        head = f.read(8)
        if head.startswith(b"\xd0\xcf\x11\xe0"):
            f.seek(0)
            return "locked" if "EncryptedPackage".encode("utf-16-le") in f.read(4 * 1024 * 1024) else "old"
    if not head.startswith(b"PK"):
        return ""
    try:
        with _file(source) as f, zipfile.ZipFile(f) as z:
            tops = {n.split("/", 1)[0] for n in z.namelist() if n.endswith(".xml")}
    except (zipfile.BadZipFile, OSError):
        return ""
    return next((k for top, k in MAIN.items() if top in tops), "")


def _binary(source: Path | str | bytes) -> bool:
    """Is it an .xlsb? It is packed like the others, with parts that are no XML."""
    with _file(source) as f, zipfile.ZipFile(f) as z:
        return "xl/workbook.bin" in z.namelist()


def readable(source: Path | str | bytes) -> str:
    """docx, xlsx or pptx. Unreadable: why it can be told from the outside that nothing can be read."""
    what = kind(source)
    if what == "locked":
        raise Unreadable("有密码，打不开。请用户去掉密码再存一份")
    if what == "old":
        new = "" if isinstance(source, bytes) else OLD_TYPES.get(Path(source).suffix.lower(), "")
        raise Unreadable(f"是旧格式，读不了。请用户用 {({'.xlsx': 'Excel', '.pptx': 'PowerPoint'}).get(new, 'Word')} 或 WPS 打开，另存为 {new or '.docx / .xlsx / .pptx'}")
    if not what:
        raise Unreadable("不是完整的 Office 文件")
    if what == "xlsx" and _binary(source):
        raise Unreadable("是二进制工作簿（.xlsb），读不了。请用户在 Excel 里另存为 .xlsx")
    return what


def read(source: Path | str | bytes) -> str:
    """The whole file as text. Unreadable: with the reason."""
    what = readable(source)
    try:
        with _file(source) as f, zipfile.ZipFile(f) as z:
            return {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx}[what](_Pack(z))
    except (zipfile.BadZipFile, zlib.error, ET.ParseError, KeyError, EOFError, RuntimeError, NotImplementedError) as e:
        raise Unreadable(f"文件坏了，读不出来（{type(e).__name__}）") from e


# ---------- the package ----------

class _Bare(dict):
    """Names without their namespaces, each worked out once: there are few of them, and a large table asks for them a million times."""

    def __missing__(self, name: Any) -> str:
        bare = name.rsplit("}", 1)[-1] if isinstance(name, str) else ""
        if len(self) < 10_000:
            self[name] = bare
        return bare


_BARE = _Bare()


def _name(e: ET.Element) -> str:
    """The tag without its namespace: strict and transitional files differ only there."""
    return _BARE[e.tag]


def _get(e: ET.Element | None, name: str, default: str = "") -> str:
    """An attribute, whatever its namespace."""
    if e is not None:
        for k, v in e.attrib.items():
            if _BARE[k] == name:
                return v
    return default


def _kid(e: ET.Element | None, *path: str) -> ET.Element | None:
    for name in path:
        for c in e if e is not None else ():
            if _BARE[c.tag] == name:
                e = c
                break
        else:
            return None
    return e


def _kids(e: ET.Element | None, name: str) -> Iterator[ET.Element]:
    return (c for c in e if _BARE[c.tag] == name) if e is not None else iter(())


def _called(i: zipfile.ZipInfo) -> str:
    """The name of a part. One that is not ASCII and does not say that it is UTF-8 has been read as MS-DOS wrote it: 商品图1.png, of files made by PHP and the like."""
    if not i.filename.isascii() and not i.flag_bits & 0x800:
        for code in ("utf-8", "gbk"):
            try:
                return i.filename.encode("cp437").decode(code)
            except UnicodeError:
                pass
    return i.filename


class _Pack:
    def __init__(self, z: zipfile.ZipFile):
        self.z, self.names = z, set(z.namelist())
        self.known: dict[str, str] = {}  # without capitals and escapes: what points to a part may write its name otherwise
        for i in z.infolist():
            self.known.setdefault(unquote(_called(i)).lower(), i.filename)
        self.main = next((t for kind_, t in self.rels("").values() if kind_ == "officeDocument"), "")

    def real(self, name: str) -> str:
        """This part as the file itself calls it; the name as it is when there is none."""
        return name if name in self.names else self.known.get(unquote(name).lower(), name)

    def xml(self, name: str) -> ET.Element | None:
        name = self.real(name)
        if name not in self.names:
            return None
        if self.z.getinfo(name).file_size > MAX_PART:
            raise Unreadable("太大了，读不了")
        return ET.fromstring(self.z.read(name))

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """What this part points to: {id: (kind, the other part)}."""
        folder, base = posixpath.split(part)
        root = self.xml(posixpath.join(folder, "_rels", base + ".rels"))
        out = {}
        for r in root if root is not None else ():
            target = _get(r, "Target")
            if _get(r, "TargetMode") != "External":
                target = target.replace("\\", "/")
                target = self.real(target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target)))
            out[_get(r, "Id")] = (_get(r, "Type").rsplit("/", 1)[-1], target)
        return out

    def related(self, part: str, what: str) -> list[ET.Element]:
        found = [self.xml(t) for k, t in self.rels(part).values() if k == what]
        return [x for x in found if x is not None]


# ---------- Word ----------

_DIGITS = "零一二三四五六七八九"


def chinese_number(n: int) -> str:
    """11 -> 十一, 105 -> 一百零五 (up to 9999)."""
    if not 0 < n < 10000:
        return str(n)
    out, zero = "", False
    for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        d, n = divmod(n, unit)
        if d:
            out += ("零" if zero and out else "") + _DIGITS[d] + name
            zero = False
        elif out:
            zero = True
    return out[1:] if out.startswith("一十") else out


def _roman(n: int) -> str:
    out = ""
    for v, s in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out, n = out + s, n - v
    return out


def _count(n: int, how: str) -> str:
    if how in ("upperLetter", "lowerLetter"):
        s = chr(65 + (n - 1) % 26) * ((n - 1) // 26 + 1)
        return s if how == "upperLetter" else s.lower()
    if how in ("upperRoman", "lowerRoman"):
        return _roman(n) if how == "upperRoman" else _roman(n).lower()
    if "chinese" in how.lower() or how in ("ideographDigital", "japaneseCounting", "taiwaneseCounting", "taiwaneseCountingThousand"):
        return chinese_number(n)
    if how.startswith("decimalEnclosedCircle") and n <= 20:
        return chr(0x245F + n)
    if how == "decimalZero":
        return f"{n:02d}"
    return str(n)


class _Numbers:
    """The numbers Word writes in front of paragraphs ("第三条", "1.2"): they are counted, not stored."""

    def __init__(self, numbering: ET.Element | None):
        plans = {_get(a, "abstractNumId"): a for a in _kids(numbering, "abstractNum")}
        self.levels: dict[str, dict[int, tuple[str, str, int]]] = {}
        self.plan: dict[str, str] = {}
        for num in _kids(numbering, "num"):
            nid, aid = _get(num, "numId"), _get(_kid(num, "abstractNumId"), "val")
            self.plan[nid] = aid
            levels = {int(_get(v, "ilvl", "0")): self._level(v) for v in _kids(plans.get(aid), "lvl")}
            for o in _kids(num, "lvlOverride"):
                i, own = int(_get(o, "ilvl", "0")), _kid(o, "lvl")
                if own is not None:
                    levels[i] = self._level(own)
                start = _get(_kid(o, "startOverride"), "val")
                if start.isdigit() and i in levels:
                    levels[i] = (*levels[i][:2], int(start))
                    self.plan[nid] = f"{aid}/{nid}"  # it counts for itself
            self.levels[nid] = levels
        self.now: dict[str, dict[int, int]] = {}

    @staticmethod
    def _level(v: ET.Element) -> tuple[str, str, int]:
        start = _get(_kid(v, "start"), "val", "1")
        return _get(_kid(v, "numFmt"), "val", "decimal"), _get(_kid(v, "lvlText"), "val"), int(start) if start.isdigit() else 1

    def next(self, nid: str, level: int) -> str:
        levels = self.levels.get(nid)
        if not levels or level not in levels:
            return ""
        how, text, _ = levels[level]
        now = self.now.setdefault(self.plan[nid], {})
        now[level] = now[level] + 1 if level in now else levels[level][2]
        for deeper in [i for i in now if i > level]:
            del now[deeper]
        if how == "bullet":
            return "-"
        if how == "none":
            return ""

        def fill(m: re.Match) -> str:
            i = int(m[1]) - 1
            return _count(now.setdefault(i, levels[i][2]) if i in levels else 1, levels[i][0] if i in levels else "decimal")
        return re.sub(r"%(\d)", fill, text)


class _Docx:
    def __init__(self, pack: _Pack):
        part = pack.main
        styles = next(iter(pack.related(part, "styles")), None)
        self.styles = {_get(s, "styleId"): s for s in _kids(styles, "style")}
        self.numbers = _Numbers(next(iter(pack.related(part, "numbering")), None))
        self.notes: list[str] = []
        self.revised = False
        self.drawn: list[str] = []  # the charts of the paragraph that is being read: their parts
        self.above: list[list[str]] = []  # the last table since the last heading
        self.comments = {_get(c, "id"): c for root in pack.related(part, "comments") for c in root}
        self.footnotes = {("footnote" if _name(n) == "footnote" else "endnote", _get(n, "id")): n
                          for k in ("footnotes", "endnotes") for root in pack.related(part, k) for n in root}
        self.edges = [root for k in ("header", "footer") for root in pack.related(part, k)]
        self.root, self.pack, self.rels = pack.xml(part), pack, pack.rels(part)

    def style(self, sid: str, *path: str) -> ET.Element | None:
        """A property of a style, its own or one it is based on."""
        for _ in range(12):
            s = self.styles.get(sid)
            if s is None:
                return None
            found = _kid(s, "pPr", *path)
            if found is not None:
                return found
            sid = _get(_kid(s, "basedOn"), "val")
        return None

    def inline(self, e: ET.Element) -> str:
        out = []
        for c in e:
            n = _name(c)
            if n == "t":
                out.append(c.text or "")
            elif n == "tab":
                out.append("\t")
            elif n in ("br", "cr"):
                out.append("\n")
            elif n == "noBreakHyphen":
                out.append("-")
            elif n in ("del", "moveFrom"):
                self.revised = True
            elif n == "sym":
                out.append(_symbol(_get(c, "font"), _get(c, "char")))
            elif n in ("drawing", "pict", "object"):
                boxed = {id(e) for b in _boxes(c) for e in b.iter()}  # (a chart in a text box is named among its words)
                charts = [self.rels[x][1] for e in c.iter() if _name(e) == "chart" and id(e) not in boxed and (x := _get(e, "id")) in self.rels]
                self.drawn += charts
                art = [self.pack.xml(self.rels.get(_get(e, "dm"), ("", ""))[1]) for e in c.iter() if _name(e) == "relIds"]
                words = " ".join(filter(None, (*(" ".join(self.blocks(b, inside=True)).strip() for b in _boxes(c)), *(w for x in art for w in _art_words(x)))))
                out.append(self.picture(words, bool(charts)))
            elif n == "AlternateContent":
                pick = _kid(c, "Choice")
                out.append(self.inline(pick if pick is not None else c))
            elif n == "commentReference" and _get(c, "id") in self.comments:
                note = self.comments[_get(c, "id")]
                out.append(self.note("批注", " ".join(self.blocks(note)), _get(note, "author")))
            elif n in ("footnoteReference", "endnoteReference"):
                note = self.footnotes.get((n[:-9], _get(c, "id")))
                if note is not None:
                    out.append(self.note("脚注" if n.startswith("foot") else "尾注", " ".join(self.blocks(note))))
            elif n in ("oMath", "oMathPara"):
                out.append("".join(t.text or "" for t in c.iter() if _name(t) == "t"))
            elif n not in ("pPr", "rPr", "instrText", "delText", "Fallback", "sdtPr"):
                if n in ("ins", "moveTo"):
                    self.revised = True
                out.append(self.inline(c))
        return "".join(out)

    def picture(self, words: str, charts: bool) -> str:
        return f"[{words}]" if words else "" if charts else "[图]"

    def note(self, what: str, text: str, who: str = "") -> str:
        mark = f"{what}{sum(x.startswith(what) for x in self.notes) + 1}"
        self.notes.append(f"{mark}{f'（{who}）' if who else ''}：{text.strip()}")
        return f"[{mark}]"

    def level(self, p: ET.Element) -> int:
        """1 to 9 for a heading (the title of the document counts as 1), 0 for text."""
        own = _kid(p, "pPr")
        sid = _get(_kid(own, "pStyle"), "val")
        outline = _get(_kid(own, "outlineLvl"), "val") or _get(self.style(sid, "outlineLvl"), "val")
        if outline.isdigit():
            return int(outline) + 1 if int(outline) < 9 else 0
        name = re.fullmatch(r"title|(?:heading|标题)\s?([1-9])", _get(_kid(self.styles.get(sid), "name"), "val").strip().lower())  # (some programs name the style and leave out its level)
        return int(name[1] or 1) if name else 0

    def numbered(self, p: ET.Element) -> tuple[str, int]:
        """Which numbering (or bullets) the paragraph belongs to, and how deep; ("", 0): none."""
        own = _kid(p, "pPr")
        num = _kid(own, "numPr")
        if num is None:
            num = self.style(_get(_kid(own, "pStyle"), "val"), "numPr")
        nid, level = _get(_kid(num, "numId"), "val"), _get(_kid(num, "ilvl"), "val", "0")
        return ("" if nid == "0" else nid), int(level) if level.isdigit() else 0

    def paragraph(self, p: ET.Element) -> str:
        text = self.inline(p).strip("\n")
        nid, level = self.numbered(p)
        mark = self.numbers.next(nid, level) if nid and text.strip() else ""
        head = self.level(p)
        if head and text.strip():
            return "#" * min(head, 6) + " " + (mark + " " if mark and mark != "-" else "") + " ".join(text.split("\n"))
        return ("  " * level if mark == "-" else "") + (mark + " " if mark else "") + text

    def rows(self, table: ET.Element) -> list[list[str]]:
        """The cells of a table, those that are merged with another one empty. What stands in a table in one of them is part of its words."""
        out = []
        for tr in _within(table, "tr"):
            cells = []
            for tc in _within(tr, "tc"):
                merged = _kid(tc, "tcPr", "vMerge")
                cells.append("" if merged is not None and _get(merged, "val") != "restart" else " ".join(" ".join(self.blocks(tc, True)).split()))
                cells += [""] * (int(_get(_kid(tc, "tcPr", "gridSpan"), "val", "1") or 1) - 1)
            out.append(cells)
        return out

    def blocks(self, e: ET.Element, inside: bool = False) -> list[str]:
        """Its paragraphs and tables. inside: in a cell of a table, in a text box."""
        out: list[str] = []
        for c in e:
            n = _name(c)
            if n == "p":
                before, self.drawn = self.drawn, []
                line = self.paragraph(c)
                charts, self.drawn = self.drawn, before
                if not inside and line.startswith("#") and self.level(c):
                    self.above = []
                line += "".join(_chart_named(self.pack, x) for x in charts) if inside else ""
                if line.strip() or not charts and _kid(c, "pPr", "rPr", "del") is None:  # (a paragraph taken out, in a file with revisions)
                    out.append(line)
                if charts and not inside:
                    out += ["", *(x for part in charts for x in _document_chart(self.pack, part, self.above)), ""]
            elif n == "tbl":
                rows = self.rows(c)
                self.above = self.above if inside else rows
                out += ["；".join("，".join(filter(None, r)) for r in rows)] if inside else [""] + _table(rows) + [""]
            elif n in ("sdt", "sdtContent", "customXml", "ins", "moveTo", "smartTag"):
                out += self.blocks(c, inside)
        return out


def _within(e: ET.Element, name: str) -> Iterator[ET.Element]:
    """The rows of a table, the cells of a row: also those in a content control or in a revision, not those of a table inside."""
    for c in e:
        if (n := _name(c)) == name:
            yield c
        elif n in ("sdt", "sdtContent", "customXml", "ins", "moveTo"):
            yield from _within(c, name)


def _boxes(e: ET.Element) -> Iterator[ET.Element]:
    """The text boxes of a drawing, each once: what is there for older programs says the same again."""
    for c in e:
        if (n := _name(c)) == "txbxContent":
            yield c
        elif n == "AlternateContent" and (pick := _kid(c, "Choice")) is not None:
            yield from _boxes(pick)
        else:
            yield from _boxes(c)


def _art_words(root: ET.Element | None) -> Iterator[str]:
    """What a SmartArt says, one after the other."""
    for p in root.iter() if root is not None else ():
        if _name(p) == "pt" and (words := " ".join("".join(t.text or "" for t in p.iter() if _name(t) == "t").split())):
            yield words


_TICKS = {("wingdings", 0xA8): "□", ("wingdings", 0x6F): "□", ("wingdings", 0x71): "□", ("wingdings", 0xFE): "☑", ("wingdings", 0xFD): "☒", ("wingdings", 0xFC): "✓", ("wingdings", 0xFB): "✗",
          ("wingdings 2", 0xA3): "□", ("wingdings 2", 0x2A): "□", ("wingdings 2", 0x52): "☑", ("wingdings 2", 0x54): "☒", ("wingdings 2", 0x53): "☒", ("wingdings 2", 0x50): "✓", ("wingdings 2", 0x4F): "✗"}


def _symbol(font: str, char: str) -> str:
    """A letter of a font of signs: the box that is ticked and the one that is not."""
    n = int(char, 16) if re.fullmatch(r"[0-9A-Fa-f]{1,4}", char) else 0
    return _TICKS.get((font.lower(), n & 0xFF)) or (chr(n) if n >= 0x20 and not 0xD800 <= n < 0xF900 else f"[符号 {char}]" if char else "")


def _table(rows: list[list[str]]) -> list[str]:
    width = max((len(r) for r in rows), default=0)
    out = ["| " + " | ".join(x.replace("|", "\\|") for x in r + [""] * (width - len(r))) + " |" for r in rows]
    return out[:1] + ["|" + " --- |" * width] + out[1:] if out else []


def _docx(pack: _Pack) -> str:
    d = _Docx(pack)
    body = _kid(d.root, "body")
    lines = d.blocks(body if body is not None else ET.Element("body"))
    edge = list(dict.fromkeys(t for root in d.edges for t in (" ".join(" ".join(d.blocks(root)).split()),) if re.search(r"\w", t) and not t.isdigit()))
    tail = ([""] + d.notes if d.notes else []) + (["", "页眉页脚：" + "；".join(edge)] if edge else []) + (
        ["", "（文中有修订，这里是接受全部修订以后的样子）"] if d.revised else [])
    return _squeeze(lines + tail)


def _squeeze(lines: list[str]) -> str:
    """At most one empty line in a row."""
    return re.sub(r"\n[ \t]*(?:\n[ \t]*)+\n", "\n\n", "\n".join(lines)).strip("\n") + "\n"


# ---------- charts ----------

_CHARTS = {"bar": "柱形图", "line": "折线图", "pie": "饼图", "ofPie": "复合饼图", "doughnut": "圆环图", "area": "面积图", "scatter": "散点图", "bubble": "气泡图", "radar": "雷达图", "stock": "股价图",
           "surface": "曲面图", "waterfall": "瀑布图", "treemap": "树状图", "sunburst": "旭日图", "funnel": "漏斗图", "boxWhisker": "箱形图", "clusteredColumn": "直方图", "regionMap": "地图"}
MAX_PLACES = 100  # so many rows are told of one chart
_KIND = rf"(?:百分比堆积|堆积)?(?:条形图|别的图|{'|'.join(_CHARTS.values())})"
CHART_LINE = re.compile(rf"图表：({_KIND}(?:＋{_KIND})*)(?=，|$)")  # what is read of a chart ends with this line,
CHART_REMARK = re.compile(r"（(?:(?:\d+ 行以后的|气泡的大小)没有列出|图上没有标名字的点，名字空着)）")  # and with one of these


def _points(e: ET.Element | None, since_1904: bool = False) -> tuple[list[str], str]:
    """The names or numbers that a part of a chart had when it was last drawn, and the cells they come from."""
    ref = next((x for x in e if _name(x) in ("strRef", "numRef", "multiLvlStrRef", "strLit", "numLit")), None) if e is not None else None
    if ref is None:
        return [], ""
    kept = next((x for x in ref if _name(x).endswith("Cache")), ref)
    code = "".join(x.text or "" for x in _kids(kept, "formatCode"))
    found, *over = ({int(_get(p, "idx", "0")): " ".join("".join(v.text or "" for v in _kids(p, "v")).split()) for p in _kids(level, "pt")} for level in [*_kids(kept, "lvl")] or [kept])
    texts = [found.get(i, "") for i in range(min(MAX_PLACES + 1, max([int(_get(_kid(kept, "ptCount"), "val", "0")), *(i + 1 for i in found)])))]
    for names in over:  # 2025年 over 上半年 and 下半年: it holds until the next one
        now = ""
        for i, x in enumerate(texts):
            now = names.get(i, now)
            texts[i] = f"{now} {x}".strip()
    out = []
    for text in texts:
        try:
            v = float(text) if _name(ref).startswith("num") else None
        except ValueError:
            v = None
        out.append(text if v is None else f"{v * 100:.10g}%" if code.endswith("%") else _span(v, _span_of(code)) if _span_of(code) else _day(v, since_1904, code) if _is_date(code) else
                   f"{v / its[0]:.{its[1]}f}" if (its := _scaled(code)) else f"{v:.15g}")
    return out, "".join(x.text or "" for x in _kids(ref, "f"))


def _rows(refs: list[str]) -> bool:
    """Is every series of a chart a row of its table? refs: the cells of each, '销售'!$B$2:$D$2."""
    at = [re.findall(r"\$?([A-Z]{1,3})\$?(\d+)", re.sub(r"'(?:[^']|'')*'!|[^,(!]*!", "", x)) for x in refs]
    if any(len(cells) > 1 for cells in at):
        return all(len({row for _, row in cells}) == 1 for cells in at)
    return len({col for cells in at for col, _ in cells}) == 1 < len(at)  # a cell each: one under the other


class Drawn(tuple):
    """What _chart says of a chart, and of the newer kinds a little more."""
    lines: list[str] = []  # 柱形图＋折线图: the series that are lines
    second = False  # and have an axis of their own
    points: list[str] = []  # 散点图: the names that stand at its points
    trend = False  # and a line through them
    of: list[str] = []  # and in a sheet the cells of its numbers, along and up, and of the first of these names
    marks = ""  # ，标签：城市: which column of its sheet they are, when a new chart would take another one
    unit = ""  # what its numbers are in, when that stands only at an axis

    def table(self) -> list[list[str]]:
        """Its numbers, with the names of the points in front."""
        return [["" if not i else x, *r] for i, (x, r) in enumerate(zip(["", *self.points], self[2]))] if self.points else self[2]


def _words(e: ET.Element | None) -> str:
    """What a title says, written there or taken from a cell."""
    return " ".join("".join(t.text or "" if _name(t) in ("t", "v") else " " * (_name(t) in ("p", "pt", "br")) for t in e.iter()).split()) if e is not None else ""


def _at_points(s: ET.Element) -> dict[int, str]:
    """The names at the points of a series, by the number of the point: written there, taken from a cell each, or from an area of cells, as Excel does it since 2013."""
    out = {int(_get(_kid(d, "idx"), "val", "0")): x for d in _kids(_kid(s, "dLbls"), "dLbl") if (x := _words(_kid(d, "tx"))) and "[" not in x}
    area = next((e for e in s.iter() if _name(e) == "dlblRangeCache"), None)
    return out | {int(_get(p, "idx", "0")): x for p in _kids(area, "pt") if (x := _words(p))}


def _chart(root: ET.Element | None) -> Drawn:
    """What a chart shows: its kind; its title; a table of its numbers, every series a column; the cells they come from; are its series rows there?"""
    kinds, names, rows, cells, refs = [], [], {}, [], []
    plots: list[tuple[str, int, list[str]]] = []  # each kind, with which series it begins, and its axes
    points: dict[int, str] = {}
    of: list[str] = []  # 散点图: the cells of what goes along the axis, of what goes up, and of the names at the points
    since_1904 = (since := _kid(root, "date1904")) is not None and _get(since, "val", "1") in ("1", "true")
    for e in root.iter() if root is not None else ():
        n = _name(e)
        if n.endswith("Chart") and _kid(e, "ser") is not None:  # barChart, lineChart …; filteredBarSeries holds those that are not drawn
            kind_ = _CHARTS.get(n[:-5].removesuffix("3D"), "别的图")
            kind_ = "条形图" if kind_ == "柱形图" and _get(_kid(e, "barDir"), "val") == "bar" else kind_
            kinds.append({"stacked": "堆积", "percentStacked": "百分比堆积"}.get(_get(_kid(e, "grouping"), "val"), "") + kind_)
            plots.append((kind_, len(names), [_get(x, "val") for x in _kids(e, "axId")]))
            for s in _kids(e, "ser"):
                points = _at_points(s) if (first_one := kind_ == "散点图" and not names) else {}
                said = _points(_kid(s, "tx"))[0]
                names.append(" ".join(said) or "".join(x.text or "" for x in _kids(_kid(s, "tx"), "v")).strip())
                own = next((x for x in s if _name(x) in ("cat", "xVal")), None)
                places, at = _points(own, since_1904)
                values, up = _points(next((x for x in s if _name(x) in ("val", "yVal")), None))
                cells += [x for x in (at, up) if x and x not in cells]
                refs += [up] if up else []
                of = [at, up, next((x.text or "" for k in s if _name(k) in ("dLbls", "extLst") for x in k.iter() if _name(x) == "f"), "")] if first_one else of
                apart = own is not None and _name(own) == "xVal" and [r[0] for _, r in sorted(rows.items())][:len(places)] != places  # points that have an x of their own
                first = max(rows, default=-1) + 1 if apart else 0
                for i in range(max(len(places), len(values))):
                    row = rows.setdefault(first + i, [""])
                    row[0] = row[0] or (places[i] if i < len(places) else "")
                    row += [""] * (len(names) - len(row)) + [values[i] if i < len(values) else ""]
        elif n == "series" and _get(e, "layoutId"):  # the kinds that came with Office 2016
            kinds.append(_CHARTS.get(_get(e, "layoutId"), "别的图"))
    words = _words(_kid(root, "chart", "title"))
    axes = {_get(_kid(e, "axId"), "val"): _words(_kid(e, "title")) for e in root.iterfind(".//{*}plotArea/{*}valAx")} if root is not None else {}
    below = axes.pop(plots[0][2][0], "") if [k for k, *_ in plots] == ["散点图"] and plots[0][2] else ""  # what its numbers along the axis are: that one is named first
    table = [[below, *names], *(r + [""] * (len(names) + 1 - len(r)) for _, r in sorted(rows.items()))] if any(any(r[1:]) for r in rows.values()) else []
    empty = {i for i, its in enumerate(zip(*table)) if i and not any(its)}  # a series that somebody has left without a name and numbers
    table = [[x for i, x in enumerate(r) if i not in empty] for r in table]
    out = Drawn(("＋".join(dict.fromkeys(kinds)) or "别的图", words, table, cells, _rows(refs)))
    if sorted(k for k, *_ in plots) in (["折线图", "柱形图"], ["折线图", "柱形图", "柱形图"], ["折线图", "折线图", "柱形图"]):
        ends = [*(n for _, n, _ in plots[1:]), len(names)]
        out.lines = [x for (k, n, _), end in zip(plots, ends) if k == "折线图" for x in names[n:end] if x]
        out.second = len({tuple(ids) for *_, ids in plots}) > 1
    out.trend = [k for k, *_ in plots] == ["散点图"] and any(_name(e) == "trendline" for e in root.iter())
    if points and len(table) > 1 and len(names) == 1:
        out.points = [points.get(i, "") for i in range(len(table) - 1)]
    out.of = of
    from .office_wish import is_unit, unit_of  # it needs this file
    units = {x if is_unit(x) else unit_of(x) for x in axes.values() if x} - {""}
    out.unit = units.pop() if len(units) == 1 and not any(unit_of(x) for x in (words, *names)) else ""
    return out


def charts_and_tables(raw: bytes) -> tuple[dict[str, tuple[str, str, list[list[str]], bytes]], list[list[list[str]]]]:
    """Of a document, or of slides: every chart (its kind, its title, its numbers with every series a column, and the part as it is), and the rows of every table."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        pack, charts, tables = _Pack(z), {}, []
        for n in z.namelist():
            if re.fullmatch(r"(?:word|ppt)/charts/chart\d+\.xml", n):
                try:
                    charts[n] = (*_chart(pack.xml(n))[:3], z.read(n))
                except BROKEN:
                    continue
            elif re.fullmatch(r"word/document\.xml|ppt/slides/\w+\.xml", n):
                tables += [[["".join(t.text or "" for t in c.iter() if _name(t) == "t").strip() for c in _kids(r, "tc")] for r in _kids(e, "tr")] for e in pack.xml(n).iter() if _name(e) == "tbl"]
    return charts, tables


def says(rows: list[list[str]], table: list[list[str]]) -> bool:
    """Does a table hold every number of a chart (table: every series a column), each in the row or the column of its name?"""
    from .office_choice import number_of  # it needs this file
    its = {(r[0], f"{number_of(x):.10g}") for r in table[1:] for x in r[1:] if number_of(x) is not None}
    if not its or len(rows) * max(map(len, rows), default=0) > 20_000:
        return False
    places, wide = {p for p, _ in its}, max(map(len, rows))
    lines = [*rows, *([r[c] if c < len(r) else "" for r in rows] for c in range(wide))]
    there = {(n, f"{v:.10g}") for line in lines if (names := places & {*line}) for x in line if (v := number_of(x)) is not None for n in names}
    return its <= there


def slide_ids(raw: bytes) -> list[str]:
    """What each slide is called inside of the file, whatever is on it, in their order."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        pack = _Pack(z)
        return [next((v for k, v in s.attrib.items() if not k.startswith("{")), "") for s in _kids(_kid(pack.xml(pack.main), "sldIdLst"), "sldId")]


NO_CHART = "[1 个图表，读不出来]"


def _slide_chart(pack: _Pack, part: str) -> list[str]:
    """As a table with the line under it that would make the chart again."""
    from . import office_choice  # it needs this file
    try:
        found = _chart(pack.xml(part))
        kind_, title, table, _, _ = found
        line = office_choice.again(kind_, title, table, found=found)
    except BROKEN:
        return [NO_CHART]
    more = [f"（{MAX_PLACES} 行以后的没有列出）"] * (len(table) > MAX_PLACES + 1) + ["（气泡的大小没有列出）"] * ("气泡" in kind_) + ["（图上没有标名字的点，名字空着）"] * ("" in found.points)
    return [*_table(found.table()[:MAX_PLACES + 1]), line, *more]


def _document_chart(pack: _Pack, part: str, above: list[list[str]]) -> list[str]:
    """In a document: only the line, under a table that says its numbers (above: its rows)."""
    from . import office_charts  # it needs this file
    lines = _slide_chart(pack, part)
    if above and lines != [NO_CHART]:
        found = _chart(pack.xml(part))
        if line := office_charts.again_from(*found[:3], above, found):
            return [line]
    return [f"{x}，不带表格" if x.startswith("图表：") else x for x in lines]


def _chart_named(pack: _Pack, part: str) -> str:
    """In a cell of a table: [柱形图「各店」]."""
    try:
        kind_, title, *_ = _chart(pack.xml(part))
    except BROKEN:
        return NO_CHART
    return f"[{kind_}{f'「{title}」' if title else ''}]"


def charts_on(pack: _Pack, part: str) -> Iterator[tuple[ET.Element | None, tuple | None]]:
    """The charts of a sheet: (where it stands, what _chart says of it). Without the second when it cannot be read, without both when that is so for all that lies on the sheet."""
    for drawing in [t for k, t in pack.rels(part).values() if k == "drawing"]:
        try:
            root, rels = pack.xml(drawing), pack.rels(drawing)
        except BROKEN:
            yield None, None
            continue
        for anchor in root if root is not None else ():
            for e in anchor.iter():
                if _name(e) == "chart" and _get(e, "id") in rels:
                    try:
                        found = _chart(pack.xml(rels[_get(e, "id")][1]))
                    except BROKEN:
                        found = None
                    yield anchor, found


_FIRST_CELL = re.compile(r"(?:'((?:[^']|'')*)'|([^,(!']+))!\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?\d+)?")


def _by_its_sheet(found: Drawn, grid: Callable[[str], dict[int, dict[int, str]]]) -> None:
    """Of a 散点图: what stands over the numbers along its axis, when the axis does not say it; and which column its points are called by, when it is not the first that holds words."""
    from .office_choice import number_of, two_of  # it needs this file
    along, up, names = [_FIRST_CELL.match(x) for x in found.of] if len(found.of) == 3 else [None] * 3
    if along is None or up is None or any(m[5] not in (None, m[3]) for m in (along, up)):
        return
    rows, top, (x, y) = grid(along[1].replace("''", "'") if along[1] else along[2]), int(along[4]), [column_number(m[3]) for m in (along, up)]
    word = lambda s: bool(s) and number_of(s) is None
    head, own = ({c: " ".join(v.split()) for c, v in rows.get(r, {}).items()} for r in (top - 1, top))
    for i, c in ((0, x), (1, y)):
        if found[2] and (not i or len(found[2][0]) == 2) and not found[2][0][i] and word(head.get(c, "")):
            found[2][0][i] = head[c]
    first, last = min(x, y), max(x, y)
    while own.get(first - 1):
        first -= 1
    while own.get(last + 1):
        last += 1
    words = [c for c in range(first, last + 1) if c not in (x, y) and word(own.get(c, ""))]
    at = column_number(names[3]) if names else -1
    if not any(found.points):
        found.marks = "，标签：无" * bool(words)
        if not found[2] and len(found[3]) == 2 and word(head.get(x, "")) and word(head.get(y, "")):  # a chart that keeps no numbers, as openpyxl writes it
            found.marks = two_of([head[x], head[y]])[0] + found.marks
    elif at != next(iter(words), -1) and word(head.get(at, "")):
        found.marks = f"，标签：{head[at]}"


def _sheet_charts(pack: _Pack, part: str, sheet: str, grid: Callable[[str], dict[int, dict[int, str]]] = lambda name: {}) -> list[str]:
    from . import office_choice  # it needs this file
    out = []
    for anchor, found in charts_on(pack, part):
        if found is None:
            out.append("[这张表上的图，读不出来]" if anchor is None else NO_CHART)
            continue
        what, title, table, cells, across = found
        if what == "散点图":
            _by_its_sheet(found, grid)
        out.append(office_choice.again(what, title, table, named=True, across=across, found=found) + ("" if table else found.marks))
        of = "、".join(re.sub(r"\$", "", x).replace("'" + sheet.replace("'", "''") + "'!", "").replace(f"{sheet}!", "") for x in cells)
        at = _kid(anchor, "from")
        where = "".join(x.text or "" for x in _kids(at, "col")), "".join(x.text or "" for x in _kids(at, "row"))
        place = f"在 {column_name(int(where[0]))}{int(where[1]) + 1}" if all(x.isdecimal() for x in where) else ""
        if place or of:
            out.append("（这张图" + "，".join(x for x in (place, f"用的是 {of}" if of else "") if x) + "）")
    return out


# ---------- Excel ----------

DATE_FORMATS = {*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)}  # the built-in ones, with the Chinese ones
CODES = {"1": "0", "2": "0.00", "3": "#,##0", "4": "#,##0.00", "5": '"¥"#,##0', "6": '"¥"#,##0', "7": '"¥"#,##0.00', "8": '"¥"#,##0.00', "9": "0%", "10": "0.00%", "11": "0.00E+00", "14": "yyyy/m/d", "15": "d-mmm-yy",
         "16": "d-mmm", "17": "mmm-yy", "18": "h:mm AM/PM", "19": "h:mm:ss AM/PM", "20": "h:mm", "21": "h:mm:ss", "22": "yyyy/m/d h:mm", "31": 'yyyy"年"m"月"d"日"', "32": 'h"时"mm"分"', "33": 'h"时"mm"分"ss"秒"',
         "37": "#,##0", "38": "#,##0", "39": "#,##0.00", "40": "#,##0.00", "41": "#,##0", "42": '"¥"#,##0', "43": "#,##0.00", "44": '"¥"#,##0.00', "45": "mm:ss", "46": "[h]:mm:ss", "47": "mm:ss", "49": "@",
         "55": 'yyyy"年"m"月"', "56": 'm"月"d"日"', "57": 'yyyy"年"m"月"', "58": 'm"月"d"日"'}  # those of them that a file only names by their number, as a Chinese Office writes them


def _span_of(code: str) -> str:
    """"h" for [h]:mm, hours that go on after 24; "m" for [mm]:ss, minutes that do; "" for all others."""
    m = re.search(r"\[(?:h+|m+|s+)\]", re.sub(r'"[^"]*"|\\.', "", code), re.I)
    return ("h" if m[0][1] in "hH" else "m") if m else ""


def _is_date(code: str) -> bool:
    bare = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code)
    return bool(re.search(r"[ymdhs年月日]|aaa", bare, re.I)) and "General" not in code


def _scaled(code: str) -> tuple[int, int] | None:
    """What a cell shows of a larger number: 0!.0, and 0"."0000 make 123.5 and 123.4567 of 1234567 (万), #,##0, makes 1,235 of it. (it is divided by so much, places after the point); None for all others."""
    first = re.sub(r'(?<=[0#?])(?:"\."|[!\\]\.)(?=[0#?])', "\0", re.sub(r"\[[^\]]*\]|_.|\*.", "", code.split(";")[0]))  # a point that is only drawn
    first = re.sub(r'"[^"]*"|[!\\].', "", first)
    m = re.search(r"[0#?](?:[0#?,]*[0#?])?(?:\.([0#?]*)|\0([0#?]+))?(,*)", first)
    if not m or not (m[2] or m[3]) or re.search(r"[%eE/]", first):
        return None
    return 1000 ** len(m[3]) * 10 ** len(m[2] or ""), len(m[2] or m[1] or "")


def column_name(i: int) -> str:
    """0 -> A, 26 -> AA"""
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def column_number(ref: str) -> int:
    """"AA12" -> 26"""
    n = 0
    for c in re.match(r"[A-Za-z]*", ref)[0].upper():
        n = n * 26 + ord(c) - 64
    return n - 1


def _day(v: float, since_1904: bool, code: str) -> str:
    try:
        at = datetime(1904, 1, 1) + timedelta(days=v) if since_1904 else datetime(1899, 12, 30) + timedelta(days=v if v >= 60 else v + 1)
    except OverflowError:
        return f"{v:g}"
    at = (at + timedelta(microseconds=500000)).replace(microsecond=0)
    if re.search("aaa", bare := re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code), re.I) and not re.search("[ymdhs]", bare, re.I):
        return "星期" + "一二三四五六日"[at.weekday()]
    if 0 <= v < 1:
        return at.strftime("%H:%M:%S" if at.second else "%H:%M")
    return at.strftime("%Y-%m-%d") + (at.strftime(" %H:%M:%S" if at.second else " %H:%M") if v % 1 else "")


def _span(v: float, unit: str) -> str:
    """2.25 days -> 54:00, in minutes 3240:00"""
    n = round(abs(v) * 86400)
    return "-" * (v < 0) + (f"{n // 60}:{n % 60:02}" if unit == "m" else f"{n // 3600}:{n // 60 % 60:02}" + (f":{n % 60:02}" if n % 60 else ""))


class _Book:
    def __init__(self, pack: _Pack):
        self.pack, self.root = pack, pack.xml(pack.main)
        self.since_1904 = _get(_kid(self.root, "workbookPr"), "date1904") in ("1", "true")
        self.stale = _get(_kid(self.root, "calcPr"), "fullCalcOnLoad") in ("1", "true")  # all is to be worked out anew
        self.strings = ["".join(t.text or "" for r in si for t in ([r] if _name(r) == "t" else _kids(r, "t") if _name(r) == "r" else ()))
                        for root in pack.related(pack.main, "sharedStrings") for si in _kids(root, "si")]
        styles = next(iter(pack.related(pack.main, "styles")), None)
        own = {_get(f, "numFmtId"): _get(f, "formatCode") for f in _kids(_kid(styles, "numFmts"), "numFmt")}
        self.formats, self.codes = [], []  # what the numbers of a style are, and how they are written
        for xf in _kids(_kid(styles, "cellXfs"), "xf"):
            fid = _get(xf, "numFmtId", "0")
            code = own.get(fid, "")
            self.codes.append(code or CODES.get(fid, ""))
            span = _span_of(code) if code else "h" if fid == "46" else ""
            self.formats.append("span " + span if span else "date" if (int(fid) in DATE_FORMATS if not code else _is_date(code)) else
                                "up " * bool(re.match(r"\\?\+", code)) + "percent" * (fid in ("9", "10") or "%" in re.sub(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.', "", code).split(";")[0]))
        rels = pack.rels(pack.main)
        self.sheets = [(_get(s, "name"), rels.get(_get(s, "id"), ("", ""))[1], _get(s, "state")) for s in _kids(_kid(self.root, "sheets"), "sheet")]

    def result(self, c: ET.Element) -> ET.Element | None:
        """What the cell holds, or what its formula came out as; not the 0 that some programs (XlsxWriter) write beside every formula, since they do not work them out."""
        v = _kid(c, "v")
        return None if v is not None and self.stale and (v.text or "").strip() == "0" and _kid(c, "f") is not None and _get(c, "t", "n") == "n" else v

    def value(self, c: ET.Element) -> str:
        kind_, v = _get(c, "t", "n"), self.result(c)
        text = (v.text or "") if v is not None else ""
        if kind_ == "s":
            return self.strings[int(text)] if text.isdigit() and int(text) < len(self.strings) else ""
        if kind_ == "inlineStr":
            return "".join(t.text or "" for t in c.iter() if _name(t) == "t")
        if kind_ == "b":
            return "TRUE" if text == "1" else "FALSE"
        if kind_ != "n" or not text:
            f = _kid(c, "f")
            return text or ("=" + f.text if f is not None and f.text else "")
        try:
            n, s = float(text), _get(c, "s", "0")
        except ValueError:
            return text
        how = self.formats[int(s)] if s.isdigit() and int(s) < len(self.formats) else ""
        if how.startswith("span"):
            return _span(n, how[5:])
        if how == "date":
            return _day(n, self.since_1904, self.codes[int(s)])
        up = "+" * (how.startswith("up ") and n > 0)  # it is shown with its sign: +5.2%
        if how.endswith("percent"):
            return up + f"{n * 100:.10g}%"
        return up + (str(int(n)) if n == int(n) and abs(n) < 1e15 else f"{n:.15g}")

    def rows(self, part: str) -> Iterator[tuple[int, list[tuple[int, str, str]]]]:
        """(row number, [(column, value, formula)]), without the empty cells."""
        for n, row in self.cells(part):
            cells = []
            for col, c in row:
                value, formula = self.value(c), _kid(c, "f")
                if value:
                    cells.append((col, value, "=" + formula.text if formula is not None and formula.text else ""))
            if cells:
                yield n, cells

    def cells(self, part: str) -> Iterator[tuple[int, list[tuple[int, ET.Element]]]]:
        """(row number, [(column, the cell as it stands in the file)])"""
        if part not in self.pack.names:
            return
        if self.pack.z.getinfo(part).file_size > 6 * MAX_PART:
            raise Unreadable("太大了，读不了")
        last = 0
        with self.pack.z.open(part) as f:
            for _, e in ET.iterparse(f):
                if _name(e) != "row":
                    continue
                last = int(_get(e, "r") or last + 1)
                cells, col = [], -1
                for c in _kids(e, "c"):
                    col = column_number(_get(c, "r")) if _get(c, "r") else col + 1
                    cells.append((col, c))
                yield last, cells
                e.clear()


def _xlsx(pack: _Pack) -> str:
    book, out = _Book(pack), []
    held: dict[str, list] = {}

    def read(name: str) -> list[tuple[int, list[tuple[int, str, str]]]]:
        part = next((part for n, part, _ in book.sheets if n == name), "")
        held[name] = held[name] if name in held else list(book.rows(part)) if "/worksheets/" in "/" + part else []
        return held[name]
    for name, part, state in book.sheets:
        rows = read(name)
        charts = _sheet_charts(pack, part, name, lambda name: {n: {c: value for c, value, _ in cells} for n, cells in read(name)})
        out.append(f"## 表「{name}」" + ("（隐藏的）" if "idden" in state else "") + ("" if rows or charts else "：空的"))
        if not rows:
            out += [*charts, ""]
            continue
        width = min(MAX_COLUMNS, 1 + max(c for _, cells in rows for c, _, _ in cells))
        lines = [["行"] + [column_name(i) for i in range(width)]]
        formulas = []
        for n, cells in rows:
            line = [""] * width
            for col, value, formula in cells:
                if col < width:
                    line[col] = " ".join(value.split())
                if formula and value != formula:
                    formulas.append(f"{column_name(col)}{n} {formula}")
            lines.append([str(n)] + line)
        out += _table(lines)
        if formulas:
            out.append("公式：" + "；".join(formulas[:40]) + (f"；还有 {len(formulas) - 40} 个" if len(formulas) > 40 else ""))
        if 1 + max(c for _, cells in rows for c, _, _ in cells) > width:
            out.append(f"（{column_name(width - 1)} 列以后的没有列出）")
        out += [*charts, ""]
    return _squeeze(out)


# ---------- PowerPoint ----------

FOOT = "每页下面的字："  # the last line, when there is something

def _pptx(pack: _Pack) -> str:
    root, rels, out, foot = pack.xml(pack.main), pack.rels(pack.main), [], {}
    drawn: dict[str, list[str]] = {}  # several may show the same chart
    slides = [rels.get(_get(s, "id") if len(s.attrib) < 2 else next((v for k, v in s.attrib.items() if k.endswith("}id")), ""), ("", ""))[1]
              for s in _kids(_kid(root, "sldIdLst"), "sldId")]
    for i, part in enumerate(slides, 1):
        slide = pack.xml(part)
        if slide is None:
            continue
        title, body, pictures, its = "", [], 0, pack.rels(part)
        apart = lambda some: [""] * bool(body and body[-1].startswith("|") and some[0].startswith("|")) + some  # two tables, not one
        twice = {x for e in slide.iter() if _name(e) == "AlternateContent" and any(_name(c) == "chart" for c in e.iter()) for old in _kids(e, "Fallback") for x in old.iter()}
        for shape in slide.iter():
            n = _name(shape)
            if shape in twice:  # a picture of the chart, for programs that do not know its kind
                continue
            elif n == "pic":
                pictures += 1
            elif n == "sp":
                words = _slide_words(_kid(shape, "txBody"))
                holder = _get(_kid(shape, "nvSpPr", "nvPr", "ph"), "type")
                if holder in ("title", "ctrTitle") and not title:
                    title = " ".join(words)
                elif holder == "ftr":  # on every page the same
                    foot.update(dict.fromkeys(words))
                elif holder not in ("sldNum", "dt"):
                    body += words
            elif n == "tbl":
                body += apart(_table([[" ".join(_slide_words(_kid(tc, "txBody"))) for tc in _kids(tr, "tc")] for tr in _kids(shape, "tr")]) or [""])
            elif n == "chart" and _get(shape, "id") in its:
                chart = its[_get(shape, "id")][1]
                drawn[chart] = drawn[chart] if chart in drawn else _slide_chart(pack, chart)
                body += apart(drawn[chart])
        out.append(f"## 第 {i} 页" + (f"：{title}" if title else "") + ("（隐藏的）" if _get(slide, "show") == "0" else ""))
        body += [w for art in pack.related(part, "diagramData") for w in _art_words(art)]
        out += body + ([f"[{pictures} 张图]"] if pictures else [])
        for notes in pack.related(part, "notesSlide"):
            said = [w for sp in notes.iter() if _name(sp) == "sp" and _get(_kid(sp, "nvSpPr", "nvPr", "ph"), "type") == "body" for w in _slide_words(_kid(sp, "txBody"))]
            if said:
                out.append("备注：" + " ".join(said))
        out.append("")
    return _squeeze(out + ([FOOT + "；".join(foot)] if foot else []))


def _slide_words(box: ET.Element | None) -> list[str]:
    """The paragraphs of one text box, indented as they are on the slide."""
    out = []
    for p in _kids(box, "p"):
        text = "".join("\n" if _name(r) == "br" else t.text or "" for r in p for t in ([r] if _name(r) == "br" else _kids(r, "t")))
        if text.strip():
            out.append("  " * int(_get(_kid(p, "pPr"), "lvl", "0") or 0) + " ".join(text.split("\n")))
    return out
