"""Changes words in a Word or PowerPoint file and cells in an Excel file that somebody else made. The document is not
read in and written out again: the few places in its XML that change are replaced, and every other byte stays, so its
layout, pictures, comments and macros are as they were."""
from __future__ import annotations

import difflib
import functools
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator
from xml.sax.saxutils import unescape

from . import office
from .office_choice import only_these
from .office_make import DATE, MOMENT, PERCENT, PERCENT2, PLAIN, UP_PERCENT, UP_PERCENT2, cell, esc, split_row

AUTHOR = "voice-claude"


class _Node:
    """An element, by where it is in the text: start tag [start, inner), end tag [close, end)."""
    __slots__ = ("name", "start", "inner", "close", "end", "kids", "up")

    def __init__(self, name: str, start: int, inner: int, up: "_Node | None"):
        self.name, self.start, self.inner, self.close, self.end, self.up = name, start, inner, inner, inner, up
        self.kids: list[_Node] = []

    def kid(self, *path: str) -> "_Node | None":
        n: _Node | None = self
        for name in path:
            n = next((k for k in n.kids if k.name == name), None) if n else None
        return n

    def all(self, name: str):
        for k in self.kids:
            if k.name == name:
                yield k
            yield from k.all(name)


_TAG = re.compile(r"<(?:!--.*?-->|\?.*?\?>|!\[CDATA\[.*?\]\]>|(/?)([\w:.\-]+)((?:\s+[\w:.\-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>)", re.S)


def _tree(xml: str) -> _Node:
    root = at = _Node("", 0, 0, None)
    for m in _TAG.finditer(xml):
        if m[2] is None:
            continue
        if m[1]:
            at.close, at.end = m.start(), m.end()
            at = at.up
            if at is None:
                raise office.Unreadable("文件坏了，改不了")
        else:
            n = _Node(m[2].rpartition(":")[2], m.start(), m.end(), at)
            at.kids.append(n)
            if not m[4]:
                at = n
    if at is not root:
        raise office.Unreadable("文件坏了，改不了")
    return root


def _attr(xml: str, n: _Node, name: str, default: str = "") -> str:
    m = re.search(rf"[\s:]{name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", xml[n.start:n.inner])
    return unescape(m[1] if m[1] is not None else m[2], {"&quot;": '"', "&apos;": "'"}) if m else default


def _plain(s: str) -> str:
    return re.sub(r"&#(x[0-9a-fA-F]+|\d+);", lambda m: chr(int(m[1][1:], 16) if m[1][0] == "x" else int(m[1])), unescape(s, {"&quot;": '"', "&apos;": "'"}))


def _put(xml: str, edits: list[tuple[int, int, str]]) -> str:
    """The text with [start, end) replaced, for each of them; they do not overlap."""
    out, at = [], 0
    for start, end, new in sorted(edits, key=lambda e: (e[0], e[1])):
        assert start >= at, "two changes in one place"
        out += [xml[at:start], new]
        at = end
    return "".join(out) + xml[at:]


