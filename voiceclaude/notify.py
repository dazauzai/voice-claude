"""Windows notifications, for when you are looking at something else (NotifyMixin says what is worth one). The icon stays
in the notification area and the button in the taskbar stays lit until the window is looked at; a click brings it forward.
Plain Win32 (Shell_NotifyIcon), so nothing has to be installed or registered."""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from . import audio, config, testing, text as textmod
from .voice_asks import Ask

log = logging.getLogger("voiceclaude.notify")

APP_ID = "voice-claude"  # the name Windows shows above a notification, and what the taskbar groups our windows by
_CALLBACK, _WORK = 0x8001, 0x8002  # WM_APP + n: from the icon; from another thread
_CLICKS = {0x0202, 0x0405}  # WM_LBUTTONUP on the icon, NIN_BALLOONUSERCLICK
_ADD, _MODIFY, _DELETE = 0, 1, 2
_MESSAGE, _ICON, _TIP, _INFO = 1, 2, 4, 16
_OWN_ICON, _NO_SOUND, _LARGE_ICON = 4, 16, 32


class _Data(ctypes.Structure):  # NOTIFYICONDATAW
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON)]


_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_EACH = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _Class(ctypes.Structure):  # WNDCLASSW
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", _PROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class _Flash(ctypes.Structure):  # FLASHWINFO
    _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                ("dwTimeout", wintypes.DWORD)]


def _user32():
    u = ctypes.WinDLL("user32")  # our own copy: the argument types are set for nobody else
    u.CreateWindowExW.restype = u.GetForegroundWindow.restype = wintypes.HWND
    u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD] + [ctypes.c_int] * 4 \
        + [wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID]
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.LoadImageW.restype = wintypes.HANDLE
    u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    for f in (u.IsIconic, u.IsWindowVisible, u.SetForegroundWindow, u.DestroyWindow):
        f.argtypes = [wintypes.HWND]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.EnumWindows.argtypes = [_EACH, wintypes.LPARAM]
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    return u


def name_the_app() -> None:
    """Notifications say voice-claude, not Python; called before the first window is made."""
    if os.name == "nt" and not testing.under_test_runner():
        try:
            ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(APP_ID))
        except (OSError, AttributeError) as e:
            log.info("no name for notifications: %s", e)


def _ours(u, hwnd: int) -> bool:
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()


def main_window() -> int:
    """This program's window, by the end of its title; 0 when none is shown."""
    if os.name != "nt" or testing.under_test_runner():
        return 0
    u, title, found = _user32(), ctypes.create_unicode_buffer(256), []

    def look(hwnd, _):
        if _ours(u, hwnd) and u.IsWindowVisible(hwnd) and u.InternalGetWindowText(hwnd, title, 256) and title.value.endswith("voice-claude"):
            found.append(hwnd)
        return not found
    u.EnumWindows(_EACH(look), 0)
    return found[0] if found else 0


def in_front() -> int:
    """The window that has the keyboard, when it is one of ours and can be seen (Windows gives it to a minimised one, too); else 0."""
    if os.name != "nt" or testing.under_test_runner():
        return 0
    u = _user32()
    hwnd = u.GetForegroundWindow()
    return hwnd if hwnd and _ours(u, hwnd) and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd) else 0


def in_sight() -> bool:
    """Whether the window is before your eyes: you are working in it, or it is kept on top of the others (the small one)."""
    if os.name != "nt" or testing.under_test_runner() or in_front():
        return True
    u = _user32()
    hwnd = main_window()
    return bool(hwnd and u.GetWindowLongW(hwnd, -20) & 8 and not u.IsIconic(hwnd))  # GWL_EXSTYLE, WS_EX_TOPMOST


def flash(hwnd: int) -> None:
    """The window's button in the taskbar: three times, and lit from then on until the window is looked at."""
    if hwnd:
        _user32().FlashWindowEx(ctypes.byref(_Flash(ctypes.sizeof(_Flash), hwnd, 2, 3, 0)))  # FLASHW_TRAY


def bring_forward(hwnd: int) -> None:
    if hwnd:
        u = _user32()
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)  # SW_RESTORE
        if not u.SetForegroundWindow(hwnd):
            flash(hwnd)


