"""Word, Excel, PowerPoint and PDF for every engine: what is in one, a new one, changes to one. (office.py and pdf.py read
them, office_make.py and office_slides.py make them, with charts from office_charts.py (office_wish.py reads the line that asks for
one, office_choice.py says what of the table it shows), office_edit.py changes them; office_add.py puts a chart on a sheet and office_into.py into a
document or onto a slide that is there already, office_change.py changes the charts that a file has (office_order.py reads the line that asks for it); nothing here needs Office or WPS on the
computer.)"""
from __future__ import annotations

import functools
import html
import io
import os
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import native_files, office, office_edit, office_make, office_slides, office_wish, pdf

NAMES = {"docx": "Word", "xlsx": "Excel", "pptx": "PPT", "pdf": "PDF"}
SUFFIXES = office.TYPES | set(office.OLD_TYPES) | {".pdf"}
MAKES = {".docx", ".xlsx", ".pptx"}
Unreadable = office.Unreadable
# what each kind calls itself inside
_CALLED = {".docx": "wordprocessingml.document", ".dotx": "wordprocessingml.template", ".xlsx": "spreadsheetml.sheet", ".xltx": "spreadsheetml.template",
           ".pptx": "presentationml.presentation", ".potx": "presentationml.template", ".ppsx": "presentationml.slideshow"}


def kind(path: Path) -> str:
    """"docx" / "xlsx" / "pptx" / "pdf"; "old" and "locked" for ones that cannot be read; "" for any other file. By what
    is in it: an .xls from a website is often a web page."""
    try:
        what = office.kind(path) or ("pdf" if pdf.is_pdf(path) else "")
    except OSError:
        return ""
    ours = Path(path).suffix.lower() in SUFFIXES
    return what if ours or what not in ("old", "locked") else ""


def text(path: Path) -> str:
    """What is in it, as Markdown (a PDF: see pdf.read). Unreadable: with the reason."""
    st = os.stat(path)
    return _text(str(path), st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=64)
def _text(path: str, changed: int, size: int) -> str:
    return office.read(path)


def as_text(raw: bytes) -> str | None:
    """The bytes of a document as text (to show what changed); None for anything else."""
    if not raw.startswith(b"PK"):
        return None
    try:
        return office.read(raw) if office.kind(raw) else None
    except Unreadable:
        return None


def made(path: Path, content: str, told: list[str] | None = None, find: Callable[[str], Path] | None = None) -> bytes:
    """A new file of the kind its name says (MAKES), from Markdown or tables. Pictures in it are looked for beside it. told: gets a line for every chart that was put in; without it a
    Word file has none (office_make.word). find: where the name of an Excel file leads to that a chart takes its numbers from. office_wish.Cannot: a chart that was asked for cannot be drawn."""
    picture = functools.partial(_picture, path.parent)
    ext = path.suffix.lower()
    if told is not None and (line := _ordered(content)):
        raise office_wish.Cannot(f"「{line}」说的是文件里已有的图，新做的文件里还没有图。改已有的那份文件，把这一行写在 charts 里；新文件里要一张图，写「图表：柱形图，标题：…」。")
    if ext == ".xlsx":
        return office_make.workbook(content, told)
    copies = _Copies(path.parent, find)
    data = office_slides.make(content, picture, told, copies) if ext == ".pptx" else office_make.word(content, picture, told, copies)
    if told:
        told += copies.told()
    return data


def _ordered(text: str) -> str:
    """The first line of it that says what is to become of a chart, 改图：…"""
    from .office_order import orders
    return next((x.strip() for x in text.split("\n") if "图" in x[:12] and orders(x)), "")


class _Copies:
    """The charts of lines that name an Excel file (office_charts.Copy)."""

    def __init__(self, folder: Path, find: Callable[[str], Path] | None):
        from . import office_source
        self.files = office_source.Files(folder, find)

    def __call__(self, w: office_wish.Wish) -> tuple[Any, bytes]:
        from . import office_charts
        t, where = self.files.table(w)
        return office_charts.copied(t, w, where)

    def told(self) -> list[str]:
        return ["图里的数是从 Excel 抄过来的，那份 Excel 以后改了，图不会跟着变"] if self.files.read else []