def now() -> str:
    """The time of a change that is marked."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _AsItWas(zipfile.ZipInfo):
    """An entry whose name is not ASCII and does not say so: it is written back as it stood there, or what points to it finds nothing."""
    __slots__ = ()

    def _encodeFilenameFlags(self) -> tuple[bytes, int]:
        return self.filename.encode("cp437"), self.flag_bits & ~0x800


def rezipped(data: bytes, changed: dict[str, str | bytes | None]) -> bytes:
    """The same package with some parts replaced (None: left out), and new ones at its end; everything else as it is, in its order."""
    out = io.BytesIO()
    raw = lambda name: x if isinstance(x := changed[name], bytes) else x.encode("utf-8")
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for info in old.infolist():
            if changed.get(info.filename, "") is None:
                continue
            body = raw(info.filename) if info.filename in changed else old.read(info)
            if not info.filename.isascii() and not info.flag_bits & 0x800:
                info.__class__ = _AsItWas
            new.writestr(info, body)
        there = {*old.namelist()}
        for name in (n for n in changed if n not in there):
            new.writestr(zipfile.ZipInfo(name), raw(name), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def _opened(data: bytes, wanted: tuple[str, ...]) -> tuple[zipfile.ZipFile, str]:
    what = office.kind(data)
    if what not in wanted or what == "xlsx" and office._binary(data):
        office.read(data)  # says why, for one that cannot be read at all
        raise office.Unreadable("不是 " + " / ".join(wanted))
    z = zipfile.ZipFile(io.BytesIO(data))
    if any(n.startswith("_xmlsignatures/") for n in z.namelist()):
        raise office.Unreadable("有数字签名，一改签名就失效。请用户先另存一份没有签名的")
    return z, what


def _xml(z: zipfile.ZipFile, name: str) -> str:
    raw = z.read(name)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise office.Unreadable("编码少见，改不了") from e


# ---------- words ----------

# left out when looking for words: what was deleted, field codes, and the copy for Word 2007
_NOT_TEXT = {"pPr", "rPr", "del", "moveFrom", "Fallback", "instrText", "delText", "drawing", "pict", "object", "fld", "endParaRPr"}
_MARKS = re.compile(r"\s*(?:(?:#{1,6}|[-•]|第[一二三四五六七八九十百千零\d]+[条章节款项]|[（(]?[一二三四五六七八九十\d]{1,4}[）).、]|\d+(?:\.\d+)+)\s+)+")
_NOTES = re.compile(r"\[(?:批注|脚注|尾注)\d+\]")
_SMALL = "这一格里还有一张小表（写成 甲，1；乙，2 的那些）：改字就只写要改的那几个字，一次改一处；加行、删行就照它自己的行写：| 甲 | 1 |。"
_HELD = re.compile(r"\[[^\[\]\n]*\]")  # a picture, and what is written in it
_PAGE = re.compile(rf"^(?:## 第 \d+ 页(?:：|$)|备注：|{office.FOOT})|(?<=.)（隐藏的）$", re.M)
_WORDS = re.compile(r"\d[\d,.]*\d|[A-Za-z]+|\s+|.", re.S)


@dataclass
class _Piece:
    run: _Node | None  # None: a line break of its own (PowerPoint)
    node: _Node
    text: str
    at: int  # where it begins in the paragraph


class _Paragraph:
    def __init__(self, xml: str, node: _Node):
        self.node, self.pieces = node, []
        self.text = ""
        self._walk(xml, node, None)

    def _walk(self, xml: str, n: _Node, run: _Node | None) -> None:
        for c in n.kids:
            if c.name == "p" or c.name in _NOT_TEXT:
                continue
            text = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}.get(c.name) if run is not None or c.name == "br" else None
            if c.name == "t" and run is not None:
                text = _plain(xml[c.inner:c.close])
            elif c.name == "sym" and run is not None:
                text = office._symbol(_attr(xml, c, "font"), _attr(xml, c, "char"))
            if text is not None:
                self.pieces.append(_Piece(run, c, text, len(self.text)))
                self.text += text
            else:
                self._walk(xml, c, c if c.name == "r" else run)


def differences(old: str, new: str) -> list[tuple[int, int, str]]:
    """What turns old into new, word by word: [(start, end, text)] in old. Few enough to read: one change when most is new."""
    a, b = _WORDS.findall(old), _WORDS.findall(new)
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    at = [0]
    for w in a:
        at.append(at[-1] + len(w))
    ops = [(at[i1], at[i2], "".join(b[j1:j2])) for tag, i1, i2, j1, j2 in m.get_opcodes() if tag != "equal"]
    if len(ops) > 1 and m.ratio() < 0.5:
        lead = 0
        while lead < min(len(a), len(b)) and a[lead] == b[lead]:
            lead += 1
        tail = 0
        while tail < min(len(a), len(b)) - lead and a[-1 - tail] == b[-1 - tail]:
            tail += 1
        ops = [(at[lead], at[len(a) - tail], "".join(b[lead:len(b) - tail]))]
    return ops


_Letter = tuple[_Paragraph | None, int, str]  # which paragraph, where in it, what; None: the reader put it there


def _inside(e: _Node, name: str) -> Iterator[_Node]:
    """office._within, here."""
    for k in e.kids:
        if k.name == name:
            yield k
        elif k.name in ("sdt", "sdtContent", "customXml", "ins", "moveTo"):
            yield from _inside(k, name)


def _topmost(e: _Node, name: str) -> Iterator[_Node]:
    for k in e.kids:
        if k.name == name:
            yield k
        else:
            yield from _topmost(k, name)


class _Words:
    """One part of a .docx or .pptx, and what is to change in it."""

    def __init__(self, xml: str, what: str, track: bool):
        self.xml, self.track, self.slides = xml, track, what == "pptx"
        self.root = _tree(xml)
        self.paragraphs = [_Paragraph(xml, n) for n in self.root.all("p") if not self._dead(n)]
        self.of = {p.node.start: p for p in self.paragraphs}
        self.edits: list[tuple[int, int, str]] = []
        self.gone: list[_Node] = []  # paragraphs taken out
        self.next_id = max((int(x) for x in re.findall(r"\bw:id=\"(\d{1,9})\"", xml)), default=0) + 1 if track else 0
        self.when = now()

    @staticmethod
    def _dead(n: _Node) -> bool:
        while (n := n.up) is not None:
            if n.name in ("Fallback", "del", "moveFrom"):
                return True
        return False

    def raw(self, n: _Node | None) -> str:
        return self.xml[n.start:n.end] if n else ""

    def prefix(self, n: _Node) -> str:
        tag = re.match(r"<([\w:.\-]+)", self.xml[n.start:n.inner])[1]
        return tag.rpartition(":")[0] + ":" if ":" in tag else ""

    def mark(self, w: str, what: str) -> str:
        self.next_id += 1
        return f'{w}{what} {w}id="{self.next_id}" {w}author="{AUTHOR}" {w}date="{self.when}"'

    # ---------- one paragraph ----------

    def change(self, p: _Paragraph, ops: list[tuple[int, int, str]]) -> None:
        """Put these changes into the paragraph: new words look like the ones they replace, or the ones before them."""
        ops = [o for o in ops if o[0] < o[1] or o[2]]
        if not ops:
            return
        words = [x for x in p.pieces if x.run is not None]
        if not words:
            self._fill(p, "".join(o[2] for o in ops))
            return
        home = {}  # the change -> the piece that takes its new words
        for o in ops:
            over = [x for x in words if x.at < o[1] and o[0] < x.at + len(x.text)] if o[0] < o[1] else []
            before = [x for x in words if x.at + len(x.text) <= o[0] and x.text] if not over else []
            within = [x for x in words if x.at < o[0] < x.at + len(x.text)] if not over else []
            home[o] = (over or within or before[-1:] or words)[0]
        touched: dict[int, list] = {}
        for x in p.pieces:
            segs, at, end = [], x.at, x.at + len(x.text)
            for o in ops:
                lo, hi = max(o[0], x.at), min(o[1], end)
                if lo < hi:
                    segs += [("keep", x.text[at - x.at:lo - x.at]), ("cut", x.text[lo - x.at:hi - x.at])]
                    at = hi
                if home[o] is x and o[2]:
                    spot = min(max(o[1] if lo < hi else o[0], at), end)
                    segs += [("keep", x.text[at - x.at:spot - x.at]), ("new", o[2])]
                    at = spot
            if segs:
                touched[id(x.node)] = [s for s in segs + [("keep", x.text[at - x.at:])] if s[1]]
        for run in {id(x.run): x.run for x in p.pieces if x.run is not None and id(x.node) in touched}.values():
            self.edits.append((run.start, run.end, self._run(run, touched)))
        self.edits += [(x.node.start, x.node.end, "") for x in p.pieces if x.run is None and any(f == "cut" for f, _ in touched.get(id(x.node), []))]

    def _run(self, run: _Node, touched: dict[int, list]) -> str:
        """The run again, with its changed pieces; more than one when changes are marked."""
        w, props = self.prefix(run), self.raw(run.kid("rPr"))
        head = self.xml[run.start:run.inner]
        items = []  # (keep / cut / new, xml or words, is it words)
        for c in run.kids:
            if c.name == "rPr":
                continue
            items += [("keep", self.raw(c), False)] if id(c) not in touched else self._sign(c, touched[id(c)]) if c.name == "sym" else [(f, t, True) for f, t in touched[id(c)]]
        up, inside = run, False
        while (up := up.up) is not None:
            inside |= up.name in ("ins", "moveTo")
        marked = self.track and not inside
        out: list[tuple[str, str]] = []
        for flag, s, is_words in items:
            if flag == "cut" and not marked:
                continue
            flag = flag if marked else "keep"
            if self.slides:
                body = s
            elif is_words:
                body = self._words(w, s, "delText" if flag == "cut" else "t")
            else:
                body = s
            if out and out[-1][0] == flag:
                out[-1] = (flag, out[-1][1] + body)
            else:
                out.append((flag, body))
        if self.slides:
            return "".join(f"<{w}br>{props}</{w}br>" if i % 2 else f"{head}{props}<{w}t>{esc(s)}</{w}t></{w}r>"
                           for _, body in out for i, s in enumerate(re.split(r"(\n)", body)) if s)
        text = ""
        for flag, body in out:
            body = re.sub(rf"</{w}(t|delText)><{w}\1 xml:space=\"preserve\">", "", body)
            one = f"{head}{props}{body}</{w}r>" if body else ""
            what = {"cut": "del", "new": "ins"}.get(flag, "")
            text += f"<{self.mark(w, what)}>{one}</{w}{what}>" if what and one else one
        return text

    def _sign(self, n: _Node, segs: list[tuple[str, str]]) -> list[tuple[str, str, bool]]:
        """A box that is ticked now: the same letter of the same font as everywhere, not a word that looks like it."""
        raw, like = self.raw(n), {v: k for (font, k), v in reversed(office._TICKS.items()) if font == _attr(self.xml, n, "font").lower()}
        if sum(f != "new" for f, _ in segs) > 1:  # half of [符号 F046]
            return [("cut", raw, False), ("new", "".join(t for f, t in segs if f != "cut"), True)]
        return [(f, raw, False) if f != "new" else (f, re.sub(r"(char\s*=\s*[\"'])\w*", rf"\g<1>F0{like[t]:02X}", raw), False) if t in like else (f, t, True) for f, t in segs]

    @staticmethod
    def _words(w: str, s: str, tag: str = "t") -> str:
        return "".join({"\n": f"<{w}br/>", "\t": f"<{w}tab/>"}.get(x) or f'<{w}{tag} xml:space="preserve">{esc(x)}</{w}{tag}>'
                       for x in re.split(r"([\n\t])", s) if x)

    def _fill(self, p: _Paragraph, s: str) -> None:
        """Words for a paragraph without any."""
        n = p.node
        w = self.prefix(n)
        if self.slides:
            end = n.kid("endParaRPr")
            props = re.sub(r"endParaRPr\b", "rPr", self.raw(end)) if end else ""
            run, at = f"<{w}r>{props}<{w}t>{esc(s)}</{w}t></{w}r>", end.start if end else n.close
        else:
            props = re.sub(rf"<{w}(?:ins|del)\b[^>]*/>", "", self.raw(n.kid("pPr", "rPr")))
            run, at = f"<{w}r>{props}{self._words(w, s)}</{w}r>", n.close
            run = f"<{self.mark(w, 'ins')}>{run}</{w}ins>" if self.track else run
        if n.close == n.end:  # <w:p/>
            tag = self.xml[n.start:n.end]
            self.edits.append((n.start, n.end, f"{tag[:-2].rstrip()}>{run}</{w}p>"))
        else:
            self.edits.append((at, at, run))

    # ---------- whole paragraphs ----------

    def copy(self, like: _Paragraph | None, text: str, w: str) -> str:
        """A new paragraph that looks like this one (None: like plain text)."""
        ppr = like.node.kid("pPr") if like else None
        run = next((x.run for x in reversed(like.pieces) if x.run is not None and x.text.strip()), None) if like else None
        own = self.raw(ppr)
        if self.slides:
            return f"<{w}p>{own}<{w}r>{self.raw(run.kid('rPr')) if run else ''}<{w}t>{esc(text)}</{w}t></{w}r></{w}p>"
        own = re.sub(rf"<{w}(sectPr|pPrChange)\b.*?</{w}\1>|<{w}sectPr\b[^>]*/>", "", own, flags=re.S)
        body = f"<{w}r>{self.raw(run.kid('rPr')) if run else ''}{self._words(w, text)}</{w}r>"
        if self.track:
            own, body = self._marked(own, w, "ins"), f"<{self.mark(w, 'ins')}>{body}</{w}ins>"
        return f"<{w}p>{own}{body}</{w}p>"

    def _marked(self, ppr: str, w: str, what: str) -> str:
        """Paragraph properties that say the paragraph itself was added or taken out."""
        mark = f"<{self.mark(w, what)}/>"
        if not ppr or re.fullmatch(rf"<{w}pPr\s*/>", ppr):
            return f"<{w}pPr><{w}rPr>{mark}</{w}rPr></{w}pPr>"
        n = _tree(ppr).kids[0]
        own = n.kid("rPr")
        if own is None:
            at = next((k.start for k in n.kids if k.name in ("sectPr", "pPrChange")), n.close)
            return f"{ppr[:at]}<{w}rPr>{mark}</{w}rPr>{ppr[at:]}"
        if own.close == own.end:
            return f"{ppr[:own.start]}<{w}rPr>{mark}</{w}rPr>{ppr[own.end:]}"
        return ppr[:own.inner] + mark + ppr[own.inner:]

    def remove(self, p: _Paragraph) -> None:
        n = p.node
        alone = n.up is not None and n.up.name in ("tc", "txBody", "txbxContent", "body") and (
            sum(k.name == "p" for k in n.up.kids) - len([1 for g in self.gone if g.up is n.up]) <= 1)
        if alone or n.kid("pPr", "sectPr"):  # a cell cannot be without a paragraph; this one ends a section
            self.change(p, [(0, len(p.text), "")])
        elif self.track:
            ppr = n.kid("pPr")
            self.change(p, [(0, len(p.text), "")])
            self.edits.append((ppr.start, ppr.end, self._marked(self.raw(ppr), self.prefix(n), "del")) if ppr else
                              (n.inner, n.inner, self._marked("", self.prefix(n), "del")))
        else:
            self.gone.append(n)
            self.edits.append((n.start, n.end, ""))

    # ---------- where the words are ----------

    def places(self, old: str) -> list[tuple[int, int, int, int]]:
        """[(first paragraph, from, last paragraph, to)] where these words are; a line end in them can be a new paragraph."""
        out = [(i, m.start(), i, m.end()) for i, p in enumerate(self.paragraphs) for m in re.finditer(re.escape(old), p.text)]
        lines = [x.strip() for x in old.split("\n") if x.strip()]
        if out or len(lines) < 2:
            return out
        full = [i for i, p in enumerate(self.paragraphs) if p.text.strip()]
        for k in range(len(full) - len(lines) + 1):
            some = [self.paragraphs[i].text for i in full[k:k + len(lines)]]
            if some[0].rstrip().endswith(lines[0]) and all(a.strip() == b for a, b in zip(some[1:-1], lines[1:-1])) and some[-1].lstrip().startswith(lines[-1]):
                out.append((full[k], len(some[0].rstrip()) - len(lines[0]), full[k + len(lines) - 1],
                            len(some[-1]) - len(some[-1].lstrip()) + len(lines[-1])))
        return out

    def replace(self, place: tuple[int, int, int, int], new: str, looks: Callable[[_Node], str]) -> None:
        i, a, j, b = place
        first, last = self.paragraphs[i], self.paragraphs[j]
        lines = [x.strip() for x in new.split("\n") if x.strip()]
        if i == j and not lines and not first.text[:a].strip() and not first.text[b:].strip():
            self.remove(first)
            return
        if i == j and (len(lines) < 2 or b < len(first.text.rstrip()) or "\n" in first.text[a:b]):
            self.change(first, [(a + s, a + e, t) for s, e, t in differences(first.text[a:b], new)])
            return
        here = [p for p in self.paragraphs[i:j + 1] if p.text.strip() or p is first]
        spans = [(a if p is first else 0, b if p is last else len(p.text)) for p in here]
        olds = [p.text[s:e].strip() for p, (s, e) in zip(here, spans)]

        def one(k: int, line: str) -> None:
            s, e = spans[k]
            self.change(here[k], [(s + x, s + y, t) for x, y, t in differences(here[k].text[s:e], _MARKS.sub("", line, 1) if looks(here[k].node) else line)])

        def added(k: int, some: list[str], after: bool) -> None:
            """New paragraphs beside the k-th: like it, but text after a heading looks like text."""
            at = here[k].node
            like: _Paragraph | None = here[k]
            if looks(at) == "heading" and after:
                near = self.paragraphs.index(here[k])
                like = next((q for q in self.paragraphs[near + 1:] + self.paragraphs[:near][::-1]
                             if q.text.strip() and q.node.up is at.up and not looks(q.node)), None)
            spot = at.end if after else at.start
            self.edits.append((spot, spot, "".join(self.copy(like, x, self.prefix(at)) for x in some)))
        if a and olds:  # the words before it in its paragraph stay with the first new line
            blocks = [("replace", 0, len(olds), 0, len(lines))]
        else:
            blocks = difflib.SequenceMatcher(None, olds, lines, autojunk=False).get_opcodes()
        for tag, i1, i2, j1, j2 in blocks:
            if tag == "equal":
                continue
            pairs = min(i2 - i1, j2 - j1)
            for k in range(pairs):
                one(i1 + k, lines[j1 + k])
            for k in range(i1 + pairs, i2):
                s, e = spans[k]
                if s == 0 and e >= len(here[k].text.rstrip()):
                    self.remove(here[k])
                else:
                    self.change(here[k], [(s, e, "")])
            if j1 + pairs < j2:
                k = i1 + pairs
                added(k - 1 if k else 0, lines[j1 + pairs:j2], after=bool(k))

    # ---------- rows of a table ----------

    def rows(self) -> list[tuple[_Node, list[tuple[_Node | None, str]]]]:
        out = []
        for tr in self.root.all("tr"):
            cells: list[tuple[_Node | None, str]] = []
            for tc in (x for k in tr.kids for x in ([k] if k.name == "tc" else [y for y in k.all("tc")] if k.name == "sdt" else [])):
                props = tc.kid("tcPr")
                merged = props.kid("vMerge") if props else None
                span = _attr(self.xml, props.kid("gridSpan"), "val", "1") if props and props.kid("gridSpan") else _attr(self.xml, tc, "gridSpan", "1")
                text = "".join(x[2] for x in self.letters(tc))
                cells.append((tc, "" if merged and _attr(self.xml, merged, "val") != "restart" else text))
                cells += [(None, "")] * (int(span) - 1 if span.isdigit() and not self.slides else 0)
            out.append((tr, cells))
        return out

    def within(self, n: _Node) -> list[_Paragraph]:
        return [p for p in self.paragraphs if n.start <= p.node.start < n.end]

    def letters(self, tc: _Node) -> list[_Letter]:
        """What the reader shows for a cell: its paragraphs in one line, a table in it as 甲，1；乙，2."""
        def joined(some: Iterable[list[_Letter]], by: str) -> list[_Letter]:
            return [x for i, one in enumerate(filter(None, some)) for x in ([(None, 0, by)] if i else []) + one]

        def lines(e: _Node) -> Iterator[list[_Letter]]:
            for n in e.kids:
                if n.name == "p":
                    yield [(p, i, x) for p in ([self.of[n.start]] if n.start in self.of else []) for i, x in enumerate(p.text)]
                elif n.name == "tbl":
                    yield joined((joined((self.letters(c) for c in _inside(tr, "tc")), "，") for tr in _inside(n, "tr")), "；")
                else:
                    yield from lines(n)
        out: list[_Letter] = []
        for x in joined(lines(tc), " "):
            if not x[2].isspace() or out and out[-1][2] != " ":
                out.append(x if not x[2].isspace() else (x[0], x[1], " "))
        return out[:-1] if out and out[-1][2] == " " else out

    def spread(self, old: list[_Letter], new: str) -> bool:
        """These letters made new, each in the paragraph it stands in. False: a change goes over the end of one, or it is not clear in which it belongs."""
        by: dict[int, tuple[_Paragraph, list[tuple[int, int, str]]]] = {}
        table = any(x[0] is None and x[2] in "，；" for x in old)
        for a, b, text in differences("".join(x[2] for x in old), new):
            after = a == b and a > 0 and old[a - 1][0] is not None  # behind the letter before it
            at = old[a - 1:a] if after else old[a:max(b, a + 1)]
            if not at or at[0][0] is None or any(x[0] is not at[0][0] for x in at) or table and re.search("[，；]", text):  # (one more cell, or a comma in this one)
                return False
            lo = at[0][1] + after
            by.setdefault(id(at[0][0]), (at[0][0], []))[1].append((lo, at[-1][1] + 1 if a < b else lo, text))
        for p, ops in by.values():
            self.change(p, ops)
        return True

    def set_cell(self, tc: _Node, text: str) -> None:
        some = self.within(tc)
        if sum(bool(p.text.strip()) for p in some) > 1 and self.spread(self.letters(tc), text):
            return
        if next(tc.all("tbl"), None):
            raise ValueError(_SMALL)
        main = next((p for p in some if p.text.strip()), some[0] if some else None)
        if main is None:
            raise ValueError("这一格里没有能写字的地方。")
        self.change(main, differences(main.text, text))
        for p in some:
            if p is not main and p.text.strip():
                self.remove(p)

    def replace_rows(self, old: list[list[str]], new: list[list[str]], every: bool) -> int:
        rows = self.rows()
        spots = [k for k in range(len(rows) - len(old) + 1) if all([c for _, c in rows[k + x][1]] == old[x] for x in range(len(old)))
                 and all(rows[k + x][0].up is rows[k][0].up for x in range(len(old)))]
        if not spots or len(spots) > 1 and not every:
            return len(spots)
        for k in spots:
            for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [tuple(r) for r in old], [tuple(r) for r in new], autojunk=False).get_opcodes():
                if tag == "equal":
                    continue
                pairs = min(i2 - i1, j2 - j1)
                for x in range(pairs):
                    self._row(rows[k + i1 + x], new[j1 + x])
                for x in range(i1 + pairs, i2):
                    if self.track:
                        raise ValueError("用修订的方式删不了表格的行：把那一行的字改成空的，或者不用修订。")
                    tr = rows[k + x][0]
                    self.edits.append((tr.start, tr.end, ""))
                if j1 + pairs < j2:
                    at = k + i1 + pairs
                    like = rows[at - 1 if at > k or at == len(rows) or rows[at][0].up is not rows[k][0].up else at]
                    spot = like[0].end if at > k else like[0].start
                    self.edits.append((spot, spot, "".join(self._new_row(like, r) for r in new[j1 + pairs:j2])))
        return len(spots)

    def _row(self, row: tuple[_Node, list], new: list[str]) -> None:
        if len(new) != len(row[1]):
            raise ValueError(f"这一行有 {len(row[1])} 格，新的写了 {len(new)} 格。")
        for (tc, old), text in zip(row[1], new):
            if text != old:
                if tc is None:
                    raise ValueError("合并的格子只写在第一格里。")
                self.set_cell(tc, text)

    def _new_row(self, like: tuple[_Node, list], new: list[str]) -> str:
        """A row that looks like this one, with other words."""
        tr, w = like[0], self.prefix(like[0])
        one = _Words(_put(self.raw(tr), [(t.start - tr.start, t.end - tr.start, "") for t in _topmost(tr, "tbl")]), "pptx" if self.slides else "docx", False)
        one._row(one.rows()[0], new)
        xml = _put(one.xml, one.edits)
        if self.track:
            mark = f"<{self.mark(w, 'ins')}/>"
            xml = re.sub(rf"(<{w}trPr>.*?)(</{w}trPr>)", rf"\g<1>{mark}\2", xml, count=1, flags=re.S) if f"<{w}trPr>" in xml else (
                re.sub(rf"(<{w}tr\b[^>]*>(?:<{w}tblPrEx>.*?</{w}tblPrEx>)?)", rf"\g<1><{w}trPr>{mark}</{w}trPr>", xml, count=1, flags=re.S))
        return re.sub(r" w14:(?:paraId|textId)=\"[^\"]*\"", "", xml)


def _table_lines(s: str) -> list[list[str]]:
    lines = [x for x in s.strip().split("\n") if x.strip()]
    if not lines or not all(x.strip().startswith("|") for x in lines):
        return []
    return [[" ".join(c.split()) for c in split_row(x)] for x in lines if not re.fullmatch(r"[\s|:\-]+", x)]


def edit_words(data: bytes, old: str, new: str, *, every: bool = False, track: bool = False) -> bytes:
    """A .docx or .pptx with these words replaced. ValueError: why not (not there, there more than once …).
    old and new are what office.read showed: a paragraph or part of one, several lines, or whole rows of a table."""
    old, new = old.replace("\r\n", "\n").strip("\n"), new.replace("\r\n", "\n").strip("\n")
    if not old.strip():
        raise ValueError("old_text 不能为空。")
    z, what = _opened(data, ("docx", "pptx"))
    with z:
        names = sorted((n for n in z.namelist() if re.fullmatch(r"word/(?:document\d*|header\d*|footer\d*|footnotes|endnotes)\.xml" if what == "docx"
                                                                 else r"ppt/(?:slides|notesSlides)/[^/]+\.xml", n)),
                       key=lambda n: (not n.startswith(("word/document", "ppt/slides/")), [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)]))
        parts = {n: _Words(_xml(z, n), what, track and what == "docx") for n in names}
    seen = _looks(data) if what == "docx" else {}

    shown = functools.cache(lambda: office.read(data))

    def looks(name: str) -> Callable[[_Node], str]:
        return lambda n: seen.get(name, {}).get(n.start, "")
    rows, news = _table_lines(old), _table_lines(new)
    if rows and (news or not new.strip()):
        n = {name: p.replace_rows(rows, news, True) for name, p in parts.items()} if every else {}
        if not every:
            n = {name: len(_probe(p, rows)) for name, p in parts.items()}
            if sum(n.values()) == 1:
                next(p for name, p in parts.items() if n[name]).replace_rows(rows, news, False)
        found = sum(n.values())
    else:
        found = 0
        for a, b in _spellings(old, new, what == "pptx", shown, lambda: "\n".join(p.text for w in parts.values() for p in w.paragraphs)):
            spots = [(name, x) for name, p in parts.items() for x in p.places(a)]
            if not spots:
                continue
            found = len(spots)
            if found == 1 or every:
                for name, x in spots:
                    parts[name].replace(x, b, looks(name)) if x[0] != x[2] or len(spots) == 1 else None
                if len(spots) > 1:  # more than one in a paragraph go in together
                    _everywhere([(parts[name], x) for name, x in spots if x[0] == x[2]], b)
            break
    if not found:  # a piece of a cell, as it is shown in one line
        cells = [(p, at[m.start():m.end()]) for p in parts.values() for tc in _topmost(p.root, "tc") if not p._dead(tc)
                 for at in [p.letters(tc)] for m in re.finditer(re.escape(old), "".join(x[2] for x in at))]
        found = len(cells)
        if (found == 1 or every) and not all([p.spread(at, new) for p, at in cells]):
            raise ValueError(_SMALL if any(x[0] is None and x[2] in "，；" for _, at in cells for x in at) else "这几个字不在同一段里：只写要改的那几个字，一次改一处。")
    if not found:
        raise ValueError("没有找到 old_text。" + _nearest(parts, old, old in shown()))
    if found > 1 and not every:
        raise ValueError(f"old_text 在文件里有 {found} 处：多带几个字让它只剩一处（表格就写整行），或者全部替换用 replace_all=true。")
    changed = {name: _put(p.xml, p.edits) for name, p in parts.items() if p.edits}
    if not changed:
        return data
    out = rezipped(data, changed)
    office.read(out)  # it can still be read
    return out


def _probe(p: _Words, rows: list[list[str]]) -> list[int]:
    have = p.rows()
    return [k for k in range(len(have) - len(rows) + 1) if all([c for _, c in have[k + x][1]] == rows[x] for x in range(len(rows)))
            and all(have[k + x][0].up is have[k][0].up for x in range(len(rows)))]


def _everywhere(spots: list[tuple[_Words, tuple]], new: str) -> None:
    by: dict[tuple[int, int], tuple[_Words, list]] = {}
    for part, (i, a, _, b) in spots:
        by.setdefault((id(part), i), (part, []))[1].append((a, b))
    for (_, i), (part, some) in by.items():
        p = part.paragraphs[i]
        part.change(p, [(a + s, a + e, t) for a, b in some for s, e, t in differences(p.text[a:b], new)])


def _spellings(old: str, new: str, slides: bool, shown: Callable[[], str], words: Callable[[], str]) -> Iterator[tuple[str, str]]:
    """As given, and without what our reader writes before or into a paragraph (numbers, "# ", [批注1], what a picture says)."""
    given = old
    yield old, new
    if slides and _PAGE.search(old):
        old, new = _PAGE.sub("", old).strip("\n"), _PAGE.sub("", new).strip("\n")
        if old:
            yield old, new
    marks = [_MARKS.match(x) for x in old.split("\n")]
    if any(marks) or _NOTES.search(old):
        old, new = ("\n".join(_NOTES.sub("", _MARKS.sub("", x, 1)) for x in s.split("\n")) for s in (old, new))
        yield old, new
    if (drawn := _HELD.findall(old)) and drawn == _HELD.findall(new) and given in shown() and not any(x in words() for x in drawn) and (bare := _HELD.sub("", old).strip("\n")).strip():
        yield bare, _HELD.sub("", new).strip("\n")


def _nearest(parts: dict[str, _Words], old: str, shown: bool) -> str:
    first = next(x.strip() for x in old.split("\n") if x.strip())
    texts = [p.text.strip() for w in parts.values() for p in w.paragraphs if p.text.strip()]
    near = difflib.get_close_matches(first, texts, 1, 0.5) or [t for t in texts if first[:8] in t][:1]
    return ("它读得出来，但是在图表、图（SmartArt）、公式或批注里，或者不在同一段、同一格里：图表的标题、种类和数写在 charts 里改，例如「改图：第 1 张图，标题：…」；SmartArt、公式和批注请用户自己改，"
            "别的只写要改的那几个字。" if shown else "") \
        + (f"最像的一段是：{near[0][:200]}" if near else "" if shown else "先用 read_file 看一眼原文，照着写。")


def _looks(data: bytes) -> dict[str, dict[int, str]]:
    """The paragraphs of the main document that are a heading or numbered, by where they begin."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        pack = office._Pack(z)
        d = office._Docx(pack)
        ps = [e for e in d.root.iter() if office._name(e) == "p"]
        nodes = list(_tree(_xml(z, pack.main)).all("p"))
        if len(ps) != len(nodes):
            return {}
        return {pack.main: {n.start: "heading" if d.level(e) else "listed" for e, n in zip(ps, nodes) if d.level(e) or d.numbered(e)[0]}}


