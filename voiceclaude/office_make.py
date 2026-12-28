"""Makes Word and Excel files with nothing but the standard library: Markdown becomes a .docx laid out the way a Chinese
office expects it, tables become an .xlsx with real numbers, dates and formulas."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple
from xml.sax.saxutils import escape as _escape

from .office import column_name, column_number

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
Picture = Callable[[str], "tuple[bytes, str, int, int] | None"]  # what stands in ![](…) -> (bytes, "png" / "jpeg" / "gif", width, height)


def esc(s: str) -> str:
    """For XML, without the control characters it cannot hold."""
    return _escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]", "", s), {'"': "&quot;"})


def zipped(parts: dict[str, str | bytes], still: bool = False) -> bytes:
    """still: without the time, so that the same parts make the same file."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            what = zipfile.ZipInfo(name) if still else name
            z.writestr(what, data if isinstance(data, bytes) else data.encode("utf-8"), zipfile.ZIP_DEFLATED)
    return out.getvalue()


def core(title: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (HEAD + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{esc(title)}</dc:title><dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>')


def rels_part(items: list[tuple[str, str, str]]) -> str:
    return HEAD + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + "".join(
        f'<Relationship Id="{i}" Type="{t if t.startswith("http") else REL + "/" + t}" Target="{esc(target)}"'
        + (' TargetMode="External"' if t == "hyperlink" else "") + "/>" for i, t, target in items) + "</Relationships>"


def with_books(folder: str, charts: list[tuple[str, bytes]]) -> dict[str, str | bytes]:
    """The parts of a document or of slides that hold its charts, each with its workbook."""
    return {name: x for i, (xml, book) in enumerate(charts, 1) for name, x in (
        (f"{folder}/charts/chart{i}.xml", xml), (f"{folder}/embeddings/Microsoft_Excel_Worksheet{i}.xlsx", book),
        (f"{folder}/charts/_rels/chart{i}.xml.rels", rels_part([("rId1", "package", f"../embeddings/Microsoft_Excel_Worksheet{i}.xlsx")])))}


def types_part(defaults: dict[str, str], parts: dict[str, str]) -> str:
    return HEAD + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' + "".join(
        f'<Default Extension="{k}" ContentType="{v}"/>' for k, v in defaults.items()) + "".join(
        f'<Override PartName="/{k}" ContentType="{v}"/>' for k, v in parts.items()) + "</Types>"


TOP_RELS = [("rId1", "officeDocument", ""), ("rId2", "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties", "docProps/core.xml")]
CORE_TYPE = "application/vnd.openxmlformats-package.core-properties+xml"
XML_TYPES = {"rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml"}


# ---------- Markdown to Word ----------

def _style(sid: str, name: str, ppr: str = "", rpr: str = "", based: str = "Normal", more: str = "") -> str:
    return (f'<w:style w:type="paragraph" w:styleId="{sid}"{" w:default=" + chr(34) + "1" + chr(34) if sid == "Normal" else ""}><w:name w:val="{name}"/>'
            + (f'<w:basedOn w:val="{based}"/>' if sid != "Normal" else "") + more + f"<w:qFormat/><w:pPr>{ppr}</w:pPr><w:rPr>{rpr}</w:rPr></w:style>")


def _heading(n: int, size: int, before: int) -> str:
    black = '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="黑体"/><w:b/>'
    return _style(f"Heading{n}", f"heading {n}", f'<w:keepNext/><w:spacing w:before="{before}" w:after="{before // 2}"/><w:outlineLvl w:val="{n - 1}"/>',
                  f'{black}<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>', more='<w:next w:val="BodyText"/>')


# 正文 宋体 小四, 1.5 倍行距, 首行缩进两字; 标题 黑体; 表格 五号
STYLES = (HEAD + f'<w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:eastAsia="宋体" w:cs="Times New Roman"/>'
          '<w:sz w:val="24"/><w:szCs w:val="24"/><w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>'
          + _style("Normal", "Normal", '<w:spacing w:line="360" w:lineRule="auto"/>')
          + _style("BodyText", "Body Text", '<w:ind w:firstLineChars="200" w:firstLine="480"/><w:jc w:val="both"/>')
          + _style("Title", "Title", '<w:spacing w:before="240" w:after="240"/><w:jc w:val="center"/><w:outlineLvl w:val="0"/>',
                   '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="黑体"/><w:b/><w:sz w:val="36"/><w:szCs w:val="36"/>', more='<w:next w:val="BodyText"/>')
          + "".join(_heading(n, size, before) for n, size, before in ((1, 32, 240), (2, 28, 200), (3, 24, 160), (4, 24, 120), (5, 24, 120), (6, 24, 120)))
          + _style("ListParagraph", "List Paragraph")
          + _style("TableText", "Table Text", '<w:spacing w:before="40" w:after="40" w:line="280" w:lineRule="auto"/>', '<w:sz w:val="21"/><w:szCs w:val="21"/>')
          + _style("Quote", "Quote", '<w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="BFBFBF"/></w:pBdr><w:ind w:left="360"/>', '<w:color w:val="595959"/>')
          + _style("CodeText", "Code Text", '<w:shd w:val="clear" w:color="auto" w:fill="F2F2F2"/><w:spacing w:line="260" w:lineRule="auto"/>',
                   '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="宋体"/><w:sz w:val="19"/><w:szCs w:val="19"/>')
          + _style("Footer", "footer", '<w:jc w:val="center"/>', '<w:sz w:val="18"/><w:szCs w:val="18"/>') + "</w:styles>")


def _numbering(starts: list[int]) -> str:
    def plan(aid: int, levels: list[tuple[str, str]]) -> str:
        return f'<w:abstractNum w:abstractNumId="{aid}"><w:multiLevelType w:val="hybridMultilevel"/>' + "".join(
            f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="{how}"/><w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
            f'<w:pPr><w:ind w:left="{480 * (i + 1)}" w:hanging="480"/></w:pPr></w:lvl>' for i, (how, text) in enumerate(levels)) + "</w:abstractNum>"
    dots = [("bullet", s) for s in "•◦▪•◦▪"]
    counts = [("decimal", "%1."), ("decimal", "（%2）"), ("decimalEnclosedCircle", "%3"), ("lowerLetter", "%4."), ("lowerRoman", "%5."), ("decimal", "%6.")]
    return HEAD + f"<w:numbering {W}>" + plan(0, dots) + plan(1, counts) + '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>' + "".join(
        f'<w:num w:numId="{i}"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="{n}"/></w:lvlOverride></w:num>'
        for i, n in enumerate(starts, 2)) + "</w:numbering>"


# (a row of underscores is a blank to be filled in, and 10*20*30 is a size)
INLINE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|~<>])|(`+)(.+?)\2|!\[([^\]]*)\]\(\s*<?([^)>]+?)>?\s*\)|\[([^\]]+)\]\(\s*<?([^)\s>]+)>?[^)]*\)"
                     r"|\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<!\w)__(?=[^\s_])(.+?)(?<=[^\s_])__(?!\w)|~~(?=\S)(.+?)(?<=\S)~~|(?<!\d)\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)"
                     r"|(?<!\w)_(?=[^\s_])(.+?)(?<=[^\s_])_(?!\w)|<br\s*/?>", re.S)


def literal(rows: list[list[str]]) -> list[list[str]]:
    """The cells of an Excel file, 箱子*大*, as Markdown that says just that."""
    return [[re.sub(r"([\\`*_\[\]~<>!])", r"\\\1", c) for c in r] for r in rows]