def same(a: bytes, b: bytes) -> bool:
    """Are two documents alike in all but the time at which they were made?"""
    try:
        its = [{(i.filename, i.file_size, i.CRC) for i in zipfile.ZipFile(io.BytesIO(x)).infolist() if i.filename != "docProps/core.xml"} for x in (a, b)]
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        return False
    return its[0] == its[1]


def _picture(folder: Path, src: str) -> tuple[bytes, str, int, int] | None:
    p = Path(os.path.expandvars(os.path.expanduser(src.strip().removeprefix("file:///"))))
    p = p if p.is_absolute() else folder / p
    if p.suffix.lower() not in native_files.IMAGE_TYPES or not p.is_file() or native_files.secret_file(p):
        return None
    from PIL import Image
    raw = p.read_bytes()
    try:
        with Image.open(io.BytesIO(raw)) as im:
            how, (w, h) = (im.format or "").lower(), im.size
            if how not in ("png", "jpeg", "gif"):
                out = io.BytesIO()
                im.convert("RGBA" if "A" in im.getbands() else "RGB").save(out, "PNG")
                raw, how = out.getvalue(), "png"
    except (OSError, ValueError):
        return None
    return raw, how, w, h


def _as_named(path: Path, data: bytes) -> bytes:
    """The document as the kind its name says: Office refuses a template (.dotx) that was only copied to a .docx."""
    want = _CALLED.get(path.suffix.lower())
    if not want:
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        types = z.read("[Content_Types].xml").decode("utf-8", "replace")
    right = re.sub(want.split(".")[0] + r"\.(?:document|sheet|presentation|template|slideshow)\.main\+xml", want + ".main+xml", types)
    return data if right == types else office_edit.rezipped(data, {"[Content_Types].xml": right})


def edited(path: Path, raw: bytes, args: dict[str, Any]) -> bytes:
    """A Word or PowerPoint file with old_text replaced by new_text. ValueError: why not."""
    if pdf.is_pdf(raw):
        raise ValueError("PDF 改不了。请用户给原来的 Word 文件，或者读出来重新做一份 Word。")
    if office.kind(raw) == "xlsx":
        raise ValueError("Excel 的格子用 edit_sheet 改。" + "图表也用它，写 charts：「图表：…」是加一张，「改图：第 1 张图，标题：…」是改已有的，「删图：…」是删掉。" * ("图" in str(args.get("old_text") or "")))
    old, new = (str(args.get(k) or "") for k in ("old_text", "new_text"))
    asks = lambda s: [x.strip() for x in s.split("\n") if (m := office_make.chart_words(x)) and m.own and office_wish.asks(x, alone=True)]
    if not asks(old) and (line := next(iter(asks(new)), "")):
        raise ValueError(f"图表不写在 new_text 里，「{line}」在那里只会变成一行字。写在 charts 里：“{line}”，放在哪里写“，位置：…”。")
    if line := _ordered(new):
        raise ValueError(f"改图不写在 new_text 里，「{line}」在那里只会变成一行字。写在 charts 里：“{line}”。")
    return _as_named(path, office_edit.edit_words(raw, old, new,
                                                  every=bool(args.get("replace_all")), track=bool(args.get("track"))))


def with_charts(path: Path, raw: bytes, args: dict[str, Any], find: Callable[[str], Path] | None = None) -> tuple[bytes, list[str]]:
    """A Word or PowerPoint file with these charts put in or changed (args["charts"]), after the change of its words that comes with them, if one does; and what the user should know.
    ValueError: why not."""
    from . import office_into
    what = office.kind(raw)
    if what == "xlsx":
        raise ValueError("Excel 的图表用 edit_sheet 加和改，也是写 charts。")
    if what in ("old", "locked"):
        office.readable(raw)  # says why not, and what can be done
    if what not in ("docx", "pptx"):
        broken = path.suffix.lower() in (".docx", ".docm", ".dotx", ".dotm", ".pptx", ".pptm", ".potx", ".potm", ".ppsx", ".xlsx", ".xlsm")
        raise ValueError("PDF 里加不了图表，也改不了。请用户给原来的 Word 或 PPT 文件。" if pdf.is_pdf(raw) else "这个文件坏了，或者没有下载完整，打不开。请用户重新要一份。" if broken else "只有 Word、PPT 和 Excel 文件放得了图表。")
    words = str(args.get("old_text") or "") or str(args.get("new_text") or "")
    copies = _Copies(path.parent, find)
    after, notes = office_into.charts_into(edited(path, raw, args) if words else raw, args.get("charts"), copies, bool(args.get("track")), raw if words else None)
    return _as_named(path, after), [*(left_behind(raw, after) if words else []), *notes, *copies.told()]


