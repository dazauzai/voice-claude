"""PDF files and pictures as text. Pages that hold words: pypdf (voiceclaude/vendor, as it comes). Pages that are pictures,
and pictures: what Windows itself recognises (ocr.ps1), which gets a small digit wrong now and then."""
from __future__ import annotations

import functools
import importlib
import importlib.util
import io
import logging
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import native_files, testing
from .office import Unreadable

VENDORED = Path(__file__).with_name("vendor") / "pypdf"
SCRIPT = Path(__file__).with_name("ocr.ps1")
MAX_BYTES = 200 * 1024 * 1024
RECOGNISED = 10  # pages in one go: about a second each
SHOWN = 4  # pages given to a model that can see
SECONDS = 25
NO_LANGUAGE = "这台电脑没有装中文的文字识别：Windows 设置 → 时间和语言 → 语言和区域 → 中文 → 语言选项里装「光学字符识别」"
_busy = threading.RLock()  # pypdf's reader is not made for two at a time
_HAN = "\u3400-\u9fff\uff00-\uffef\u3000-\u303f"
# encodings of fonts that are not in the file, as invoices and bank statements have them: pypdf 6.14 takes the first two for GB18030
# and does not know the others
_ENCODINGS = {"UniGB-UTF16": "utf-16-be", "UniGB-UCS2": "utf-16-be", "UniKS-UTF16": "utf-16-be", "GBT-EUC": "gb2312", "ETen-B5": "cp950", "ETenms-B5": "cp950",
              "B5pc": "cp950", "HKscs-B5": "big5hkscs", "90ms-RKSJ": "cp932", "90msp-RKSJ": "cp932", "KSCms-UHC": "cp949", "KSC-EUC": "cp949"}


def is_pdf(source: Path | bytes) -> bool:
    if isinstance(source, bytes):
        return b"%PDF-" in source[:1024]
    with open(source, "rb") as f:
        return b"%PDF-" in f.read(1024)