def bare(text: str) -> str:
    """The words without their marks."""
    return INLINE.sub(lambda m: m[1] or m[3] or m[4] or bare(next((g for g in (m[6], *m.groups()[7:]) if g), "")), text)


def _columns(rows: list[list[str]], across: int) -> list[int]:
    """Each as wide as its longest words. Where there is not so much room the short ones are, and the long ones share what is left."""
    need = [220 + 110 * max(4, *(width(bare(x)) for r in rows for x in re.split(r"<br\s*/?>", r[i]))) for i in range(len(rows[0]))]  # (220: the margins of a cell)
    if sum(need) <= across:
        return [round(across * w / sum(need)) for w in need]
    long, left = set(range(len(need))), across
    while short := {i for i in long if need[i] <= left / len(long)}:
        long -= short
        left -= sum(need[i] for i in short)
    share = {i: min(need[i], 2 * left / len(long)) for i in long}
    return [round(left * share[i] / sum(share.values())) if i in long else w for i, w in enumerate(need)]


class _Doc:
    def __init__(self, picture: Picture | None):
        self.picture, self.body, self.starts = picture, [], []
        self.rels: list[tuple[str, str, str]] = []
        self.media: dict[str, bytes] = {}
        self.charts: list[tuple[str, bytes]] = []  # each with its workbook

    def rel(self, what: str, target: str) -> str:
        self.rels.append((f"rId{len(self.rels) + 10}", what, target))
        return self.rels[-1][0]

    @staticmethod
    def run(text: str, props: str = "") -> str:
        parts = "<w:tab/>".join("<w:br/>".join(f'<w:t xml:space="preserve">{esc(y)}</w:t>' if y else "" for y in x.split("\n")) for x in text.split("\t"))
        return f"<w:r>{f'<w:rPr>{props}</w:rPr>' if props else ''}{parts}</w:r>" if text else ""

    def inline(self, text: str, props: str = "") -> str:
        out, at = [], 0
        for m in INLINE.finditer(text):
            out.append(self.run(text[at:m.start()], props))
            at = m.end()
            plain, _, code, alt, src, words, url, bold, bold2, strike, italic, italic2 = m.groups()
            if plain is not None:
                out.append(self.run(plain, props))
            elif code is not None:
                out.append(self.run(code, '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="宋体"/>' + props))
            elif src is not None:
                out.append(self.image(src, alt) or self.run(f"[{alt or src}]", props))
            elif url is not None:
                rid = self.rel("hyperlink", url)
                out.append(f'<w:hyperlink r:id="{rid}">{self.inline(words, props + LINK)}</w:hyperlink>')
            elif bold or bold2:
                out.append(self.inline(bold or bold2, "<w:b/>" + props))
            elif strike:
                out.append(self.inline(strike, "<w:strike/>" + props))
            elif italic or italic2:
                out.append(self.inline(italic or italic2, "<w:i/>" + props))
            else:
                out.append("<w:r><w:br/></w:r>")
        out.append(self.run(text[at:], props))
        return "".join(out)

    def image(self, src: str, alt: str) -> str:
        found = self.picture(src) if self.picture else None
        if not found:
            return ""
        data, ext, w, h = found
        name = f"media/image{len(self.media) + 1}.{ext}"
        self.media["word/" + name] = data
        rid, n = self.rel("image", name), len(self.media) + len(self.charts)
        cx = min(int(w * 9525), 5274310)  # 96 dots to the inch, at most the width of the text (14.65 cm)
        cy = int(cx * h / max(1, w))
        if cy > 8000000:
            cx, cy = int(cx * 8000000 / cy), 8000000
        return ('<w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                f'<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{n}" name="图 {n}" descr="{esc(alt)}"/>'
                '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                f'<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="{n}" name="{esc(name[6:])}"/><pic:cNvPicPr/></pic:nvPicPr>'
                f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
                '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')

    def chart(self, chart: Any, book: bytes) -> str:
        """A paragraph with a chart (office_charts.Chart) and nothing else."""
        from . import office_charts  # it needs this file
        look = office_charts.paper_look(chart)
        self.charts.append((office_charts.xml(chart, look, book="rId1"), book))
        rid, n = self.rel("chart", f"charts/chart{len(self.charts)}.xml"), len(self.media) + len(self.charts)
        return ('<w:p><w:pPr><w:pStyle w:val="Normal"/><w:spacing w:before="120" w:after="120" w:line="240" w:lineRule="auto"/><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
                '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" distT="0" distB="0" distL="0" distR="0">'
                f'<wp:extent cx="{round(look.across * 914400)}" cy="{round(look.down * 914400)}"/><wp:docPr id="{n}" name="图表 {n}" descr="{esc(office_charts.said(chart))}"/><wp:cNvGraphicFramePr/>'
                f"{office_charts.frame(rid)}</wp:inline></w:drawing></w:r></w:p>")

    def paragraph(self, text: str, style: str = "BodyText", ppr: str = "") -> str:
        if re.fullmatch(r"\s*!\[[^\]]*\]\([^)]+\)\s*", text):
            style, ppr = "Normal", '<w:jc w:val="center"/>'
        return f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{ppr}</w:pPr>{self.inline(text)}</w:p>'

    def table(self, rows: list[list[str]], aligned: list[str]) -> str:
        widths = _columns(rows, 8306)
        borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="7F7F7F"/>' for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
        out = [f'<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:jc w:val="center"/><w:tblBorders>{borders}</w:tblBorders>'
               '<w:tblCellMar><w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>'
               + "".join(f'<w:gridCol w:w="{w}"/>' for w in widths) + "</w:tblGrid>"]
        for i, r in enumerate(rows):
            out.append("<w:tr>" + ("<w:trPr><w:cantSplit/><w:tblHeader/></w:trPr>" if not i else "<w:trPr><w:cantSplit/></w:trPr>"))
            for j, cell in enumerate(r):
                shade = '<w:shd w:val="clear" w:color="auto" w:fill="EDEDED"/>' if not i else ""
                place = "center" if not i else aligned[j]
                out.append(f'<w:tc><w:tcPr><w:tcW w:w="{widths[j]}" w:type="dxa"/>{shade}<w:vAlign w:val="center"/></w:tcPr><w:p><w:pPr><w:pStyle w:val="TableText"/>'
                           f'<w:jc w:val="{place}"/></w:pPr>{self.inline(cell, "<w:b/>" if not i else "")}</w:p></w:tc>')
            out.append("</w:tr>")
        return "".join(out) + '</w:tbl><w:p><w:pPr><w:pStyle w:val="TableText"/></w:pPr></w:p>'