# ---------- cells ----------

_REF = re.compile(r"(?:(.*)!)?\$?([A-Za-z]{1,3})\$?([1-9]\d{0,6})", re.S)
_A1 = re.compile(r"(\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'!?)|(?<![\w.$])(\$?)([A-Za-z]{1,3})(\$?)(\d{1,7})(?![\w(.])")
_WHOLE = re.compile(r"(?<![\w.$])(?:[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}|\d+:\$?\d+)(?![\w(])")


def shift(formula: str, right: int, down: int) -> str:
    """The formula as it is for a cell that much further: A1 becomes B2, $A$1 stays."""
    if _WHOLE.search(re.sub(r"\"[^\"]*\"|'[^']*'", "", formula)):
        raise ValueError("这一格和一串公式连着，改不了：请用户在 Excel 或 WPS 里改。")

    def one(m: re.Match) -> str:
        if m[1]:
            return m[1]
        col, row = office.column_number(m[3]) + (0 if m[2] else right), int(m[5]) + (0 if m[4] else down)
        return f"{m[2]}{office.column_name(col)}{m[4]}{row}" if col >= 0 and row > 0 else "#REF!"
    return _A1.sub(one, formula)


class _Sheet:
    def __init__(self, xml: str):
        self.xml, self.root = xml, _tree(xml)
        self.data = next(self.root.all("sheetData"))
        tag = re.match(r"<([\w:.\-]+)", xml[self.data.start:])[1]
        self.pre = tag.rpartition(":")[0] + ":" if ":" in tag else ""
        self.rows: dict[int, _Node] = {}
        self.cells: dict[tuple[int, int], _Node] = {}
        n = 0
        for r in self.data.kids:
            n = int(_attr(xml, r, "r") or n + 1)
            self.rows[n], col = r, -1
            for c in r.kids:
                ref = _attr(xml, c, "r")
                col = office.column_number(ref) if ref else col + 1
                self.cells[n, col] = c

    def style(self, row: int, col: int) -> str:
        """The cell's own style, or for a new one that of the cell above it."""
        for r in (row, row - 1):
            if (r, col) in self.cells:
                return _attr(self.xml, self.cells[r, col], "s", "0")
        return _attr(self.xml, self.rows[row], "s", "0") if row in self.rows and _attr(self.xml, self.rows[row], "customFormat") == "1" else "0"

    def alone(self, row: int, col: int) -> list[tuple[int, int, str]]:
        """Edits that give every cell its own formula where this one shares it with others."""
        c = self.cells.get((row, col))
        f = c.kid("f") if c else None
        if f is None:
            return []
        how = _attr(self.xml, f, "t")
        if how in ("array", "dataTable") and ":" in _attr(self.xml, f, "ref"):
            raise ValueError("这一格是数组公式的一部分，改不了：请用户在 Excel 或 WPS 里改。")
        if how != "shared":
            return []
        si, same = _attr(self.xml, f, "si"), []
        for at, x in self.cells.items():
            g = x.kid("f")
            if g is not None and _attr(self.xml, g, "t") == "shared" and _attr(self.xml, g, "si") == si:
                same.append((at, g))
        base = next(((at, _plain(self.xml[g.inner:g.close])) for at, g in same if g.inner < g.close), None)
        if base is None:
            raise office.Unreadable("公式坏了，改不了")
        (r0, c0), formula = base
        return [(g.start, g.end, f"<{self.pre}f>{esc(shift(formula, at[1] - c0, at[0] - r0))}</{self.pre}f>") for at, g in same if at != (row, col)]