def unfold() -> None:
    """You are asked something, or have called: not from a minimised window."""
    hwnd = main_window()
    if hwnd and _user32().IsIconic(hwnd):
        bring_forward(hwnd)


def hands_off() -> Callable[[], None]:
    """A window that opens by itself must not take the keyboard from the one you are working in, and Windows gives it to a new window when nothing was
    typed for some minutes (a film, slides). It does not until what this returns is called, or our process ends; your own clicks always count."""
    if os.name != "nt" or testing.under_test_runner():
        return lambda: None
    u = _user32()
    u.LockSetForegroundWindow(1)  # LSFW_LOCK; refused when something was typed just now, and then a new window gets nothing anyway
    return lambda: u.LockSetForegroundWindow(2) and None


def _fit(s: str, units: int) -> str:
    """What Windows has room for, counted as it counts: an emoji is two, and goes in whole or not at all."""
    s = " ".join(s.split())
    raw = s.encode("utf-16-le", "replace")
    return s if len(raw) <= 2 * units else raw[:2 * units - 2].decode("utf-16-le", "ignore") + "…"


class Notifier:
    """show() from any thread; on_click runs on this object's own thread, which owns the icon."""

    def __init__(self, icon: Path, on_click: Callable[[], None]):
        self.icon, self.on_click = icon, on_click
        self.events: list[int] = []  # what Windows said about the notification (the real check reads it)
        self._work: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._hwnd = 0
        self._there = False  # our icon is in the notification area

    def show(self, title: str, text: str, sound: bool = True) -> None:
        if os.name != "nt" or testing.under_test_runner():
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="notify")
                self._thread.start()
        self._put(("show", title, text, sound))

    def clear(self) -> None:
        """The window has been looked at: nothing to tell any more."""
        if self._thread is not None:
            self._put(("clear",))

    def close(self) -> None:
        if self._thread is not None:
            self._put(("close",))
            self._thread.join(2)

    def _put(self, what: tuple) -> None:
        self._work.put(what)
        if self._hwnd:
            self._u.PostMessageW(self._hwnd, _WORK, 0, 0)

    # ---------- the thread with the hidden window ----------

    def _run(self) -> None:
        self._u = u = _user32()
        shell = ctypes.WinDLL("shell32")
        shell.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_Data)]
        proc = _PROC(lambda hwnd, msg, wp, lp: self._message(hwnd, msg, wp, lp))  # kept alive by this frame
        name = f"voice-claude-notify-{id(self)}"
        u.RegisterClassW(ctypes.byref(_Class(lpfnWndProc=proc, lpszClassName=name)))
        hwnd = u.CreateWindowExW(0, name, "voice-claude", 0, 0, 0, 0, 0, None, None, None, None)
        if not hwnd:
            log.warning("no window for notifications")
            return
        small, large = (u.LoadImageW(None, str(self.icon), 1, n, n, 0x10) for n in (u.GetSystemMetrics(49), u.GetSystemMetrics(11)))
        self._data = _Data(cbSize=ctypes.sizeof(_Data), hWnd=hwnd, uID=1, uCallbackMessage=_CALLBACK, hIcon=small, hBalloonIcon=large)
        self._shell, self._hwnd = shell, hwnd
        u.PostMessageW(hwnd, _WORK, 0, 0)  # what was asked for before there was a window
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))
        self._hwnd = 0

    def _message(self, hwnd, msg, wp, lp) -> int:
        try:
            if msg == _WORK:
                while True:
                    try:
                        self._do(*self._work.get_nowait())
                    except queue.Empty:
                        return 0
            if msg == _CALLBACK:
                self.events = self.events[-20:] + [lp & 0xFFFF]
                if lp & 0xFFFF in _CLICKS:
                    self._do("clear")
                    self.on_click()
                return 0
        except Exception:
            log.exception("notification")
            return 0
        return self._u.DefWindowProcW(hwnd, msg, wp, lp)

    def _do(self, what: str, title: str = "", text: str = "", sound: bool = True) -> None:
        d = self._data
        if what == "show":
            d.uFlags = _MESSAGE | _ICON | _TIP | _INFO
            d.szTip, d.szInfoTitle, d.szInfo = "voice-claude", _fit(title, 63), _fit(text, 255) or " "
            d.dwInfoFlags = _OWN_ICON | _LARGE_ICON | (0 if sound else _NO_SOUND)
            self._there = bool(self._shell.Shell_NotifyIconW(_MODIFY if self._there else _ADD, ctypes.byref(d)))
            if not self._there:
                log.info("the notification was not taken")
        elif self._there:
            self._shell.Shell_NotifyIconW(_DELETE, ctypes.byref(d))
            self._there = False
        if what == "close":
            self._u.DestroyWindow(self._hwnd)
            self._u.PostQuitMessage(0)