LINK = '<w:color w:val="0563C1"/><w:u w:val="single"/>'


def width(s: str) -> int:
    """How wide it looks: a Chinese character counts twice."""
    return sum(2 if ord(c) > 0x2E7F else 1 for c in s)


def split_row(line: str) -> list[str]:
    s = line.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") and not s.endswith("\\|") else s
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


_RULE = re.compile(r"\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")


def is_table(lines: list[str], i: int) -> bool:
    return i + 1 < len(lines) and "|" in lines[i] and "-" in lines[i + 1] and bool(_RULE.match(lines[i + 1])) and len(split_row(lines[i])) == len(split_row(lines[i + 1]))


_CHART = re.compile(r"(?:([*+•-]|\d{1,2}[.)、]) |> ?|#{1,6} )?(?:[\u2190-\u2bff\U0001f000-\U0001faff\ufe0f]+ ?)?(?:[\[【（(] ?)?(?:(?:此处|这里)?(?:插入|生成|添加|[加放配画])(?:一?[个张])?)?"
                    r"(图表|图|chart)(?: ?(?:类型|种类))?(?: ?(\d{1,2}|[一二三四五六七八九十]{1,2}))?(?: ?[（(] ?([^（()）]{1,12}) ?[)）])? ?[:：] ?(.*)", re.I)


class ChartWords(NamedTuple):
    """A line 图表：…"""
    point: str  # its mark, when it is a point of a list
    own: bool  # 图表; not 图, or one with a number, which begin a caption as well
    inside: str  # 图表（柱形图）：
    rest: str


def chart_words(line: str) -> ChartWords | None:
    if "图" not in line and "chart" not in line.lower():
        return None
    s = " ".join(re.sub(r"\*\*|(?<!\w)__|__(?!\.?\w)|`", "", line).split())
    m = _CHART.fullmatch(re.sub(r"^([*_])(\S.*?)\s?\1$", r"\2", s))  # *图表：柱形图*
    return ChartWords(m[1] or "", m[2] != "图" and not m[3], m[4] or "", m[5]) if m else None