def words(raw: bytes) -> str:
    """All words that stand in such a file, without those in its charts."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        some = [z.read(n).decode("utf-8", "replace") for n in z.namelist() if re.fullmatch(r"word/document\.xml|ppt/(?:slides|notesSlides)/\w+\.xml|xl/(?:worksheets/\w+|sharedStrings)\.xml", n)]
    return "".join(html.unescape(x) for part in some for x in re.findall(r"<(?:\w+:)?t(?:\s[^>]*)?>([^<]*)<", part))


def left_behind(before: bytes, after: bytes) -> list[str]:
    """What to say of the charts in a Word or PowerPoint file that showed what a table there says, until that was changed: they have numbers of their own."""
    kind = office.kind(after)
    if kind not in ("docx", "pptx") or b"/charts/" not in after:
        return []
    try:
        was, now = (office.charts_and_tables(raw) for raw in (before, after))
    except office.BROKEN:
        return []
    some = [(part, title, what) for part, (what, title, table, _) in now[0].items() if part in was[0]
            and any(office.says(t, table) for t in was[1]) and not any(office.says(t, table) for t in now[1])]
    if not some:
        return []
    from . import office_change
    titles, numbers = [title for _, title, *_ in now[0].values()], {t.part: i for i, t in enumerate(office_change.found(after), 1)}
    ways = [f"「改图：{f'第 {numbers[part]} 张图' if part in numbers and (not title or titles.count(title) > 1) else f'「{title or what}」'}，更新数」" for part, title, what in some]
    return [f"{'、'.join(f'「{title or what}」' for _, title, what in some)}这{'张' if len(some) == 1 else '几张'}图画的还是原来的数：图不跟着表格变。要一起改，在 charts 里写{'、'.join(ways)}。"]


def with_cells(path: Path, raw: bytes, cells: Any = None, charts: Any = None) -> tuple[bytes, list[str]]:
    """An Excel file with these cells set and these charts put in or changed, and what the user should know. ValueError: why not."""
    from . import office_add
    said = office_add.lines_of(charts) if charts else []
    if isinstance(cells, str):  # "B3=1200", one in a line
        its = [re.fullmatch(r"((?:.+!)?\$?[A-Za-z]{1,3}\$?\d+)\s*[=:：]\s*(.*)", x.strip()) for x in cells.splitlines() if x.strip()]
        try:
            cells = {m[1]: m[2] for m in its} if all(its) else json.loads(cells) or {}
        except ValueError:
            cells = {} if cells.strip().lower() in ("none", "无") else [cells]
    if path.suffix.lower() in (".csv", ".tsv") and said:
        raise ValueError("CSV 只存文字，放不了图表。照它的内容新做一份 .xlsx，表格下面写「图表：…」，并告诉用户。")
    if not (isinstance(cells, dict) and cells) and (cells or not said):
        raise ValueError('要给 cells，例如 {"B3": "1200", "销售!C4": "=SUM(C2:C3)"}；加图表给 charts，例如 "图表：柱形图，标题：各店销售额"。')
    cells = {str(k): "" if v is None else v if isinstance(v, str) else f"{v}" for k, v in (cells or {}).items()}
    after, notes = office_edit.edit_cells(raw, cells) if cells else (raw, [])
    more: list[str] = []
    if said:
        after, more = office_add.charts_into(after, said, raw if cells else None, str(path))
    return _as_named(path, after), [*(office_edit.left_out(raw, after, cells) if cells else []), *notes, *more]