class NotifyMixin:
    """通知 ([ui] notify): what you would come back for, told while the window is out of your sight: a question that waits
    for you, an answer that took a while, a background job that ended, a reply from another Claude session, what a 定时任务 came to.
    A reminder is what you have asked for: it is told with 通知 off as well. A window provides _heard_aloud(), and
    _show_line(line) to open a conversation."""

    LONG_TURN = 15.0  # seconds: an answer that comes sooner finds you still here

    def _init_notify(self) -> None:
        self.notifier = Notifier(config.ICON, self._notice_clicked)
        self._busy_since: dict[str, float] = {}  # conversation -> time.monotonic() at the start of its turn
        self._notice: str | None = None  # the conversation the notification is about ("" = none); None: nothing is shown

    def _tell(self, kind: str, data: dict) -> None:
        """An event of the service, before the window handles it."""
        what, text = self._news(kind, data)
        if kind == "remind" and in_sight() and not self._heard_aloud():
            audio.tone("listen")
        if not what or not (self.cfg.notify or kind == "remind") or in_sight():
            return
        line = str(data.get("line") or "")
        name = str((self.lines.get(line) or {}).get("name") or data.get("line_name") or "")
        elsewhere = kind in ("remind", "task_over") or kind == "done" and line != self.client.active  # its answer is not read out, or not yet
        self._notice = line
        self.notifier.show(f"{what} · {name}" if name else what, textmod.clean_for_speech(text), sound=elsewhere or not self._heard_aloud())
        flash(main_window())

    def _news(self, kind: str, data: dict) -> tuple[str, str]:
        """(what happened, in what words); ("", "") when it is worth no notification."""
        line, state = str(data.get("line") or ""), data.get("state")
        if kind == "line":
            if data.get("busy"):
                self._busy_since.setdefault(line, time.monotonic())
            else:
                self._busy_since.pop(line, None)
        elif kind == "ask":
            return "等你回答", Ask.of(data).aloud()
        elif kind == "remind":
            return "提醒", str(data.get("text") or "")
        elif kind == "task_over" and data.get("how") != "stopped":  # however short it was: nobody was waiting for it
            return {"ok": "做完了", "asks": "问你"}.get(str(data.get("how")), "没做成"), str(data.get("why") or data.get("text") or "")
        elif kind == "done" and not data.get("goes_on") and not data.get("task"):
            long = time.monotonic() - self._busy_since.pop(line, 0.0) >= self.LONG_TURN
            if data.get("status") == "error":
                return "出错了", str(data.get("why") or data.get("last") or "")
            if long and data.get("status") != "interrupted":
                return "问你" if data.get("kind") == "needs_you" else str(data.get("news") or "做完了"), str(data.get("last") or "")
        elif kind == "job" and state in ("done", "failed"):
            return "后台任务做完了" if state == "done" else "后台任务失败了", str(data.get("note") or "")
        elif kind == "relay_reply" and str(data.get("text") or "").strip():
            return f"{data.get('to') or '另一个会话'}回复了", str(data["text"])
        return "", ""

    def _tick_notify(self) -> None:
        if self.by_alarm and in_front():
            self._looked_at()
        if self._notice is not None and in_sight():
            self._notice = None
            self.notifier.clear()

    def _notice_clicked(self) -> None:  # on the notifier's thread
        line, self._notice = self._notice, None
        bring_forward(main_window())
        if line and line != self.client.active:
            self._show_line(line)