def table_at(lines: list[str], i: int) -> tuple[list[list[str]], list[str], int]:
    """The table that begins at line i: its rows, how each column is aligned, and the line after it."""
    marks = split_row(lines[i + 1])
    aligned = ["center" if m.startswith(":") and m.endswith(":") else "right" if m.endswith(":") else "left" for m in marks]
    rows, j, barred = [split_row(lines[i])], i + 2, lines[i].lstrip().startswith("|")  # (without the bars at its sides, 图表：各店 | 3 is a row like any other)
    while j < len(lines) and "|" in lines[j] and not (barred and chart_words(lines[j])):
        r = split_row(lines[j])
        rows.append((r + [""] * len(marks))[:len(marks)])
        j += 1
    return rows, aligned, j


def _no_file(w: Any) -> Any:
    from . import office_wish  # it needs this file
    raise office_wish.Cannot("这里不能从 Excel 文件取数。先把数写成表格。")


def word(text: str, picture: Picture | None = None, told: list[str] | None = None, copy: Callable[[Any], Any] = _no_file) -> bytes:
    """told: gets a line for every chart that was put in. None: there are none, a line 图表：… is words like any other: in the minutes of a meeting, in a conversation, it was only spoken of.
    copy: office_charts.Copy."""
    from . import office_charts, office_wish  # they need this file
    d, lines = _Doc(picture), text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    marks: dict[int, tuple[str, Any]] = {}  # what stands where in the body, as far as charts have to know it: office_charts.in_text
    at, later = office_wish.at_tables(lines) if told is not None else [], ""  # later: a chart that a heading asks for, until its table comes
    heads = [m for m in (re.match(r"(#{1,6})\s+(.+?)\s*#*$", x) for x in lines) if m]
    titled = bool(heads) and len(heads[0][1]) == 1 and sum(len(m[1]) == 1 for m in heads) == 1  # the only "# " is the title
    title = heads[0][2] if heads else ""
    i, words, counting = 0, [], {}

    def asked(i: int) -> tuple[str, int]:
        """The line i, when it asks for a chart, and the line after all that belongs to it."""
        line, after = office_wish.gathered(lines, i) if told is not None and chart_words(lines[i]) else ("", i)
        return (line.strip(), after) if line and office_wish.asks(line, alone=not at[i]) else ("", i)

    def ask(line: str) -> None:
        marks[len(d.body)] = "asked", line
        d.body.append("")

    def flush() -> None:
        if words:
            marks[len(d.body)] = "words", [*words]
            joined = words[0]
            for w in words[1:]:  # a line that goes on: a space only between two Latin words
                joined += ("\n" if joined.endswith("  ") else " " if joined[-1:].isascii() and w[:1].isascii() else "") + w
            d.body.append(d.paragraph(re.sub(r" +\n", "\n", joined).strip()))
            words.clear()
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        fence = re.match(r"\s*(`{3,}|~{3,})", line)
        item = re.match(r"(\s*)([-*+]|\d{1,4}[.)、])\s+(.*)", line)
        chart, after = asked(i) if not fence else ("", i)
        if fence:
            flush()
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence[1]):
                d.body.append(f'<w:p><w:pPr><w:pStyle w:val="CodeText"/></w:pPr>{d.run(lines[i])}</w:p>')
                i += 1
        elif chart and s[0] != "#":
            flush()
            ask(chart)
            i = after
            continue
        elif not s:
            flush()
            if i + 1 < len(lines) and not re.match(r"\s*([-*+]|\d{1,4}[.)、])\s+|\s{2,}\S", lines[i + 1]):
                counting = {}
        elif s in ("\\newpage", "\\pagebreak"):
            flush()
            d.body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        elif re.match(r"#{1,6}\s+\S", s):
            flush()
            if later:  # what looked like its table was none: it is told so
                ask(later)
                later = ""
            counting = {}
            level, words_ = len(s) - len(s.lstrip("#")), re.sub(r"\s+#+$", "", s.lstrip("#").strip())
            level = level if not titled else level - 1
            under = _under(lines, after) if chart else []
            tables = any(is_table(under, k) for k in range(len(under)))
            own = bool(chart) and office_wish.takes(chart, tables or at[i])
            again = any(office_wish.twice(chart, x) for x in under)
            if chart and not own and not again and office_wish.at_tables(lines, True)[i]:  # right below its table, and none right below it
                ask(chart)
                i = after
                continue
            if again or own or tables:  # ### 图表：柱形图，标题：各店销售额, and its table
                words_, later, i = office_wish.heading(chart), "" if again or own else chart, after - 1
            marks[len(d.body)] = "head", words_
            d.body.append(d.paragraph(words_, "Title" if level == 0 else f"Heading{min(6, level)}"))
            if own and not again:  # its numbers are in an Excel file
                ask(chart)
        elif re.fullmatch(r"(-\s*){3,}|(\*\s*){3,}|(_\s*){3,}", s):
            flush()
            d.body.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="BFBFBF"/></w:pBdr></w:pPr></w:p>')
        elif is_table(lines, i):
            flush()
            rows, aligned, i = table_at(lines, i)
            marks[len(d.body)] = "table", rows
            d.body.append(d.table(rows, aligned))
            if later:
                ask(later)
                later = ""
            continue
        elif s.startswith(">"):
            flush()
            d.body.append(d.paragraph(s.lstrip("> ").strip(), "Quote"))
        elif item:
            flush()
            level, more = min(5, len(item[1].expandtabs(4)) // 2), item[3]
            if len(item[1].expandtabs(4)) == 3:
                level = 1
            while i + 1 < len(lines) and re.match(r"\s{2,}\S", lines[i + 1]) and not re.match(r"\s*([-*+]|\d{1,4}[.)、])\s+|\s*(`{3}|~{3})", lines[i + 1]) and not is_table(lines, i + 1) and not asked(i + 1)[0]:
                i += 1
                more += "\n" + lines[i].strip()
            if item[2] in "-*+":
                num = 1
                counting = {k: v for k, v in counting.items() if k < level}
                if (box := re.match(r"\[([ xX])\]\s+", more)):
                    more = ("☑ " if box[1] in "xX" else "☐ ") + more[box.end():]
            else:
                counting = {k: v for k, v in counting.items() if k <= level}
                if not counting:
                    d.starts.append(int(re.match(r"\d+", item[2])[0]))
                num = counting.setdefault(level, counting.get(min(counting), 0) if counting else len(d.starts) + 1)
            d.body.append(d.paragraph(more, "ListParagraph", f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num}"/></w:numPr>'))
        else:
            words.append(line.strip() + ("  " if line.endswith("  ") else ""))
        i += 1
    flush()
    if later:
        ask(later)
    if told is not None:
        drawn, gone, said = office_charts.in_text(marks, len(d.body), copy)
        for k in gone:
            d.body[k] = ""
        for k in sorted(drawn):
            chart_, book, tabled = drawn[k]
            d.body[k] = (d.table(*chart_.table()) if tabled else "") + d.chart(chart_, book)
        told += said
    body = "".join(d.body) or "<w:p/>"
    section = ('<w:sectPr><w:footerReference w:type="default" r:id="rId3"/><w:pgSz w:w="11906" w:h="16838"/>'
               '<w:pgMar w:top="1440" w:right="1800" w:bottom="1440" w:left="1800" w:header="851" w:footer="992" w:gutter="0"/></w:sectPr>')
    page = "".join(f'<w:r><w:fldChar w:fldCharType="{t}"/></w:r>' if t != "PAGE" else '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
                   for t in ("begin", "PAGE", "separate")) + '<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml."
    return zipped({
        "[Content_Types].xml": types_part({**XML_TYPES, "png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", **({"xlsx": office_charts.BOOK_TYPE} if d.charts else {})},
                                      {"word/document.xml": kind + "document.main+xml", "word/styles.xml": kind + "styles+xml",
                                       "word/numbering.xml": kind + "numbering+xml", "word/footer1.xml": kind + "footer+xml", "docProps/core.xml": CORE_TYPE,
                                       **{f"word/charts/chart{n}.xml": office_charts.TYPE for n in range(1, len(d.charts) + 1)}}),
        "_rels/.rels": rels_part([(i, t, target or "word/document.xml") for i, t, target in TOP_RELS]),
        "word/document.xml": HEAD + f"<w:document {W}><w:body>{body}{section}</w:body></w:document>",
        "word/_rels/document.xml.rels": rels_part([("rId1", "styles", "styles.xml"), ("rId2", "numbering", "numbering.xml"), ("rId3", "footer", "footer1.xml"), *d.rels]),
        "word/styles.xml": STYLES, "word/numbering.xml": _numbering(d.starts),
        "word/footer1.xml": HEAD + f'<w:ftr {W}><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>{page}</w:p></w:ftr>',
        "docProps/core.xml": core(title), **d.media, **with_books("word", d.charts)})


# ---------- tables to Excel ----------

S_NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
PLAIN, HEADER, DATE, MOMENT, PERCENT, PERCENT2, WHOLE, MONEY, UP, UP_PERCENT, UP_PERCENT2 = range(1, 12)  # 0 is the sheet's own: a border there is ignored
SHEET_STYLES = (HEAD + f'<styleSheet {S_NS}><numFmts count="5"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/><numFmt numFmtId="165" formatCode="yyyy\\-mm\\-dd\\ hh:mm"/>'
                '<numFmt numFmtId="166" formatCode="\\+General;\\-General;General"/><numFmt numFmtId="167" formatCode="\\+0%;\\-0%;0%"/><numFmt numFmtId="168" formatCode="\\+0.00%;\\-0.00%;0.00%"/></numFmts>'
                '<fonts count="2"><font><sz val="11"/><name val="等线"/></font><font><b/><sz val="11"/><name val="等线"/></font></fonts>'
                '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
                '<fill><patternFill patternType="solid"><fgColor rgb="FFEDEDED"/></patternFill></fill></fills>'
                '<borders count="2"><border/><border>' + "".join(f'<{s} style="thin"><color rgb="FFBFBFBF"/></{s}>' for s in ("left", "right", "top", "bottom")) + "</border></borders>"
                '<cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="12"><xf/>'
                + "".join(f'<xf numFmtId="{fmt}" fontId="{font}" fillId="{fill}" borderId="1" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
                          f'<alignment vertical="center" wrapText="1"{place}/></xf>' for fmt, font, fill, place in (
                              (0, 0, 0, ""), (0, 1, 2, ' horizontal="center"'), (164, 0, 0, ""), (165, 0, 0, ""), (9, 0, 0, ""), (10, 0, 0, ""), (3, 0, 0, ""), (4, 0, 0, ""),
                              (166, 0, 0, ""), (167, 0, 0, ""), (168, 0, 0, "")))
                + "</cellXfs></styleSheet>")


def _serial(s: str) -> tuple[float, int] | None:
    m = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", s)
    if not m or not 1901 <= int(m[1]) <= 9999:
        return None
    try:
        at = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 0), int(m[5] or 0), int(m[6] or 0))
    except ValueError:
        return None
    d = at - datetime(1899, 12, 30)
    return d.days + d.seconds / 86400, MOMENT if m[4] else DATE