SUMS = re.compile(r"合\s*计|总\s*计|小\s*计|共\s*计|平均|累计|total|sum|average", re.I)


def left_out(before: bytes, after: bytes, cells: dict[str, str]) -> list[str]:
    """Which charts of a workbook do not show the rows and columns that were filled right under or beside their numbers: they go on drawing the cells they were made of. cells: what was changed."""
    out: dict[str, dict[str, str]] = {}  # 第 7 行 -> the charts, each with the line that takes it in
    was: dict[str, dict[tuple[int, int], str]] = {}
    with zipfile.ZipFile(io.BytesIO(before)) as old, zipfile.ZipFile(io.BytesIO(after)) as new_:
        book, now = office._Book(office._Pack(old)), office._Pack(new_)
        parts = {n: part for n, part, _ in book.sheets if "/worksheets/" in "/" + part}
        todo = _by_sheet(cells, parts)
        charts = [found or ("", "", [], [], False) for _, part, _ in book.sheets for _, found in office.charts_on(now, part)]
        for i, (kind, title, table, refs, across) in enumerate(charts, 1):
            areas: dict[str, list[tuple[int, int]]] = {}
            for ref in refs:
                for quoted, plain, *corner in re.findall(r"(?:'((?:[^']|'')*)'|([^,(!']+))!\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?", ref):
                    areas.setdefault(quoted.replace("''", "'") or plain, []).extend((int(r), office.column_number(c)) for c, r in (corner[:2], corner[2:]) if c)
            for name, at in areas.items():
                some = todo.get(name, {})
                if not any(some.values()):
                    continue
                (top, left), (bottom, right) = (tuple(f(x[k] for x in at) for k in (0, 1)) for f in (min, max))
                if name not in was:
                    was[name] = {(r, c): value for r, line in book.rows(parts[name]) for c, value, formula in line if value or formula}
                new = {k for k, v in some.items() if v and k not in was[name]}
                rows, cols, r, own = [], [], bottom + 1, range(left, right + 1)
                is_sum = lambda *at: any(SUMS.search(some.get(x) or was[name].get(x, "")) for x in at)  # which is not drawn
                while any((r, c) in new or (r, c) in was[name] for c in own):  # (over a line of sums that was there)
                    rows += [r] if any((r, c) in new for c in own) and not is_sum((r, left - 1), (r, left)) else []
                    r += 1
                lines = [r for r in range(top, bottom + 1) if not any((r, c) in new for c in own)]  # that it has shown before: a row that is new, and drawn by now, does not make its other columns new
                while any((r, c := right + 1 + len(cols)) in new for r in lines) and not is_sum((top - 1, c), (top, c)):
                    cols.append(c)
                said = "和".join([f"第 {'、'.join(map(str, rows))} 行"] * bool(rows) + [f" {'、'.join(map(office.column_name, cols))} 列"] * bool(cols))
                if said:
                    alone = [x[1] or x[0] for x in charts].count(title or kind) == 1
                    called = f"「{title}」" if title and alone else f"第 {i} 张图"
                    names, above = table[0][1:] if table else [], [was[name].get((top - 1, c), "") for c in sorted({c for _, c in at})[not across:]]
                    if not any(names) and not any(re.fullmatch(r"[-+]?[\d.,]+%?", x) for x in above):  # a chart of openpyxl keeps no names: they stand in the cells
                        names = above
                    top -= any(names) and any(above)  # with the names above them
                    area = f"{office.column_name(left)}{top}:{office.column_name(max([right, *cols]))}{max([bottom, *rows])}"
                    apart = not across and len({c for _, c in at}) < right - left + 1  # other columns lie between those that it shows
                    only = only_these([*names, *(some.get((top, c), "") for c in cols)]) if apart else ""
                    out.setdefault(said, {})[f"「{title or kind}」" + f"（第 {i} 张）" * (not alone)] = f"「改图：{called}，区域：{area}{only}」" * (len(areas) == 1)  # (nor does one area hold what lies on two sheets)
    its = [x for names in out.values() for x in names.items()]
    ways, by_hand = [way for _, way in its if way], [name for name, way in its if not way]
    how = [f"在 charts 里写{'、'.join(ways)}"] * bool(ways) + [f"{''.join(by_hand) if ways else ''}请用户在 Excel 里右键点图，用「选择数据」加上"] * bool(by_hand)
    return ["；".join(f"新加的{said}不在图表{''.join(names)}里" for said, names in out.items()) + f"：图画的还是原来的格子。要画进来，{'；'.join(how)}。"] if out else []


