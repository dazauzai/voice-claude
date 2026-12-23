"""How both web windows (the workbench, the whiteboard) start Edge's WebView2 through pywebview."""
from __future__ import annotations

import logging
import os

log = logging.getLogger("voiceclaude.webwindow")

ARGS_VAR = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
LIGHT, DARK = "#faf9f6", "#191918"  # --bg in workbench_ui/app.css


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
