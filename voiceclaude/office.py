"""Word, Excel and PowerPoint files as text, with nothing but the standard library: headings, lists with their numbers,
tables, comments and notes from a .docx, the rows of every sheet from an .xlsx, the slides of a .pptx.

What a file is, is decided by what is in it and not by its name: an ".xls" from a website is often a web page, and the old
kinds (.doc .xls .ppt, and .wps .et .dps of WPS) are told apart and refused with what to do about it."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import BinaryIO, Iterator
from xml.etree import ElementTree as ET

TYPES = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm", ".ppsx", ".potx"}
OLD_TYPES = {".doc": ".docx", ".wps": ".docx", ".xls": ".xlsx", ".et": ".xlsx", ".ppt": ".pptx", ".pps": ".pptx", ".dps": ".pptx"}
MAIN = {"word": "docx", "xl": "xlsx", "ppt": "pptx"}
MAX_PART = 80 * 1024 * 1024  # one part of the file, unpacked
MAX_COLUMNS = 60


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


def read(source: Path | str | bytes) -> str:
    """The whole file as text. Unreadable: with the reason."""
    what = kind(source)
    if what == "locked":
        raise Unreadable("有密码，打不开。请用户去掉密码再存一份")
    if what == "old":
        new = "" if isinstance(source, bytes) else OLD_TYPES.get(Path(source).suffix.lower(), "")
        raise Unreadable(f"是旧格式，读不了。请用户用 Word 或 WPS 打开，另存为 {new or '.docx / .xlsx / .pptx'}")
    if not what:
        raise Unreadable("不是完整的 Office 文件")
    try:
        with _file(source) as f, zipfile.ZipFile(f) as z:
            return {"docx": _docx, "xlsx": _xlsx, "pptx": _pptx}[what](_Pack(z))
    except (zipfile.BadZipFile, ET.ParseError, KeyError, EOFError, RuntimeError, NotImplementedError) as e:
        raise Unreadable(f"文件坏了，读不出来（{type(e).__name__}）") from e


# ---------- the package ----------

def _name(e: ET.Element) -> str:
    """The tag without its namespace: strict and transitional files differ only there."""
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def _get(e: ET.Element | None, name: str, default: str = "") -> str:
    """An attribute, whatever its namespace."""
    if e is not None:
        for k, v in e.attrib.items():
            if k.rsplit("}", 1)[-1] == name:
                return v
    return default


def _kid(e: ET.Element | None, *path: str) -> ET.Element | None:
    for name in path:
        e = next((c for c in e if _name(c) == name), None) if e is not None else None
    return e


def _kids(e: ET.Element | None, name: str) -> Iterator[ET.Element]:
    return (c for c in e if _name(c) == name) if e is not None else iter(())


class _Pack:
    def __init__(self, z: zipfile.ZipFile):
        self.z, self.names = z, set(z.namelist())
        self.main = next((t for kind_, t in self.rels("").values() if kind_ == "officeDocument"), "")

    def xml(self, name: str) -> ET.Element | None:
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
                target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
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
        self.comments = {_get(c, "id"): c for root in pack.related(part, "comments") for c in root}
        self.footnotes = {("footnote" if _name(n) == "footnote" else "endnote", _get(n, "id")): n
                          for k in ("footnotes", "endnotes") for root in pack.related(part, k) for n in root}
        self.edges = [root for k in ("header", "footer") for root in pack.related(part, k)]
        self.root = pack.xml(part)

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
            elif n in ("drawing", "pict", "object"):
                boxes = [b for b in c.iter() if _name(b) == "txbxContent"]
                words = " ".join(filter(None, (" ".join(self.blocks(b)).strip() for b in boxes[:1])))
                out.append(f"[{words}]" if words else "[图]")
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
        return int(_get(_kid(self.styles.get(sid), "name"), "val").lower() == "title")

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

    def blocks(self, e: ET.Element) -> list[str]:
        out: list[str] = []
        for c in e:
            n = _name(c)
            if n == "p":
                line = self.paragraph(c)
                if line.strip() or _kid(c, "pPr", "rPr", "del") is None:  # (a paragraph taken out, in a file with revisions)
                    out.append(line)
            elif n == "tbl":
                rows = []
                for tr in (r for r in c.iter() if _name(r) == "tr"):
                    cells = []
                    for tc in (x for y in tr for x in ([y] if _name(y) == "tc" else _kid(y, "sdtContent") or () if _name(y) == "sdt" else ())):
                        merged = _kid(tc, "tcPr", "vMerge")
                        cells.append("" if merged is not None and _get(merged, "val") != "restart" else " ".join(" ".join(self.blocks(tc)).split()))
                        cells += [""] * (int(_get(_kid(tc, "tcPr", "gridSpan"), "val", "1") or 1) - 1)
                    rows.append(cells)
                out += [""] + _table(rows) + [""]
            elif n in ("sdt", "sdtContent", "customXml", "ins", "moveTo", "smartTag"):
                out += self.blocks(c)
        return out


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


# ---------- Excel ----------

DATE_FORMATS = {*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)}  # the built-in ones, with the Chinese ones


def _is_date(code: str) -> bool:
    bare = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code)
    return bool(re.search(r"[ymdhs年月日]", bare, re.I)) and "General" not in code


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
    if 0 <= v < 1:
        return at.strftime("%H:%M:%S" if at.second else "%H:%M")
    return at.strftime("%Y-%m-%d") + (at.strftime(" %H:%M:%S" if at.second else " %H:%M") if v % 1 else "")


class _Book:
    def __init__(self, pack: _Pack):
        self.pack, self.root = pack, pack.xml(pack.main)
        self.since_1904 = _get(_kid(self.root, "workbookPr"), "date1904") in ("1", "true")
        self.strings = ["".join(t.text or "" for r in si for t in ([r] if _name(r) == "t" else _kids(r, "t") if _name(r) == "r" else ()))
                        for root in pack.related(pack.main, "sharedStrings") for si in _kids(root, "si")]
        styles = next(iter(pack.related(pack.main, "styles")), None)
        own = {_get(f, "numFmtId"): _get(f, "formatCode") for f in _kids(_kid(styles, "numFmts"), "numFmt")}
        self.formats = []
        for xf in _kids(_kid(styles, "cellXfs"), "xf"):
            fid = _get(xf, "numFmtId", "0")
            code = own.get(fid, "")
            self.formats.append("date" if (int(fid) in DATE_FORMATS if not code else _is_date(code)) else
                                "percent" if fid in ("9", "10") or re.sub(r'"[^"]*"', "", code).rstrip().endswith("%") else "")
        rels = pack.rels(pack.main)
        self.sheets = [(_get(s, "name"), rels.get(_get(s, "id"), ("", ""))[1], _get(s, "state")) for s in _kids(_kid(self.root, "sheets"), "sheet")]

    def value(self, c: ET.Element) -> str:
        kind_, v = _get(c, "t", "n"), _kid(c, "v")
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
        if how == "date":
            return _day(n, self.since_1904, "")
        if how == "percent":
            return f"{n * 100:.10g}%"
        return str(int(n)) if n == int(n) and abs(n) < 1e15 else f"{n:.15g}"

    def rows(self, part: str) -> Iterator[tuple[int, list[tuple[int, str, str]]]]:
        """(row number, [(column, value, formula)]), without the empty cells."""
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
                    value, formula = self.value(c), _kid(c, "f")
                    if value:
                        cells.append((col, value, "=" + formula.text if formula is not None and formula.text else ""))
                e.clear()
                if cells:
                    yield last, cells


def _xlsx(pack: _Pack) -> str:
    book, out = _Book(pack), []
    for name, part, state in book.sheets:
        rows = list(book.rows(part)) if "/worksheets/" in "/" + part else []
        out.append(f"## 表「{name}」" + ("（隐藏的）" if "idden" in state else "") + ("" if rows else "：空的"))
        if not rows:
            out.append("")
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
        out.append("")
    return _squeeze(out)


# ---------- PowerPoint ----------

def _pptx(pack: _Pack) -> str:
    root, rels, out = pack.xml(pack.main), pack.rels(pack.main), []
    slides = [rels.get(_get(s, "id") if len(s.attrib) < 2 else next((v for k, v in s.attrib.items() if k.endswith("}id")), ""), ("", ""))[1]
              for s in _kids(_kid(root, "sldIdLst"), "sldId")]
    for i, part in enumerate(slides, 1):
        slide = pack.xml(part)
        if slide is None:
            continue
        title, body, pictures = "", [], 0
        for shape in slide.iter():
            n = _name(shape)
            if n == "pic":
                pictures += 1
            elif n == "sp":
                words = _slide_words(_kid(shape, "txBody"))
                holder = _get(_kid(shape, "nvSpPr", "nvPr", "ph"), "type")
                if holder in ("title", "ctrTitle") and not title:
                    title = " ".join(words)
                elif holder not in ("sldNum", "dt", "ftr"):
                    body += words
            elif n == "tbl":
                body += _table([[" ".join(_slide_words(_kid(tc, "txBody"))) for tc in _kids(tr, "tc")] for tr in _kids(shape, "tr")])
        out.append(f"## 第 {i} 页" + (f"：{title}" if title else "") + ("（隐藏的）" if _get(slide, "show") == "0" else ""))
        out += body + ([f"[{pictures} 张图]"] if pictures else [])
        for notes in pack.related(part, "notesSlide"):
            said = [w for sp in notes.iter() if _name(sp) == "sp" and _get(_kid(sp, "nvSpPr", "nvPr", "ph"), "type") == "body" for w in _slide_words(_kid(sp, "txBody"))]
            if said:
                out.append("备注：" + " ".join(said))
        out.append("")
    return _squeeze(out)


def _slide_words(box: ET.Element | None) -> list[str]:
    """The paragraphs of one text box, indented as they are on the slide."""
    out = []
    for p in _kids(box, "p"):
        text = "".join("\n" if _name(r) == "br" else t.text or "" for r in p for t in ([r] if _name(r) == "br" else _kids(r, "t")))
        if text.strip():
            out.append("  " * int(_get(_kid(p, "pPr"), "lvl", "0") or 0) + " ".join(text.split("\n")))
    return out