def _by_sheet(cells: dict[str, str], parts: dict[str, str]) -> dict[str, dict[tuple[int, int], str]]:
    """{"销售!C4": "5"} as {"销售": {(4, 3): "5"}}. ValueError: there is no such cell. parts: the sheets."""
    todo: dict[str, dict[tuple[int, int], str]] = {}
    for ref, value in cells.items():
        m = _REF.fullmatch(str(ref).strip())
        if not m or office.column_number(m[2]) >= 16384 or int(m[3]) > 1048576:
            raise ValueError(f"没有 {ref} 这样的格子：写成 B3，或者 表名!B3。")
        name = (m[1] or "").strip().strip("'").replace("''", "'") or next(iter(parts))
        if name not in parts:
            raise ValueError(f"没有叫「{name}」的表。有：{'、'.join(parts)}。")
        todo.setdefault(name, {})[int(m[3]), office.column_number(m[2])] = "" if value is None else str(value)
    return todo


def edit_cells(data: bytes, cells: dict[str, str]) -> tuple[bytes, list[str]]:
    """A workbook with these cells set ({"B3": "1200", "销售!C4": "=SUM(C2:C3)", "D1": ""}), and what the user should
    know. Each cell keeps its look. ValueError: why not."""
    z, _ = _opened(data, ("xlsx",))
    with z:
        book = office._Book(office._Pack(z))
        parts = {n: part for n, part, _ in book.sheets if "/worksheets/" in "/" + part}
        if not parts:
            raise office.Unreadable("里面没有表格")
        todo = _by_sheet(cells, parts)
        styles_name = next((t for k, t in book.pack.rels(book.pack.main).values() if k == "styles"), "")
        styles = _Styles(_xml(z, styles_name) if styles_name in book.pack.names else "")
        changed: dict[str, str | None] = {}
        for name, some in todo.items():
            changed[parts[name]] = _set_cells(z, book, parts[name], some, styles)
        if styles.added:
            changed[styles_name] = styles.text()
        formulas = any(re.search(r"<(?:\w+:)?f[\s>]", changed.get(p) or _xml(z, p)) for p in parts.values())
        if formulas:  # the numbers kept beside formulas are of before: they are worked out when it is opened
            for p in parts.values():
                changed[p] = re.sub(r"(<((?:\w+:)?)c\b[^>]*>\s*<\2f\b(?:[^>]*/>|[^>]*>[^<]*</\2f>))\s*<\2v>[^<]*</\2v>", r"\1", changed.get(p) or _xml(z, p))
            _recalculate(z, book, changed)
    out = rezipped(data, changed)
    office.read(out)
    return out, ["有公式的格子，数字要等在 Excel 或 WPS 里打开时才重新算。"] * formulas