def holds(text: str) -> tuple[str, str, int]:
    """(what a cell with these words holds: number, percent, day, formula, words, or "" for nothing; its value as the file has it; its look). Long numbers (a phone,
    an ID card) and ones that begin with 0 are words: Excel would round or shorten them."""
    t = str(text).strip()
    if t.startswith("=") and len(t) > 1 and "|" not in re.sub(r'"[^"]*"', "", t):
        return "formula", t[1:], PLAIN
    up = bool(re.match(r"[+＋]\d", t))  # +5.2%
    s = t[1:] if up else re.sub(r"^[−–－](?=\d)", "-", t)
    n = s[1:] if s[:1] in "¥￥" else s
    if re.fullmatch(r"-?(0|[1-9]\d{0,9})(\.\d{1,10})?", n, re.A):
        return "number", n, UP if up else PLAIN if n == s else MONEY
    if re.fullmatch(r"-?[1-9](\.\d{1,16})?[eE][-+]\d{1,3}", n, re.A):  # 1.5E-05, as Excel and other programs write it
        return ("number", n, PLAIN) if n == s and not up and float(n) - float(n) == 0 else ("words", t, PLAIN)
    if re.fullmatch(r"-?[1-9]\d{0,2}(,\d{3})+(\.\d{1,10})?", n, re.A):
        return "number", n.replace(",", ""), MONEY if "." in n else WHOLE
    if (m := re.fullmatch(r"(-?\d{1,6}(?:\.(\d{1,8}))?)[%％]", s, re.A)):
        return "percent", f"{float(m[1]) / 100:.12g}", (UP_PERCENT2 if up else PERCENT2) if m[2] else UP_PERCENT if up else PERCENT
    if (day := _serial(t)):
        return "day", f"{day[0]:.10g}", day[1]
    return "words" if t else "", t, PLAIN


