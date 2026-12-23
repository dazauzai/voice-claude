"""The whiteboard window: Excalidraw in its own window (pywebview over the WebView2 runtime), showing the page the
background service serves at /board for one project. Started as its own process:

    pythonw -X utf8 -m voiceclaude.board_window --project p-xxxx --name 项目名

The project id and the run's board token (daemon.json) go into the page's URL; the page talks to the service from
there. The window's title ends with "— voice-claude", so the desktop tools treat it as one of ours (never clicked,
marked in screenshots)."""
from __future__ import annotations

import argparse
import logging
import sys
from urllib.parse import urlencode

from . import daemon, standby, testing, webwindow

log = logging.getLogger(__name__)


def page_url(info: dict, project: str, name: str = "") -> str:
    """Where the page is for this run: the control server's /board with the project and the token."""
    q = {"project": project, "token": str(info.get("board_token") or "")}
    if name:
        q["name"] = name
    return f"http://127.0.0.1:{int(info['control_port'])}/board/?{urlencode(q)}"


def command(project: str, name: str = "") -> list[str]:
    argv = [standby._pythonw(), "-X", "utf8", "-m", "voiceclaude.board_window", "--project", project]
    if name:
        argv += ["--name", name]
    return argv


def title(name: str = "") -> str:
    return f"{name} 白板 — voice-claude" if name else "白板 — voice-claude"


def bring_up(window_title: str) -> bool:
    """Bring an open board window with this exact title to the front; False when there is none."""
    if testing.under_test_runner() or sys.platform != "win32":
        return False
    import ctypes
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, window_title)
    if not hwnd:
        return False
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows lets only the process that owns the foreground window hand the foreground over; from here (another
    # process, asked by voice) SetForegroundWindow alone is often refused and the board stays behind. Attaching to
    # the foreground window's input thread for the call is the documented way around it; a topmost flip is the belt.
    k = ctypes.windll.kernel32
    fg = u.GetForegroundWindow()
    fg_thread = u.GetWindowThreadProcessId(fg, None) if fg else 0
    me = k.GetCurrentThreadId()
    attached = bool(fg_thread) and fg_thread != me and bool(u.AttachThreadInput(fg_thread, me, True))
    try:
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
    finally:
        if attached:
            u.AttachThreadInput(fg_thread, me, False)
    if u.GetForegroundWindow() != hwnd:
        SWP = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW
        u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, SWP)  # HWND_TOPMOST: above everything for a moment ...
        u.SetWindowPos(hwnd, -2, 0, 0, 0, 0, SWP)  # HWND_NOTOPMOST: ... then an ordinary window again, now in front
    return True


def is_board_title(window_title: str) -> bool:
    return window_title == title() or window_title.endswith(" " + title())


def close_all() -> int:
    """Close every open board window (the window quitting takes its boards with it); how many were told to close."""
    if testing.under_test_runner() or sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = u.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            if is_board_title(buf.value):
                found.append(hwnd)
        return True

    u.EnumWindows(each, 0)
    for hwnd in found:
        u.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
    return len(found)


def _watch_service(info: dict, window, every: float = 2.0, misses: int = 3) -> None:
    """In the board's own process: when the background service is gone (quit, crashed, restarted on another port)
    for a few checks in a row, close the window instead of sitting there saying 连不上后台服务."""
    import threading
    import time

    def run():
        gone = 0
        while True:
            time.sleep(every)
            now = daemon.read_info()
            gone = gone + 1 if not now or now.get("control_port") != info.get("control_port") else 0
            if gone >= misses:
                log.info("the service is gone; closing the board window")
                try:
                    window.destroy()
                except Exception:
                    log.warning("board window not closed", exc_info=True)
                return

    threading.Thread(target=run, daemon=True, name="board-watch").start()


SPAWN_GRACE = 10.0  # seconds a just-started board process gets to show its window before another may be started
_spawned: dict[str, float] = {}  # project -> when its board process was last started


OPENED, FRONT, COMING = "opened", "front", "coming"  # what open_board did


def open_board(project: str, name: str = "") -> str:
    """From the window (打开白板, the settings row, a line's open_board tool): a separate process, so the Tk window
    stays as it is. One board per project: an open one comes to the front (FRONT); one started a moment ago and not
    yet on screen is left to appear (COMING); only otherwise is a process started (OPENED)."""
    import time
    if bring_up(title(name)):
        return FRONT
    now = time.monotonic()
    if now - _spawned.get(project, -1e9) < SPAWN_GRACE:
        log.info("board for %s is still coming up; not starting another", project)
        return COMING
    why = webwindow.missing()
    if why:
        raise RuntimeError(why)
    _spawned[project] = now
    standby._spawn(command(project, name))
    return OPENED


def main() -> None:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    ap = argparse.ArgumentParser(prog="voiceclaude.board_window")
    ap.add_argument("--project", required=True)
    ap.add_argument("--name", default="")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    info = daemon.read_info()
    if not info or not info.get("control_port"):
        log.error("the background service is not running: no board")
        sys.exit(1)
    import webview  # pywebview: a window over Edge's WebView2

    window = webview.create_window(title(args.name), page_url(info, args.project, args.name), width=1100, height=760,
                                   min_size=(600, 400))
    _watch_service(info, window)
    webwindow.start(webview, window)


if __name__ == "__main__":
    main()