def _set_cells(z: zipfile.ZipFile, book: office._Book, part: str, some: dict[tuple[int, int], str], styles: "_Styles") -> str:
    s = _Sheet(_xml(z, part))
    lock = next(s.root.all("sheetProtection"), None)
    if lock is not None and _attr(s.xml, lock, "sheet") in ("1", "true"):
        raise ValueError("这张表设了保护，改不了：请用户先在 Excel 或 WPS 里取消工作表保护。")
    merged = [tuple(_corner(x) for x in (_attr(s.xml, m, "ref").split(":") * 2)[:2]) for m in s.root.all("mergeCell")]
    heads = []
    for kind_, target in book.pack.rels(part).values():
        if kind_ == "table" and target in book.pack.names:
            t = book.pack.xml(target)
            (r1, c1), (_, c2) = (_corner(x) for x in (office._get(t, "ref").split(":") * 2)[:2])
            if office._get(t, "headerRowCount", "1") != "0":
                heads.append((r1, c1, c2))
    edits: list[tuple[int, int, str]] = []
    fresh: dict[int, dict[int, str]] = {}  # cells that were not there, by row
    for (row, col), value in some.items():
        ref = f"{office.column_name(col)}{row}"
        inside = next(((a, b) for a, b in merged if a[0] <= row <= b[0] and a[1] <= col <= b[1]), None)
        if inside and inside[0] != (row, col):
            raise ValueError(f"{ref} 在合并的格子里：写到 {office.column_name(inside[0][1])}{inside[0][0]}。")
        if any(row == r and c1 <= col <= c2 for r, c1, c2 in heads):
            raise ValueError(f"{ref} 是一个套用了表格样式的标题，改它会弄坏文件：请用户在 Excel 或 WPS 里改。")
        for e in s.alone(row, col):
            if e not in edits:
                edits.append(e)
        xml = _one(s, ref, value, s.style(row, col), book, styles)
        old = s.cells.get((row, col))
        if old is not None:
            edits.append((old.start, old.end, xml))
        else:
            fresh.setdefault(row, {})[col] = xml
    edits = [e for e in edits if not any(o is not e and o[0] <= e[0] and e[1] <= o[1] for o in edits)]
    added = []
    for row, cols in sorted(fresh.items()):
        r = s.rows.get(row)
        if r is None:
            at = next((s.rows[n].start for n in sorted(s.rows) if n > row), s.data.close)
            added.append((at, f'<{s.pre}row r="{row}">' + "".join(cols[c] for c in sorted(cols)) + f"</{s.pre}row>"))
            continue
        if r.close == r.end:  # <row r="5"/>
            edits.append((r.start, r.end, s.xml[r.start:r.end - 2].rstrip() + ">" + "".join(cols[c] for c in sorted(cols)) + f"</{s.pre}row>"))
            continue
        for col in sorted(cols):
            after = [n for (rr, cc), n in s.cells.items() if rr == row and cc > col]
            added.append((min((n.start for n in after), default=r.close), cols[col]))
    if s.data.close == s.data.end and added:  # <sheetData/>
        edits.append((s.data.start, s.data.end, f"<{s.pre}sheetData>" + "".join(x for _, x in added) + f"</{s.pre}sheetData>"))
        added = []
    spots: dict[int, str] = {}
    for at, x in added:
        spots[at] = spots.get(at, "") + x
    size = next(s.root.all("dimension"), None)
    if size is not None:
        edits.append((size.start, size.end, ""))
    return _put(s.xml, edits + [(at, at, x) for at, x in spots.items()])