def cell(ref: str, text: str, style: int | str = PLAIN, typed: bool = True) -> str:
    """One cell: a number, a date, a percentage, a formula, or words."""
    s = str(text)
    what, value, look = holds(s) if typed else ("words", s, PLAIN)
    if what == "formula":
        return f'<c r="{ref}" s="{style}"><f>{esc(value)}</f></c>'
    if what in ("number", "percent", "day"):
        return f'<c r="{ref}" s="{look if style == PLAIN else style}"><v>{value}</v></c>'
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{esc(s)}</t></is></c>' if s else f'<c r="{ref}" s="{style}"/>'


@dataclass
class Sheet:
    name: str
    rows: list[list[str]]
    tables: list[tuple[int, int]]  # where in it a table begins, and how many rows it has
    charts: list[tuple[str, int]]  # the lines 图表：…, and to which of the tables each belongs


def whose(order: list[str | None], tables: list[list[list[str]]]) -> list[int]:
    """To which table each line 图表：… belongs, in the order they stand in (None: a table; "": words): to the one above it; to the one below when the very first stands above its table, or
    when words part it from the one above and the one below has no such line of its own. Where that is not certain the names in the line decide: 标题：各店销售额 is of the table with 销售额 in it.
    -1: there is no table. tables: their rows."""
    from .office_choice import speaks_of  # it needs this file
    out, above, count = [], 0, order.count(None)
    lines = [x for x in order if x != ""]
    before = bool(count and lines[0])
    at = [i for i, x in enumerate(order) if x is None]
    each = not before and all(any(order[a + 1:b]) for a, b in zip(at, [*at[1:], len(order)]))  # every table has a line below it: then only names that the one above does not have speak for the next
    for i, x in enumerate(order):
        above += x is None
        if not x:
            continue
        next_ = order[i - 1] == "" and order[i + 1:i + 2] == [None] and not any(order[i + 2:i + 3])
        over, under = (next((y for y in some if not y), "") for some in (order[i - 1::-1] if i else [], order[i + 1:]))  # what stands next to it, but for lines like it
        beneath = over is None and under == ""  # right below a table, and words before the next
        t = min(above, count - 1) if before and not beneath or next_ else above - 1
        if 0 < above < count and (before or not beneath) and (a := speaks_of(x, tables[above - 1])) != (b := speaks_of(x, tables[above])) and (not each or b == 3):
            t = above - (a > b)
        out.append(t)
    return out