def _pypdf() -> Any:
    """It imports its own parts as "pypdf", so our copy is loaded under that name."""
    if "pypdf" not in sys.modules:
        spec = importlib.util.spec_from_file_location("pypdf", VENDORED / "__init__.py", submodule_search_locations=[str(VENDORED)])
        module = importlib.util.module_from_spec(spec)
        sys.modules["pypdf"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules["pypdf"]
            raise
        logging.getLogger("pypdf").setLevel(logging.CRITICAL)  # it complains about every untidy file
        importlib.import_module("pypdf._cmap")._predefined_cmap.update({f"/{k}-{way}": v for k, v in _ENCODINGS.items() for way in "HV"})
    return sys.modules["pypdf"]


class _Pdf:
    def __init__(self, raw: bytes):
        lib = _pypdf()
        try:
            self.reader = lib.PdfReader(io.BytesIO(raw))
            if self.reader.is_encrypted and not self.reader.decrypt(""):
                raise Unreadable("加了密码，打不开。请用户在 PDF 阅读器里去掉密码、另存一份再给")
            self.count = len(self.reader.pages)
        except Unreadable:
            raise
        except lib.errors.DependencyError as e:
            raise Unreadable("的加密方式少见，打不开。请用户用 PDF 阅读器打印成一份新的 PDF 再给") from e
        except Exception as e:  # noqa: BLE001  (whatever a broken file makes it raise)
            raise Unreadable(f"坏了，或者不是完整的 PDF，读不出来（{type(e).__name__}）") from e
        self.done: dict[int, str] = {}

    def text(self, n: int) -> str:
        """What page n (from 1) says; "" for a page that is a picture."""
        if n not in self.done:
            try:
                self.done[n] = _page_text(self.reader.pages[n - 1])
            except Exception as e:  # noqa: BLE001
                logging.getLogger("voiceclaude").info("page %s of a PDF: %s: %s", n, type(e).__name__, e)
                self.done[n] = ""
        return self.done[n]


@functools.lru_cache(maxsize=2)
def _opened(path: str, changed: int, size: int) -> _Pdf:
    return _Pdf(Path(path).read_bytes())


def _open(source: Path | bytes) -> _Pdf:
    if isinstance(source, bytes):
        return _Pdf(source)
    st = source.stat()
    if st.st_size > MAX_BYTES:
        raise Unreadable(f"太大（{st.st_size // 1048576} MB），打不开")
    return _opened(str(source), st.st_mtime_ns, st.st_size)


def count(source: Path | bytes) -> int:
    """How many pages it has. Unreadable: it cannot be opened."""
    with _busy:
        return _open(source).count


def _page_text(page: Any) -> str:
    text = page.extract_text() or ""
    if sum(len(re.findall(r"\d[\d,.]*", x)) > 1 for x in text.splitlines()) > 2:  # numbers side by side: perhaps a table
        spread = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
        lines = [x for x in spread.splitlines() if x.strip()]
        if sum(len(re.split(r" {2,}", x.strip())) > 2 for x in lines) > max(2, len(lines) * 0.3):
            text = "\n".join(re.sub(r" {4,}", "    ", x.strip()) for x in lines)
    text = "".join(c for c in text if c == "\n" or c == "\t" or c >= " ")
    if _garbled(text):
        return ""
    apart = len(re.findall(f"[{_HAN}] (?=[{_HAN}])", text))
    if apart > 20 and apart > len(re.findall(f"[{_HAN}](?=[{_HAN}])", text)):  # every letter placed on its own
        text = re.sub(f"(?<=[{_HAN}]) (?=[{_HAN}])", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _garbled(text: str) -> bool:
    """The file does not say which letters these are (they can still be read off the page)."""
    letters = [c for c in text if c > " "]
    private = sum("\ue000" <= c <= "\uf8ff" or c == "\ufffd" or "\x7f" <= c <= "\x9f" for c in letters)
    accents = sum("\xc0" <= c <= "\xff" or c in "¡¢£¤¦¨ª¬¯²³´µ¶¸¹º¼½¾¿" for c in letters)
    far = [ord(c) >> 8 for c in letters if "\u0100" <= c < "\u2000"]  # Greek, Thai, Tibetan … all on one page
    return (private + accents > len(letters) * 0.25 or len(set(far)) > 6 and len(far) > len(letters) * 0.25
            or len(re.findall(r"/(?:g|G|gid|cid|uni)\d+|\(cid:\d+\)", text)) > 20)


def wanted(pages: str, count: int) -> tuple[int, int]:
    """"" / "3" / "5-12" / "38-" -> the first and the last page."""
    m = re.fullmatch(r"(\d+)(?:\s*([-–—~～到至])\s*(\d*))?", re.sub(r"[第页\s]", "", str(pages or "")) or "1-")
    if not m:
        raise ValueError('pages 写成 "3" 或 "5-12"。')
    first = max(1, int(m[1]))
    last = min(count, int(m[3]) if m[3] else count if m[2] else first)
    if first > count:
        raise ValueError(f"只有 {count} 页。")
    return first, max(first, last)


def read(source: Path | bytes, pages: str = "", limit: int = 28_000, eyes: bool = False,
         go_on: str = '；接着读用 pages="{}-"', seen: dict[str, Any] | None = None) -> tuple[str, list[str]]:
    """These pages as text, as far as `limit` letters go, and how to go on. With eyes: pages that are pictures come as
    pictures too (data: URLs). seen: told which pages that were (first, last, of) and whether words were recognized (scan)."""
    end = time.monotonic() + SECONDS
    with _busy:
        pdf = _open(source)
        first, last = wanted(pages, pdf.count)
        out, size, n, scans = {}, 0, first, []
        while n <= last:
            text = pdf.text(n)
            if len(re.sub(r"\s", "", text)) < 8:
                if len(scans) == RECOGNISED:
                    break
                scans.append(n)
            out[n], size, n = text, size + len(text), n + 1
            if size > limit or time.monotonic() > end:
                break
    shown: list[str] = []
    if scans:
        found, shown = _scanned(source, scans, SHOWN if eyes else 0)
        for i in scans:
            out[i] = f"（这一页是图，下面是认出来的字：数字、“一”和标点可能有错）\n{found[i]}" if found.get(i) else out[i] or "（这一页是图，没有认出字）" if i in found else out[i]
    if seen is not None:
        seen.update(first=first, last=n - 1, of=pdf.count, unit="页", scan=bool(scans) and not shown and any(w and not w.startswith("（") for w in found.values()))
    text = "\n\n".join(f"## 第 {i} 页\n{t}".rstrip() for i, t in out.items())
    if len(text) > limit * 1.5:  # one enormous page
        text = text[:int(limit * 1.5)] + "\n…（这一页太长，没有显示完）"
    more = f"\n\n（到第 {n - 1} 页，共 {pdf.count} 页{go_on.format(n)}）" if n <= pdf.count else ""
    return f"共 {pdf.count} 页\n{text}{more}", shown


def pages_of(path: Path, until: float) -> Iterator[tuple[int, str]]:
    """The pages that hold words, for a search; as many as there is time for."""
    with _busy:
        pdf = _open(path)
        for n in range(1, pdf.count + 1):
            if time.monotonic() > until:
                raise TimeoutError
            yield n, pdf.text(n)


# ---------- pages that are pictures ----------

def _scanned(source: Path | bytes, scans: list[int], show: int) -> tuple[dict[int, str], list[str]]:
    with tempfile.TemporaryDirectory(prefix="vc-pdf-") as t:
        path = source
        if isinstance(source, bytes):
            path = Path(t, "a.pdf")
            path.write_bytes(source)
        try:
            words = _recognise(path, scans, Path(t) if show else None)
        except Unreadable as e:
            return {scans[0]: f"（{e}）"}, []
        made = [f for f in (Path(t, f"page-{i}.png") for i in scans[:show]) if f.is_file()]
        return words, [native_files.shrink_image(f.read_bytes()) for f in made]


def recognised(picture: Path) -> str:
    """The words in a picture, laid out as they stand there; "" when there are none. Unreadable: why it cannot be done."""
    return _recognise(picture, [], None).get(1, "")


def _recognise(path: Path, pages: list[int], out: Path | None) -> dict[int, str]:
    if testing.under_test_runner():
        raise Unreadable(testing.REFUSAL)
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), str(Path(path).resolve())]
    cmd += ["-pages", ",".join(map(str, pages))] if pages else []
    cmd += ["-out", str(out)] if out else []
    try:
        p = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=90, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable(f"里的字没有认出来（{type(e).__name__}）") from e
    if p.stdout.startswith("NO-LANGUAGE"):
        raise Unreadable(NO_LANGUAGE)
    found = laid_out(p.stdout)
    if not found:
        raise Unreadable(f"里的字没有认出来：{(p.stderr or '').strip()[:200]}")
    return found


