"""How both web windows (the workbench, the whiteboard) start Edge's WebView2 through pywebview."""
from __future__ import annotations

import importlib.util
import logging
import os

from . import paths

log = logging.getLogger("voiceclaude.webwindow")

ARGS_VAR = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
LIGHT, DARK = "#faf9f6", "#191918"  # --bg in workbench_ui/app.css


WEBVIEW2 = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"  # the runtime's own entry
WEBVIEW2_SETUP = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"  # Microsoft's installer (2 MB)


def _webview2_there() -> bool:
    import winreg
    for hive, base in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node"), (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE"),
                       (winreg.HKEY_CURRENT_USER, "Software")):
        try:
            with winreg.OpenKey(hive, rf"{base}\{WEBVIEW2}") as k:
                if str(winreg.QueryValueEx(k, "pv")[0] or "0.0.0.0") != "0.0.0.0":
                    return True
        except OSError:
            continue
    return False


def missing() -> str:
    """What this computer lacks for a web window and how to get it, for the user; "" when it has all."""
    if not _webview2_there():
        return f"电脑上没有 Edge WebView2。先安装它（{WEBVIEW2_SETUP}），再打开 voice-claude"
    if importlib.util.find_spec("webview") is None:
        return f"缺组件 pywebview。退出 voice-claude，{paths.repair_hint()}"
    return ""


def windows_dark() -> bool:
    """Whether Windows shows apps in dark colours."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        return False


def background(theme: str) -> str:
    """The window's own colour until the page is drawn: the page's, so a dark theme does not start with a white flash."""
    return DARK if theme == "dark" or (theme != "light" and windows_dark()) else LIGHT


def start(webview, window, **kw) -> None:
    """webview.start(), without the search for a network proxy: the page comes from this computer, and where Windows
    looks for a proxy by itself (自动检测设置, on by default) the window stayed white for 20 seconds. The variable is
    taken away again once the page is there: a program opened from the window must not inherit it."""
    before = os.environ.get(ARGS_VAR)

    def put_back() -> None:
        if before is None:
            os.environ.pop(ARGS_VAR, None)
        else:
            os.environ[ARGS_VAR] = before
    os.environ[ARGS_VAR] = " ".join(filter(None, (before, "--no-proxy-server")))
    window.events.loaded += put_back
    try:
        webview.start(**kw)
    finally:
        put_back()