def sheets_of(text: str) -> list[Sheet]:
    """From Markdown tables or CSV; a line "# 名字" begins the next sheet."""
    from . import office_wish  # it needs this file
    out: list[tuple[str, int, list[str]]] = []
    every = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").split("\n")
    for i, line in enumerate(every):
        head = re.match(r"(#{1,6})\s+(.+?)\s*$", line)
        asked = bool(head) and office_wish.asks(line)  # (## 图表：柱形图)
        under = _under(every, i + 1) if asked else []
        if head and not (asked and not _has_rows(under)):
            if out and len(head[1]) > out[-1][1] and not out[-1][2]:
                out.pop()  # "# 经营数据" and at once "## 各店销售额": the title of them all, and no sheet
            out.append((office_wish.heading(line) if asked else head[2], len(head[1]), [line] if asked and not any(office_wish.twice(line, x) for x in under) else []))
        elif line.strip() or out and out[-1][2]:
            if not out:
                out.append(("", 0, []))
            out[-1][2].append(line)
    sheets, used = [], set()
    for n, (name, _, lines) in enumerate(out or [("", 0, [])], 1):
        while lines and not lines[-1].strip():
            lines.pop()
        first = next((i for i in range(len(lines)) if is_table(lines, i)), -1)
        tables: list[tuple[int, int]] = []
        its: list[list[list[str]]] = []
        order: list[str | None] = []
        if first >= 0:
            rows, i = [], 0
            while i < len(lines):
                if is_table(lines, i):
                    more, _, i = table_at(lines, i)
                    tables.append((len(rows) + bool(rows), len(more)))
                    its.append(more)
                    order.append(None)
                    rows += ([[]] if rows else []) + [[re.sub(r"\*\*(.+?)\*\*|`([^`]+)`", lambda m: m[1] or m[2], re.sub(r"<br\s*/?>", "\n", c)) for c in r] for r in more]
                else:
                    line, after = office_wish.gathered(lines, i)
                    if office_wish.asks(line):
                        order.append(line)
                        i = after
                        continue
                    if lines[i].strip() and not lines[i].strip().startswith("```"):
                        rows.append([lines[i].strip()])
                        order.append("")
                    i += 1
        else:
            above, lines, below, sep = _asked_in_csv([x for x in lines if not re.match(r"\s*```", x)])
            rows = list(csv.reader(lines_with_ends(lines), delimiter=sep))
            if (above or below) and (top := next((i for i, r in enumerate(rows) if sum(bool(x.strip()) for x in r) > 1), -1)) >= 0:
                tables.append((top, len(rows) - top))
                its.append(rows[top:])
            order = [*above, *[None] * len(tables), *below]
        base = " ".join(re.sub(r"[\[\]:*?/\\]", " ", name).split()).strip(" '")
        while len(base.encode("utf-16-le")) > 56:  # Excel counts so, and takes 31 with the number that may follow
            base = base[:-1]
        base = base or f"Sheet{n}"
        name, k = base, 2
        while name.lower() in used:
            name, k = f"{base} {k}", k + 1
        used.add(name.lower())
        sheets.append(Sheet(name, rows, tables, [*zip([x for x in order if x], whose(order, its))]))
    return sheets


def _under(lines: list[str], i: int) -> list[str]:
    """The lines from line i to the next heading."""
    return lines[i:next((k for k in range(i, len(lines)) if re.match(r"#{1,6}\s+\S", lines[k])), len(lines))]


def _has_rows(lines: list[str]) -> bool:
    return any(is_table(lines, k) for k in range(len(lines))) or sum(bool(re.search(r"\S[,\t]\s*\S", x)) for x in lines) > 1


def _asked_in_csv(lines: list[str]) -> tuple[list[str], list[str], list[str], str]:
    """(the lines 图表：… above the rows; the rows; those below; what parts the cells). Between the rows such a line is a row: 图：饼图,3."""
    from . import office_wish  # it needs this file
    sample = "\n".join(lines[:20])
    sep = "\t" if sample.count("\t") > sample.count(",") else ","
    many = max(map(str.count, lines[:20], [sep] * 20), default=0)

    def ask(i: int) -> tuple[str, int]:
        line, after = office_wish.gathered(lines, i)
        row = line.count(sep) == many > 0 and not re.search("[:：]", line.split(sep, 1)[1])
        return (line, after) if not row and office_wish.asks(line, alone=not many) else ("", i)
    above, below, top, end, i = [], [], 0, 0, 0
    while i < len(lines):
        line, after = ask(i)
        if line and not end:
            above.append(line)
            top = after
        elif line:
            below.append(line)
        elif lines[i].strip():
            below, end = [], i + 1  # there are more rows: what was found so far belongs to them
        i = max(after, i + 1)
    while top < end and not lines[top].strip():
        top += 1
    return above, lines[top:end], below, sep


def lines_with_ends(lines: list[str]) -> list[str]:
    return [x + "\n" for x in lines]


def _widths(rows: list[list[str]]) -> list[int]:
    """How wide each column is, in letters."""
    return [min(50, max([8] + [max(map(width, r[i].split("\n"))) for r in rows if i < len(r) and not r[i].startswith("=")]) + 2) for i in range(max((len(r) for r in rows), default=0))]