def _corner(ref: str) -> tuple[int, int]:
    m = _REF.fullmatch(ref.strip())
    return (int(m[3]), office.column_number(m[2])) if m else (0, 0)


def _one(s: _Sheet, ref: str, value: str, style: str, book: office._Book, styles: "_Styles") -> str:
    words = value.startswith("'") or styles.is_text(style)
    value = value[1:] if value.startswith("'") else value
    if not words and (unit := styles.hours(style)) and (m := re.fullmatch(r"\s*(-?)(\d{1,6}):([0-5]\d)(?::([0-5]\d))?\s*", value)):
        n = (int(m[2]) * 60 + int(m[3])) * (60 if unit != "m" or m[4] else 1) + int(m[4] or 0)
        value = m[1] + f"{n / 86400:.10f}".rstrip("0").rstrip(".")
        if unit == "day" and n >= 86400:
            style = styles.like(style, "46")
    plain = cell(ref, value, PLAIN, not words)
    m = re.match(r'<c r="[A-Z]+\d+" s="(\d+)"', plain)
    want = int(m[1])
    if want in (DATE, MOMENT) and not styles.is_date(style):
        style = styles.like(style, "14" if want == DATE else "22")
    elif want in (PERCENT, PERCENT2, UP_PERCENT, UP_PERCENT2) and not styles.is_percent(style):
        style = styles.like(style, "9" if want in (PERCENT, UP_PERCENT) else "10")
    if want in (DATE, MOMENT) and book.since_1904:
        plain = re.sub(r"<v>([\d.]+)</v>", lambda v: f"<v>{float(v[1]) - 1462:.10g}</v>", plain)
    xml = plain.replace(m[0], f'<c r="{ref}"' + (f' s="{style}"' if style != "0" else ""), 1)
    return re.sub(r"<(/?)(c|f|v|is|t)\b", rf"<\1{s.pre}\2", xml) if s.pre else xml


