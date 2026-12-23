"""Attachments: files and pictures you hand to the line with what you say. Only paths travel: the model reads them
itself (Claude Code's Read tool opens images too), nothing is copied. The one exception is a picture that exists
only in the clipboard (a screenshot): it is written once to ~/.voice-claude/clips/ so it has a path.

Sources: files dropped on the window (WM_DROPFILES, no extra package), Ctrl+V in the window with files or a picture
in the clipboard, and the spoken 看我剪贴板 / the line's `clipboard` tool."""
from __future__ import annotations

import ctypes
import logging
import os
import time
from ctypes import wintypes
from pathlib import Path

from . import paths

log = logging.getLogger("voiceclaude.app")

HEADER = "附件（文件路径，用读文件的工具打开）："
OLD_HEADERS = ("附件（文件路径，用 Read 读）：",)  # in conversations kept from before
MAX_FILES = 8
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


# ---------- what goes to the line ----------

def with_attachments(text: str, files: list[str]) -> str:
    """The message as the line receives it: what you said, then one line per file. Nothing else is added: the
    must-read tells the model that attachments are paths to open, not to copy."""
    if not files:
        return text
    return text.rstrip() + "\n" + HEADER + "\n" + "\n".join(files)


def split(text: str) -> tuple[str, list[str]]:
    """(what you said, the files) of a message made by with_attachments."""
    for header in (HEADER, *OLD_HEADERS):
        said, sep, rest = text.rpartition("\n" + header + "\n")
        if sep:
            return said, rest.split("\n")
    return text, []


def describe(files: list[str]) -> str:
    """The transcript's one line under 你: names only, so the path noise stays out of the conversation."""
    names = [Path(f).name for f in files]
    return "附件：" + "、".join(names)


def spoken_summary(files: list[str]) -> str:
    """What the window says back when you attach by voice or by paste."""
    pics = sum(1 for f in files if Path(f).suffix.lower() in IMAGE_SUFFIXES)
    if len(files) == 1:
        return "附上了" + ("一张图" if pics else "一个文件") + f"：{Path(files[0]).name}"
    kinds = []
    if pics:
        kinds.append(f"{pics} 张图")
    if len(files) - pics:
        kinds.append(f"{len(files) - pics} 个文件")
    return "附上了" + "和".join(kinds)


def clean(candidates: list[str]) -> list[str]:
    """Existing files only, deduplicated, folders dropped (a folder is a path the model can list itself, but
    attaching one by accident is the common slip), at most MAX_FILES."""
    out: list[str] = []
    for c in candidates:
        p = str(c).strip().strip('"')
        if not p or p in out:
            continue
        if os.path.isfile(p):
            out.append(p)
        if len(out) >= MAX_FILES:
            break
    return out


# ---------- the clipboard ----------

def clips_dir() -> Path:
    return paths.CLIPS_DIR


def save_clip(image) -> str:
    """A clipboard picture (a PIL image) to ~/.voice-claude/clips/<timestamp>.png; the path."""
    d = clips_dir()
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = d / f"clip-{stamp}.png"
    n = 1
    while target.exists():
        n += 1
        target = d / f"clip-{stamp}-{n}.png"
    image.save(target, "PNG")
    return str(target)


def read_clipboard(grab=None) -> tuple[list[str], str]:
    """(files, text): the files the clipboard names (copied in Explorer), or the one file a picture in it was
    saved to; otherwise ([], the clipboard's text). grab: PIL.ImageGrab.grabclipboard (injectable for tests)."""
    if grab is None:
        try:
            from PIL import ImageGrab
        except ImportError:  # pragma: no cover
            return [], ""
        grab = ImageGrab.grabclipboard
    try:
        got = grab()
    except Exception as e:  # the clipboard is held by another program, or holds something PIL does not know
        log.info("clipboard: %s", e)
        got = None
    if isinstance(got, list):
        return clean([str(x) for x in got]), ""
    if got is not None and hasattr(got, "save"):
        try:
            return [save_clip(got)], ""
        except Exception as e:
            log.warning("clip not saved: %s", e)
            return [], ""
    return [], clipboard_text()


def clipboard_text() -> str:
    """The clipboard's text, "" when it holds none (tkinter's clipboard_get needs a widget; this does not)."""
    if os.name != "nt":  # pragma: no cover
        return ""
    CF_UNICODETEXT = 13
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    if not u32.OpenClipboard(None):
        return ""
    try:
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        k32.GlobalLock.restype = ctypes.c_void_p
        ptr = k32.GlobalLock(ctypes.c_void_p(h))
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(ctypes.c_void_p(h))
    finally:
        u32.CloseClipboard()


# ---------- files dropped on the window ----------

WM_DROPFILES = 0x0233
GWL_WNDPROC = -4

if os.name == "nt":
    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_longlong, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
else:  # pragma: no cover
    _WNDPROC = None


class DropTarget:
    """Makes a Tk toplevel accept files dragged from Explorer: shell32's DragAcceptFiles plus a window-procedure
    hook that turns WM_DROPFILES into on_drop(paths). No tkdnd, nothing to install. Call close() before the window
    is destroyed so the hook is removed first."""

    def __init__(self, hwnd: int, on_drop):
        self.hwnd = int(hwnd)
        self.on_drop = on_drop
        self._old = None
        self._proc = None
        if os.name != "nt" or not self.hwnd:  # pragma: no cover
            return
        u32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
        self._u32 = u32
        shell32.DragAcceptFiles(wintypes.HWND(self.hwnd), True)
        self._proc = _WNDPROC(self._wndproc)
        u32.SetWindowLongPtrW.restype = ctypes.c_void_p
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        u32.CallWindowProcW.restype = ctypes.c_longlong
        u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._old = u32.SetWindowLongPtrW(wintypes.HWND(self.hwnd), GWL_WNDPROC, ctypes.cast(self._proc, ctypes.c_void_p))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                files = dropped_files(wparam)
            except Exception as e:  # pragma: no cover
                log.warning("drop: %s", e)
                files = []
            try:
                self.on_drop(files)
            except Exception as e:  # pragma: no cover
                log.warning("on_drop: %s", e)
            return 0
        return self._u32.CallWindowProcW(self._old, hwnd, msg, wparam, lparam)

    def close(self) -> None:
        if self._old is not None and os.name == "nt":
            try:
                self._u32.SetWindowLongPtrW(wintypes.HWND(self.hwnd), GWL_WNDPROC, self._old)
                ctypes.windll.shell32.DragAcceptFiles(wintypes.HWND(self.hwnd), False)
            except Exception:  # pragma: no cover
                pass
            self._old = None


def dropped_files(hdrop) -> list[str]:
    """The paths in a WM_DROPFILES handle (DragQueryFileW), released afterwards."""
    shell32 = ctypes.windll.shell32
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_wchar_p, wintypes.UINT]
    shell32.DragFinish.argtypes = [ctypes.c_void_p]
    h = ctypes.c_void_p(hdrop)
    try:
        count = shell32.DragQueryFileW(h, 0xFFFFFFFF, None, 0)
        out = []
        for i in range(count):
            n = shell32.DragQueryFileW(h, i, None, 0)
            buf = ctypes.create_unicode_buffer(n + 1)
            shell32.DragQueryFileW(h, i, buf, n + 1)
            out.append(buf.value)
        return out
    finally:
        shell32.DragFinish(h)