def _sheet(rows: list[list[str]], header: bool, front: bool, drawing: str = "", typed: Callable[[int, int], bool] = lambda r, c: True, one: Callable[[str, int, int], str] | None = None) -> str:
    """header: the first row is one, bold and always in sight; typed(row, column): may a number be made of these words? one(address, row, column): the cell itself."""
    one = one or (lambda ref, r, c: cell(ref, rows[r][c], HEADER if header and not r else PLAIN, not (header and not r) and typed(r, c)))
    body = "".join(f'<row r="{i}">' + "".join(one(f"{column_name(j)}{i}", i - 1, j) for j in range(len(r))) + "</row>" for i, r in enumerate(rows, 1) if r)
    view = '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>' if header else ""
    size = _widths(rows)
    cols = "<cols>" + "".join(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>' for i, w in enumerate(size, 1)) + "</cols>" if size else ""
    return (HEAD + f'<worksheet {S_NS}><sheetViews><sheetView workbookViewId="0"{" tabSelected=" + chr(34) + "1" + chr(34) if front else ""}>{view}'
            f'</sheetView></sheetViews><sheetFormatPr defaultRowHeight="16"/>{cols}<sheetData>{body}</sheetData>{drawing}</worksheet>')


def _book(names: list[str], sheets: list[str], more: dict[str, tuple[str, str]] = {}, still: bool = False, styles: str = SHEET_STYLES) -> bytes:
    """The file of these sheets, and more: {part: (its type, or "" when it needs none; what is in it)}. still: without the time."""
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    parts = {f"xl/worksheets/sheet{n}.xml": x for n, x in enumerate(sheets, 1)}
    core_type = {} if still else {"docProps/core.xml": CORE_TYPE}
    return zipped({
        "[Content_Types].xml": types_part(XML_TYPES, {"xl/workbook.xml": kind + "sheet.main+xml", "xl/styles.xml": kind + "styles+xml", **core_type,
                                                  **{p: kind + "worksheet+xml" for p in parts}, **{p: t for p, (t, _) in more.items() if t}}),
        "_rels/.rels": rels_part([(i, t, target or "xl/workbook.xml") for i, t, target in TOP_RELS[:1 if still else 2]]),
        "xl/workbook.xml": HEAD + f'<workbook {S_NS}><bookViews><workbookView/></bookViews><sheets>' + "".join(
            f'<sheet name="{esc(name)}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(names, 1)) + '</sheets><calcPr calcId="0" fullCalcOnLoad="1"/></workbook>',
        "xl/_rels/workbook.xml.rels": rels_part([*((f"rId{i}", "worksheet", f"worksheets/sheet{i}.xml") for i in range(1, len(names) + 1)), (f"rId{len(names) + 1}", "styles", "styles.xml")]),
        "xl/styles.xml": styles, **({} if still else {"docProps/core.xml": core(names[0])}), **parts, **{p: x for p, (_, x) in more.items()}}, still)


def small_book(rows: list[list[str]], name: str, words: int = 1) -> bytes:
    """The numbers of a chart that stands in another file: the names in the first row and the first column are words. The same rows make the same file. words: 0 when the first column holds numbers too."""
    return _book([name], [_sheet(rows, False, True, typed=lambda r, c: r > 0 and c >= words)], still=True)


def exact_book(rows: list[list[str | float | None]], looks: tuple[str, ...], name: str) -> bytes:
    """The same for numbers that come from cells of another workbook: as exact as they are there. looks: how the numbers of each column are written there; the last one counts for all that follow."""
    ids = range(170, 170 + len(looks))
    styles = SHEET_STYLES.replace('<numFmts count="5">', f'<numFmts count="{5 + len(looks)}">' + "".join(f'<numFmt numFmtId="{i}" formatCode="{esc(how or "General")}"/>' for i, how in zip(ids, looks)))
    like = re.search(r'<xf numFmtId="4" [^>]*>.*?</xf>', styles)[0]
    styles = styles.replace('<cellXfs count="12">', f'<cellXfs count="{12 + len(looks)}">').replace("</cellXfs>", "".join(like.replace('numFmtId="4"', f'numFmtId="{i}"') for i in ids) + "</cellXfs>")
    said = lambda v: "" if v is None else v if isinstance(v, str) else repr(v).removesuffix(".0")

    def one(ref: str, v: str | float | None, style: int) -> str:
        return f'<c r="{ref}" s="{style}"><v>{said(v)}</v></c>' if isinstance(v, float) else cell(ref, v or "", typed=False)
    return _book([name], [_sheet([[said(v) for v in r] for r in rows], False, True, one=lambda ref, r, c: one(ref, rows[r][c], 12 + min(c, len(looks) - 1)))], still=True, styles=styles)


def workbook(text: str, told: list[str] | None = None) -> bytes:
    """told: gets a line for every chart that was put in."""
    from . import office_charts  # it needs this file
    sheets, made = sheets_of(text), []
    more: dict[str, tuple[str, str]] = {}
    charts = 0
    for n, s in enumerate(sheets, 1):
        rows, drawing = s.rows, ""
        header = len(rows) > 1 and len(rows[0]) == max(map(len, rows)) and all(c.strip() and not re.fullmatch(r"[-=¥￥\d.,%/]+", c.strip()) for c in rows[0])
        if s.charts:
            drawn, empty = office_charts.beside(s, header, sum(_widths(rows)))
            rows = [["" if (i, j) in empty else x for j, x in enumerate(r)] for i, r in enumerate(rows)]
            names = [f"chart{charts + i}.xml" for i in range(1, len(drawn) + 1)]
            charts += len(drawn)
            more |= {f"xl/charts/{name}": (office_charts.TYPE, office_charts.xml(d.chart, d.look, boxed=True)) for name, d in zip(names, drawn)}
            more[f"xl/drawings/drawing{n}.xml"] = ("application/vnd.openxmlformats-officedocument.drawing+xml", office_charts.drawing(drawn))
            more[f"xl/drawings/_rels/drawing{n}.xml.rels"] = ("", rels_part([(f"rId{i}", "chart", f"../charts/{name}") for i, name in enumerate(names, 1)]))
            more[f"xl/worksheets/_rels/sheet{n}.xml.rels"] = ("", rels_part([("rId1", "drawing", f"../drawings/drawing{n}.xml")]))
            drawing = '<drawing r:id="rId1"/>'
            if told is not None:
                told += [f"表「{s.name}」{d.where}：{d.chart.told()}" for d in drawn]
        made.append(_sheet(rows, header, n == 1, drawing))
    if told and (word := office_charts.crowd([(n, t) for n, s in enumerate(sheets) for t in range(len(s.tables))], [(n, t) for n, s in enumerate(sheets) for _, t in s.charts])):
        told.append(word)
    return _book([s.name for s in sheets], made, more)