class _Styles:
    """styles.xml, for the few looks a new value needs that the workbook does not have yet."""

    def __init__(self, xml: str):
        self.xml, self.added = xml, []
        self.xfs: list[str] = []
        self.own: dict[str, str] = {}
        self.node = None
        if xml:
            root = _tree(xml)
            self.node = next(root.all("cellXfs"), None)
            self.xfs = [xml[x.start:x.end] for x in self.node.kids] if self.node else []
            self.own = {_attr(xml, f, "numFmtId"): _attr(xml, f, "formatCode") for f in root.all("numFmt")}

    def _fmt(self, style: str) -> str:
        i = int(style) if style.isdigit() else 0
        m = re.search(r'numFmtId="(\d+)"', self.xfs[i]) if i < len(self.xfs) else None
        return m[1] if m else "0"

    def is_text(self, style: str) -> bool:
        f = self._fmt(style)
        return f == "49" or self.own.get(f) == "@"

    def is_date(self, style: str) -> bool:
        f = self._fmt(style)
        return office._is_date(self.own[f]) if f in self.own else int(f) in office.DATE_FORMATS

    def hours(self, style: str) -> str:
        """"h", "m": how long, in hours or minutes; "day": a time of the day; "": something else, also a date with a time."""
        f = self._fmt(style)
        if f in self.own:
            bare = re.sub(r'"[^"]*"|\\.|\[\$[^\]]*\]', "", self.own[f])
            return office._span_of(self.own[f]) or ("day" if re.search("[hH时]", bare) and not re.search("[yYdD年日]", bare) else "")
        return "h" if f == "46" else "day" if int(f) in (18, 19, 20, 21, 32, 33, 34, 35, 45, 47, 55, 56) else ""

    def is_percent(self, style: str) -> bool:
        f = self._fmt(style)
        return f in ("9", "10") or self.own.get(f, "").rstrip().endswith("%")

    def like(self, style: str, fmt: str) -> str:
        """The number of this style with another number format."""
        i = int(style) if style.isdigit() else 0
        if self.node is None or i >= len(self.xfs):
            return style
        xf = self.xfs[i]
        xf = re.sub(r'\snumFmtId="\d+"', f' numFmtId="{fmt}"', xf) if "numFmtId=" in xf else re.sub(r"^(<[\w:]+)", rf'\1 numFmtId="{fmt}"', xf)
        xf = re.sub(r'\sapplyNumberFormat="\w+"', "", xf)
        xf = re.sub(r"^(<[\w:]+)", r'\1 applyNumberFormat="1"', xf)
        if xf in self.xfs:
            return str(self.xfs.index(xf))
        self.xfs.append(xf)
        self.added.append(xf)
        return str(len(self.xfs) - 1)

    def text(self) -> str:
        n = self.node
        tag = re.sub(r'\scount="\d+"', f' count="{len(self.xfs)}"', self.xml[n.start:n.inner])
        return self.xml[:n.start] + tag + self.xml[n.inner:n.close] + "".join(self.added) + self.xml[n.close:]


def _recalculate(z: zipfile.ZipFile, book: office._Book, changed: dict[str, str | None]) -> None:
    """Have it worked out anew when it is opened; the list of what to work out in which order is made again then."""
    main = book.pack.main
    xml = _xml(z, main)
    calc = next(_tree(xml).all("calcPr"), None)
    if calc is not None:
        tag = re.sub(r'\s(?:fullCalcOnLoad|calcCompleted)="\w+"', "", xml[calc.start:calc.inner])
        tag = re.sub(r"\s*/?>$", lambda m: ' fullCalcOnLoad="1"' + m[0].strip(), tag)
        xml = xml[:calc.start] + tag + xml[calc.inner:]
    else:
        after = [n for name in ("sheets", "functionGroups", "externalReferences", "definedNames") for n in _tree(xml).all(name)]
        pre = re.match(r"<((?:\w+:)?)", xml[after[0].start:])[1]
        xml = xml[:after[-1].end] + f'<{pre}calcPr calcId="0" fullCalcOnLoad="1"/>' + xml[after[-1].end:]
    changed[main] = xml
    chain = next((t for k, t in book.pack.rels(main).values() if k == "calcChain"), "")
    if chain in book.pack.names:
        changed[chain] = None
        folder, _, base = main.rpartition("/")
        rels = book.pack.real(f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels")
        changed[rels] = re.sub(r"<(?:\w+:)?Relationship\b[^>]*calcChain[^>]*?/>", "", _xml(z, rels))
        changed["[Content_Types].xml"] = re.sub(r"<(?:\w+:)?Override\b[^>]*calcChain[^>]*?/>", "", _xml(z, "[Content_Types].xml"))