def laid_out(told: str) -> dict[int, str]:
    """What ocr.ps1 says -> the text of each page: what stands side by side is one line, columns stay columns."""
    pages: dict[int, dict[int, list]] = {}
    for line in told.splitlines():
        if line.startswith("DONE\t"):
            pages.setdefault(int(line[5:]), {})
            continue
        f = line.split("\t", 6)
        if len(f) == 7 and f[0].isdigit():
            pages.setdefault(int(f[0]), {}).setdefault(int(f[1]), []).append((*map(int, f[2:6]), f[6]))
    return {n: _numbers(_rows([_joined(w) for w in lines.values()])) for n, lines in pages.items()}


def _numbers(text: str) -> str:
    """1，280．50 -> 1,280.50, 18：05 -> 18:05, 2026一12一24 -> 2026-12-24: it writes everything the Chinese way."""
    for wrong, right in (("[，,]", ","), ("[．·。]", "."), ("[：:]", ":"), ("[一—–]", "-")):
        text = re.sub(rf"(?<=\d) ?{wrong} ?(?=\d)", right, text)
    text = re.sub(r"(?<!\d)\d(?: \d(?!\d)){2,}", lambda m: m[0].replace(" ", ""), text)  # letters set far apart
    text = re.sub(r"(?<=\d),(?=\d\d(?!\d))", ".", text)  # 7,00 is a price
    return re.sub(r"(?<=\d) ?％", "%", text).translate({0xFF10 + i: 0x30 + i for i in range(10)})


def _joined(words: list[tuple[int, int, int, int, str]]) -> tuple[int, int, int, int, str]:
    """Words that stand side by side as one: Chinese letters without the gaps, English words with them."""
    x, y, high, text, end = words[0][0], min(w[1] for w in words), max(w[3] for w in words), "", words[0][0]
    for wx, _, ww, _, s in words:
        gap = wx - end
        both = text and re.match(f"[{_HAN}]", s) is None and re.search(f"[{_HAN}]$", text) is None
        text += ("    " if gap > high * 1.8 else " " if text and gap > high * (0.25 if both else 0.7) else "") + s
        end = wx + ww
    return x, y, end - x, high, text


def _pieces(row: list[tuple[int, int, int, int, str]]) -> list[tuple[int, int, int, int, str]]:
    """What it took for several lines, though it goes on without a gap."""
    out = [row[0]]
    for one in row[1:]:
        last = out[-1]
        if one[0] - last[0] - last[2] < max(one[3], last[3]) * 1.8:
            out[-1] = _joined([last, one])
        else:
            out.append(one)
    return out


def _rows(lines: list[tuple[int, int, int, int, str]]) -> str:
    rows: list[list] = []
    for one in sorted(lines, key=lambda a: a[1] + a[3] / 2):
        middle = one[1] + one[3] / 2
        if rows and abs(middle - sum(a[1] + a[3] / 2 for a in rows[-1]) / len(rows[-1])) < one[3] * 0.5:
            rows[-1].append(one)
        else:
            rows.append([one])
    rows = [_pieces(sorted(r)) for r in rows]
    pairs = [r for r in rows if len(r) == 2 and all(len(a[4]) > 11 for a in r)]
    if len(pairs) > 4 and len(pairs) > len(rows) * 0.5:  # a page in two columns: one after the other
        split = sorted(r[1][0] for r in pairs)[len(pairs) // 10]
        sides: tuple[list[str], list[str]] = ([], [])
        for r in rows:
            for a in r:
                sides[a[0] >= split - a[3]].append(a[4])
        return "\n".join(sides[0] + sides[1])
    return "\n".join("    ".join(a[4] for a in r) for r in rows)
