"""The status overlay: while a line works on the desktop the window shrinks to a bar in the corner and, if it says
nothing, you cannot tell what it is doing. This is a small see-through window above that bar (bottom right)
with the current state and the last few lines of the conversation. It never takes focus (WS_EX_NOACTIVATE)
and clicks go through it (WS_EX_TRANSPARENT): nothing you do on the desktop lands on it. It shows only while the
window is aside; the window coming back hides it."""
from __future__ import annotations

import logging
import sys
import tkinter as tk

log = logging.getLogger(__name__)

WIDTH = 360  # logical px
ALPHA = 0.85
BG = "#1f2430"
FG = "#f2f4f8"
DIM = "#aab2c0"
MAX_LINES = 3
LINE_CHARS = 36  # one line each, cut with …


def one_line(text: str, limit: int = LINE_CHARS) -> str:
    t = " ".join(str(text).split())
    return t if len(t) <= limit else t[: limit - 1] + "…"


def last(text: str, limit: int = LINE_CHARS) -> str:
    return text if len(text) <= limit else "…" + text[1 - limit:]


class Overlay:
    def __init__(self, root: tk.Tk, theme):
        self.root, self.theme = root, theme
        px = theme.px
        w = self.win = tk.Toplevel(root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.attributes("-alpha", ALPHA)
        w.configure(bg=BG)
        w.withdraw()
        self.shown = False
        self._styled = False
        pad = px(10)
        self.status = tk.Label(w, text="", font=theme.font("sub"), fg=FG, bg=BG, anchor="w", justify="left",
                               wraplength=px(WIDTH) - 2 * pad)
        self.status.pack(fill="x", padx=pad, pady=(pad, px(4)))
        self.lines = [tk.Label(w, text="", font=theme.font("cap"), fg=DIM, bg=BG, anchor="w", justify="left")
                      for _ in range(MAX_LINES)]
        for lab in self.lines:
            lab.pack(fill="x", padx=pad, pady=(0, px(2)))
        tk.Frame(w, bg=BG, height=px(6)).pack()

    def _style(self) -> None:
        """Once mapped: no focus, clicks through."""
        if self._styled or sys.platform != "win32":
            return
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_TOOLWINDOW = -20, 0x08000000, 0x20, 0x80000, 0x80
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_TOOLWINDOW)
            self._styled = True
        except Exception:
            log.warning("overlay style not set", exc_info=True)

    def show(self, above_y: int | None = None) -> None:
        """Bottom right, just above `above_y` (the aside bar's top) or above the taskbar."""
        px = self.theme.px
        self.win.update_idletasks()
        w = px(WIDTH)
        h = self.win.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        y = (above_y - h - px(8)) if above_y else (sh - h - px(64))
        self.win.geometry(f"{w}x{h}+{max(0, sw - w - px(16))}+{max(0, y)}")
        if not self.shown:
            self.shown = True
            self.win.deiconify()
            self.win.after(50, self._style)

    def hide(self) -> None:
        if self.shown:
            self.shown = False
            self.win.withdraw()

    def set_status(self, text: str) -> None:
        self.status.config(text=one_line(text, 60))

    def set_lines(self, entries: list[tuple[str, str]]) -> None:
        """The last few (who, text), oldest first."""
        entries = entries[-MAX_LINES:]
        for lab, (who, text) in zip(self.lines, [("", "")] * (MAX_LINES - len(entries)) + entries):
            lab.config(text=(f"{who}：{one_line(text)}" if who else one_line(text)) if (who or text) else "")
