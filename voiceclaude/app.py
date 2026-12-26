"""The classic window: the small Tk one (`--classic`, the wake word, or no WebView2 on this PC). The voice side is
voice_loop.py, shared with the workbench; lines, Claude processes and tools live in the background service."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
import ctypes
import tkinter as tk
from tkinter import ttk

import numpy as np

from . import audio, board_window, config, notify, overlay as overlaymod, testing, tts, text as textmod  # noqa: F401
from .app_attachments import AttachmentsMixin
from .app_quit import (APPROVING, BUSY, IDLE, LISTENING, RECORDING, QuitMixin, ask_closed, ask_ok, ask_standby,  # noqa: F401
                       standby_choice)
from .app_requests import RequestsMixin
from .config import Config
from .line import for_how_long
from .ui_settings_page import CONFIG_CAPTION, SettingsPageMixin  # noqa: F401
from .ui_theme import (BAND_COLORS, COLORS, STATES, Theme, band_for, classify_status, fit_hint, hint_for,
                       key_name, last_part, status_display)
from .ui_transcript import TranscriptMixin
from .ui_widgets import BackToLatest, DockedCard, LineChip, LinePanel, StateOrb, TypeBox, flat_button, place_button, style_button
from .voice_loop import LOADING, VoiceLoop, missing_note  # noqa: F401

log = logging.getLogger(__name__)


def foreground_outside(root) -> int:
    """The window in front, unless it is this one (then 0). Windows only; never under the test runner."""
    if os.name != "nt" or testing.under_test_runner():
        return 0
    try:
        u = ctypes.windll.user32
        fg = u.GetForegroundWindow()
        own = int(root.wm_frame(), 16)
        return 0 if not fg or fg == own or u.GetAncestor(fg, 2) == own else int(fg)  # 2 = GA_ROOT
    except Exception:
        return 0


def bring_back(hwnd: int) -> None:
    """Give the focus back to a window this one took it from (allowed: this window is in front right now)."""
    if hwnd and os.name == "nt" and not testing.under_test_runner():
        try:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            log.debug("could not bring the window back", exc_info=True)

FONT = "Microsoft YaHei UI"


class App(SettingsPageMixin, VoiceLoop, RequestsMixin, QuitMixin, TranscriptMixin, AttachmentsMixin):
    def __init__(self, cfg: Config, woken: bool = False, from_standby: bool = False, by_alarm: bool = False):
        super().__init__(cfg, woken=woken, from_standby=from_standby, by_alarm=by_alarm)
        self._fg_before_card = 0  # the window in front when a request card opened (a click on 可以 gives it back)
        self._turns: dict[str, tuple[str, str, str]] = {}  # transcript tag -> (line, turn id, text) of a sent message
        self.usage_snapshot: dict | None = None  # the service's "usage" reply, shown on the settings page

    # ---------- startup / shutdown ----------

    def run(self):
        there = notify.hands_off() if self.by_alarm else None
        self._build_window()
        self._set_icon()
        if there:
            self.root.after(500, there)
        threading.Thread(target=self._load, daemon=True, name="load").start()
        self.root.after(50, self._drain_ui)
        self.root.mainloop()

    def _set_icon(self):
        """The taskbar and title bar show the mascot. After the window is built: setting the icon realises the window,
        and a bar measured before its size was set would shrink its buttons."""
        try:
            self.root.iconbitmap(str(config.ICON))
        except tk.TclError:
            log.warning("window icon not set: %s", config.ICON)

    def _close_window(self):
        """The window's × quits like 退出 voice-claude: the service and its lines stop too (asking first when a line
        is answering or a background job runs)."""
        log.info("window closed with ×")
        self._request_quit()

    def quit(self):
        self._closing = True
        try:
            self._close_drop_target()
            self.notifier.close()
            self._close_sound()
            self.client.close()  # the daemon and its lines keep running
            try:
                board_window.close_all()  # the boards are the window's: they go with it
            except Exception:
                log.warning("board windows not closed", exc_info=True)
        finally:
            self.root.destroy()

    # ---------- the text box ----------

    def _submit_typed(self, text: str) -> bool:
        """The text box: typed text goes where spoken text goes, and answers a request card the same way. False
        when it was not taken (not connected yet, or a recording is running); the box then keeps it."""
        text = text.strip()
        if not text:
            return False
        with self.lock:
            if not self.ready or self._gone() or self.state == RECORDING:
                return False
            log.info("you (typed): %s", text)
            info, box = self.card_info, self.typebox
            asked = info.get("ask")
            if asked is not None and asked.id in self.asks and not self._for_reminder(text, typed=True):
                started, before = info["started"], info["box_text"]
                if before or info["composing"]:  # something was on its way into the box: clear or write over it
                    fresh = box.emptied_at > started or bool(before and before not in text)
                else:
                    fresh = box.began_at >= started + self.ANSWER_GRACE
                if fresh and box.typed_at > started and self._type_answer(asked, text):
                    return True
                # A message, or one begun before the card came up (or put there by the window). The conversation in
                # front takes it once its question is answered: until then it stays in the box.
                if asked.front:
                    self._card_says(asked, "先回答上面的问题" if asked.kind != "approve" else "输入「可以」或「不行」回答申请" if fresh
                                    else "先回答申请：可以，还是不行？")
                    return False
            out = self._route(text, typed=True)
            if out and self.endpointer is not None:
                self.endpointer.reset()  # a sound picked up while you typed must not hold back the turn's requests
        if out:
            threading.Thread(target=self._say, args=(out,), daemon=True).start()
        return True

    # ---------- window ----------
    # Everything below is the window side (docs/architecture.md, "The window"). It only reads the voice state machine's
    # attributes (state, conversation, queued, muted, player.ducked, cut, asks, approval) and parses the text of
    # _status / _line / _note items: queued re-tagging and the job list are derived from those prefixes, so the voice
    # flow above does not depend on how the window looks.

    ANSWER_GRACE = 1.0  # a typed answer begun sooner than this after the card came up was begun for something else

    @staticmethod
    def _callback_failed(exc, val, tb):
        """Tk prints errors in window callbacks to stderr, which pythonw (run.bat, standby) does not have."""
        log.error("window callback failed", exc_info=(exc, val, tb))

    def _build_window(self):
        try:  # crisp text on high-DPI screens (150 % scaling is common)
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.root = tk.Tk()
        if self.by_alarm:
            self.root.iconify()
        self.root.report_callback_exception = self._callback_failed
        self.root.title("voice-claude")
        self.theme = Theme(self.root, self.font_size)
        self.theme.apply_ttk_style()
        px = self.theme.px
        self.root.geometry(f"{px(420)}x{px(560)}")
        self.root.minsize(self.theme.min_w, self.theme.min_h)
        self.root.configure(bg=COLORS["bg_base"])
        # window-side state
        self._status_raw, self._status_at = "启动中…", time.monotonic()
        self._estop_until = 0.0
        self._level = 0.0
        self._band_shown: tuple = ()
        self._hint_shown: tuple = ()
        self.show_hints = bool(getattr(self.cfg, "show_hints", True))
        self.card: DockedCard | None = None
        self.card_info: dict = {}
        self.answered: list[AnsweredCard] = []
        self.page = "transcript"
        self.panel: LinePanel | None = None
        self.large = False
        self._lines_snapshot: tuple = ({}, "", "")
        self._access_checked = False
        self._access_info: dict | None = None
        self.access_return = "transcript"  # where the AI 服务商 page's back arrow goes: "settings" or "transcript"
        self._provider_sig: tuple = ()  # (line, provider) pairs: a change refreshes the AI 服务商 state
        self._devices = ("", "")  # the microphone and speaker names the window shows
        self._area_ready = False  # the settings area is rebuilt on font changes after the first layout
        self._last_note = ("", 0.0)
        self._last_entry = "other"  # what the transcript ends with: "claude" or "other"
        self._cont = False  # the current Claude reply continues on an indented line after a tool row
        self._bar_mode = 0  # 0 = all buttons, 1 = settings in the chip menu, 2 = mute as an icon
        self._col_extra = 0  # padding either side of the capped text column (large window)
        self._drain_after = None  # the pending _drain_ui tick; cancelled when the window goes away
        self._aside = False  # shrunk to a corner while a line works on the desktop
        self._aside_geometry = ""  # where it was before
        self._hands_off_until = 0.0  # you took the window back: not shrunk again before this
        self.status_var = tk.StringVar(value="启动中…")
        self.hint_var = tk.StringVar(value="")  # shared by the hint row and the docked card's footnote
        self.topmost_var = tk.BooleanVar(value=True)
        self.aside_var = tk.BooleanVar(value=bool(getattr(self.cfg, "aside_for_desktop", True)))
        self.hints_var = tk.BooleanVar(value=self.show_hints)
        self.root.attributes("-topmost", True)
        self._build_band()
        self._build_footer()
        self._build_main()
        self.overlay: overlaymod.Overlay | None = None  # status + last lines, shown while the window is aside
        self._recent: list[list[str]] = []  # [who, text] of the last lines, for the overlay
        self._hearing = ""  # what you are saying, as far as it is known
        if not testing.under_test_runner():
            try:
                self.overlay = overlaymod.Overlay(self.root, self.theme)
            except Exception:
                log.exception("overlay not built")
        self._build_settings()
        self._build_permissions()
        self._build_access()
        self._bind_keys()
        self._install_drop_target()
        self._apply_font()
        self._area_ready = True
        self.root.bind("<Configure>", self._on_configure)
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind("<Button-1>", self._on_root_click, add="+")
        self.root.bind("<Destroy>", self._on_destroy, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)

    def _on_destroy(self, event):
        """root.destroy() (quit, or the preview script) must not leave the 50 ms tick pending: Tcl would report
        'invalid command name ..._drain_ui' the next time any event loop runs in this process."""
        if event.widget is self.root and self._drain_after is not None:
            try:
                self.root.after_cancel(self._drain_after)
            except tk.TclError:
                pass
            self._drain_after = None

    # ----- the status bar -----
    def _build_band(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_base"]
        self.band = tk.Frame(self.root, bg=bg, height=t.bar_h)
        self.band.pack(fill="x", side="top")
        self.band.pack_propagate(False)
        # The chip is measured against the band's width. The root's <Configure> (and an after_idle from it) still
        # see the old band width after a font change or a resize, so the chip must be refitted when the band itself
        # has been re-laid out.
        self.band.bind("<Configure>", lambda e: self._fit_chip(), add="+")
        self.edge = tk.Frame(self.band, bg=bg, width=px(6))
        self.edge.pack(side="left", fill="y")
        self.orb = StateOrb(self.band, t, bg)
        self.orb.pack(side="left", padx=(px(6), px(12)))
        self.chip = LineChip(self.band, t, bg, self._toggle_panel)
        self.chip.pack(side="right", padx=(px(8), px(12)))
        self.transparent_label = tk.Label(self.band, text="通透", font=t.font("cap_bold"), bg=bg, fg=COLORS["text_secondary"])
        self.status_label = tk.Label(self.band, textvariable=self.status_var, font=t.font("status"), bg=bg,
                                     fg=COLORS["text_secondary"], anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

    # ----- action bar + hint row (packed at the bottom first: a small window squeezes the transcript) -----
    def _build_footer(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_base"]
        self.hint_row = tk.Frame(self.root, bg=bg, height=t.hint_h)
        self.hint_hide = tk.Label(self.hint_row, text="隐藏", font=t.font("cap"), fg=COLORS["text_secondary"], bg=bg, cursor="hand2")
        self.hint_hide.pack(side="right")
        self.hint_hide.bind("<Button-1>", lambda e: self._set_hints(False))
        self.hint_label = tk.Label(self.hint_row, textvariable=self.hint_var, font=t.font("cap"), fg=COLORS["text_secondary"],
                                   bg=bg, anchor="w")
        self.hint_label.pack(side="left", fill="x", expand=True)
        if self.show_hints:
            self.hint_row.pack(side="bottom", fill="x", padx=px(12), pady=(0, px(8)))
        self.bar = tk.Frame(self.root, bg=bg)
        self.bar.pack(side="bottom", fill="x", padx=px(12), pady=(px(8), px(8) if self.show_hints else px(12)))
        self.btn_tap = flat_button(self.bar, t, "说一段", lambda: self._on_tap("button"), kind="disabled")
        place_button(self.btn_tap, t, side="left")
        self.btn_conv = flat_button(self.bar, t, "● 开始对话", self._on_double, kind="disabled")
        place_button(self.btn_conv, t, side="left", padx=(px(8), 0))
        self.btn_mute = flat_button(self.bar, t, "静音", lambda: self._toggle_mute("button"), kind="disabled")
        place_button(self.btn_mute, t, side="left", padx=(px(8), 0))
        self.btn_settings = flat_button(self.bar, t, "设置", self._toggle_settings)
        place_button(self.btn_settings, t, side="right")

    # ----- the middle: optional left column, the white card (transcript / settings / access), the docked card -----
    def _build_main(self):
        t, px = self.theme, self.theme.px
        self.main = tk.Frame(self.root, bg=COLORS["bg_base"])
        self.main.pack(fill="both", expand=True, padx=px(12), pady=(px(8), 0))
        self.left = LinePanel(self.main, t, self._pick_line, self._to_manager, embedded=True)
        self.left.pack_propagate(False)
        self.left.configure(width=self.theme.px(max(200, 12 * self.font_size)))
        self.center = tk.Frame(self.main, bg=COLORS["bg_base"])
        self.center.pack(side="left", fill="both", expand=True)
        self.dock = tk.Frame(self.center, bg=COLORS["bg_base"])
        self.card_frame = tk.Frame(self.center, bg=COLORS["bg_card"], highlightthickness=1,
                                   highlightbackground=COLORS["stroke_card"], highlightcolor=COLORS["stroke_card"])
        self.card_frame.pack(fill="both", expand=True)
        self.pages: dict[str, tk.Frame] = {}
        page = tk.Frame(self.card_frame, bg=COLORS["bg_card"])
        self.pages["transcript"] = page
        page.pack(fill="both", expand=True)
        self.typebox = TypeBox(page, t, self._submit_typed, COLORS["bg_card"])
        self.typebox.pack(side="bottom", fill="x")
        self._build_attach_row(page)
        self.textbox = tk.Text(page, wrap="char", state="disabled", bd=0, highlightthickness=0, padx=px(12), pady=px(12),
                               bg=COLORS["bg_card"], fg=COLORS["text_primary"], cursor="arrow", font=t.font("body"))
        self.scrollbar = ttk.Scrollbar(page, orient="vertical", command=self._user_yview, style="Flat.Vertical.TScrollbar")
        self.textbox.configure(yscrollcommand=self._on_scroll)
        self.scrollbar.pack(side="right", fill="y", pady=px(4))
        self.textbox.pack(side="left", fill="both", expand=True)
        self.hearing_label = tk.Label(page, font=t.font("body"), fg=COLORS["text_secondary"], bg=COLORS["bg_card"], anchor="w", justify="left")
        self.textbox.bind("<Configure>", self._on_text_configure)
        self.textbox.bind("<Button-3>", self._on_transcript_menu)
        self.back_btn = BackToLatest(page, t, self._to_latest)
        self.back_shown = False
        self.follow = True  # auto-scroll to the newest entry until you scroll up

    def _configure_tags(self):
        t, px = self.theme, self.theme.px
        S = self.font_size
        tb = self.textbox
        body, bold, cap, capb, code = (t.font(n) for n in ("body", "body_bold", "cap", "cap_bold", "code"))
        tb.configure(font=body, spacing2=px(0.25 * S), spacing3=px(0.2 * S))
        gap = px(0.6 * S)
        plain = px(2.2 * S)
        for label, tag in (("你", "you"), (max(SPEAKERS.values(), key=bold.measure), "claude"), ("你 · 排队", "queued"), ("通知", "notice")):
            indent = bold.measure(label + " ") + gap
            tb.tag_config(tag + "_label", font=bold, lmargin1=0, lmargin2=indent, spacing1=px(8))
            tb.tag_config(tag, font=body, lmargin1=0, lmargin2=indent, spacing1=px(8))
        tb.tag_config("you_label", foreground=COLORS["accent"])
        tb.tag_config("you", foreground=COLORS["text_primary"])
        tb.tag_config("claude_label", foreground=COLORS["text_primary"])
        tb.tag_config("claude", foreground=COLORS["text_primary"])
        tb.tag_config("queued_label", foreground=COLORS["text_secondary"])
        tb.tag_config("queued", foreground=COLORS["text_secondary"])
        tb.tag_config("queued_dropped", foreground=COLORS["text_tertiary"], font=body, lmargin1=0,
                      lmargin2=bold.measure("你 · 排队 ") + gap, spacing1=px(8))
        tb.tag_config("notice_label", foreground=COLORS["text_secondary"])
        tb.tag_config("notice", foreground=COLORS["text_secondary"])
        tb.tag_config("pending", foreground=COLORS["text_tertiary"], font=body)
        cont = bold.measure("Claude ") + gap
        tb.tag_config("claude_cont", font=body, foreground=COLORS["text_primary"], lmargin1=cont, lmargin2=cont, spacing1=px(4))
        tb.tag_config("tool", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(4))
        tb.tag_config("slip", lmargin1=plain + px(14), lmargin2=plain + px(14))  # a line of 交付单
        tb.tag_config("tool_arg", foreground=COLORS["text_secondary"], font=code)
        tb.tag_config("note", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(4))
        tb.tag_config("section", foreground=COLORS["text_secondary"], font=cap, justify="center", spacing1=px(16))
        tb.tag_config("card_line", spacing1=px(12))
        tb.tag_config("latin", wrap="word")  # paragraphs with short tokens wrap at words (see ui_theme.wrap_mode)
        tb.tag_config("frozen", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(8))

    # ----- keys inside the window (the global hotkey is untouched) -----
    def _bind_keys(self):
        r = self.root
        for seq in ("<KeyPress>", "<ButtonPress>", "<MouseWheel>"):
            r.bind_all(seq, self._touched, add="+")
        r.bind("<Escape>", lambda e: self._escape())
        box = self.typebox.text
        r.bind("<End>", lambda e: None if e.widget is box else self._to_latest())
        r.bind("<Prior>", lambda e: None if e.widget is box else self._user_yview("scroll", -1, "pages"))  # stops following
        r.bind("<Next>", lambda e: None if e.widget is box else self._user_yview("scroll", 1, "pages"))
        for k in ("<Control-equal>", "<Control-plus>"):
            r.bind(k, lambda e: self._set_font(self.font_size + 1))
        r.bind("<Control-minus>", lambda e: self._set_font(self.font_size - 1))
        r.bind("<Control-comma>", lambda e: self._toggle_settings())
        r.bind("<Control-l>", lambda e: self._toggle_panel())
        r.bind("<Control-t>", lambda e: self._set_topmost(not self.topmost_var.get()))
        r.bind("<FocusIn>", lambda e: self._unyield(), add="+")  # back from the board: topmost again
        box.bind("<Control-t>", lambda e: (self._set_topmost(not self.topmost_var.get()), "break")[1])  # not Text's transpose

    def _escape(self):
        """One level back: the panel, then 权限 -> 设置, AI 服务商 -> where it was opened from, 设置 -> 对话."""
        if self.panel is not None:
            self._close_panel()
        elif self.page == "permissions":
            self._show_page("settings")
        elif self.page == "access":
            self._access_back()
        elif self.page != "transcript":
            self._close_page()

    def _set_topmost(self, on: bool):
        self.topmost_var.set(on)
        self.root.attributes("-topmost", on)

    def _set_aside(self, on: bool):
        self.aside_var.set(bool(on))
        self.cfg.aside_for_desktop = bool(on)
        self._persist("ui", "aside_for_desktop", bool(on))
        if not on:
            self._come_back()

    # ---------- out of the way while a line works on the desktop ----------

    ASIDE_HOLD_SECONDS = 30.0  # after you took the window back, it is not shrunk again this long

    def _step_aside(self):
        """Tk thread: shrink to a small bar in the bottom-right corner, so the window does not cover what the line
        is about to click and is not mistaken for the target in its screenshots."""
        if self._aside or not self.aside_var.get() or time.monotonic() < self._hands_off_until:
            return
        px = self.theme.px
        self._aside_geometry = self.root.geometry()
        w, h = px(300), self.theme.bar_h + px(8)
        x = max(0, self.root.winfo_screenwidth() - w - px(16))
        y = max(0, self.root.winfo_screenheight() - h - px(64))  # above the taskbar
        self.root.minsize(1, 1)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self._aside = True
        if self.overlay is not None:
            self.overlay.set_status(self._aside_line())
            self.overlay.set_lines([tuple(e) for e in self._recent])
            self.overlay.show(above_y=y)

    def _come_back(self):
        if not self._aside:
            return
        self._aside = False
        if self.overlay is not None:
            self.overlay.hide()
        self.root.minsize(self.theme.min_w, self.theme.min_h)
        if self._aside_geometry:
            self.root.geometry(self._aside_geometry)

    def _set_hints(self, on: bool):
        self.show_hints = bool(on)
        self.hints_var.set(self.show_hints)
        px = self.theme.px
        if self.show_hints:
            self.hint_row.pack(side="bottom", fill="x", padx=px(12), pady=(0, px(8)), before=self.bar)
            self.bar.pack_configure(pady=(px(8), px(8)))
        else:
            self.hint_row.pack_forget()
            self.bar.pack_configure(pady=(px(8), px(12)))
        try:
            self._persist("ui", "show_hints", self.show_hints)
        except OSError:
            log.warning("could not save show_hints", exc_info=True)

    # ----- how this window asks and quits (tests replace ask_ok / ask_standby / bring_back on this module) -----
    def _ask_ok(self, title: str, text: str) -> bool:
        self._unfold()
        return ask_ok(self.root, title, text)

    def _ask_standby(self):
        self._unfold()
        return ask_standby(self.root, self.theme)

    def _ask_closed(self, n: int):
        self._unfold()
        return ask_closed(self.root, self.theme, n)

    def _unfold(self) -> None:
        """You are asked something, or have called: not from a minimised window."""
        if self.root.state() == "iconic":
            self.root.deiconify()

    def _request_quit(self, then=None):
        self._close_panel()
        super()._request_quit(then)

    def _focus_back(self) -> None:
        bring_back(self._fg_before_card)

    # ----- the line panel (overlay) and the chip -----
    def _toggle_panel(self):
        if self.panel is not None:
            self._close_panel()
            return
        if self.large:
            self.left.focus_set()
            return
        lines, active, _ = self._lines_snapshot
        self.panel = LinePanel(self.card_frame, self.theme, self._pick_line, self._to_manager, self._open_settings,
                               on_quit=self._request_quit)
        self.panel.update_rows(lines, active, self.jobs, show_settings=self._bar_mode >= 1)
        self.panel.place(in_=self.card_frame, relx=1.0, x=-self.theme.px(8), y=self.theme.px(8), anchor="ne")
        self.panel.lift()
        self.panel.focus_set()

    def _close_panel(self):
        if self.panel is not None:
            self.panel.destroy()
            self.panel = None

    def _on_root_click(self, event):
        if self.panel is None:
            return
        w = event.widget
        while w is not None:
            if w is self.panel or w is self.chip:
                return
            w = getattr(w, "master", None)
        self._close_panel()

    def _pick_line(self, lid: str):
        self._close_panel()
        if lid and lid != self.client.active:
            threading.Thread(target=self._safe, args=(self.client.switch, lid), daemon=True).start()

    def _show_line(self, line: str) -> None:
        self.ui_q.put(("call", lambda: self._pick_line(line)))

    def _to_manager(self):
        self._close_panel()
        threading.Thread(target=self._phrase, args=("back_to_manager",), daemon=True).start()

    def _speaker(self) -> str:
        """The name over the model's words: the vendor of the active line (Claude / DeepSeek / GPT)."""
        lines, active, _ = self._lines_snapshot
        provider = str((lines.get(active) or {}).get("provider") or "claude")
        return SPEAKERS.get(provider, provider)

    def _update_lines(self, lines: dict, active: str, name: str):
        self._lines_snapshot = (lines, active, name)
        sig = tuple(sorted((str(k), str(l.get("provider") or "")) for k, l in lines.items()))
        if sig != self._provider_sig:
            changed = bool(self._provider_sig)
            self._provider_sig = sig
            if changed:  # a line moved to another service (a spoken switch): show the new state
                self._recheck_access()
                if self.page == "access":
                    self.access_page.refresh()
        current = lines.get(active, {})
        manager = current.get("kind") == "manager" or active == "manager" or current.get("name") == "总机"
        shown = "总机" if manager else (name or active or "")
        unread = sum(int(l.get("unread") or 0) for l in lines.values())
        waiting = sum(1 for lid, l in lines.items() if lid != active and l.get("state") == "waiting")
        badge, kind = (waiting, "alert") if waiting else (unread, "neutral")
        self.chip.set(shown, badge, kind)
        self.root.title(f"{shown} — voice-claude" if shown else "voice-claude")
        self.left.update_rows(lines, active, self.jobs)
        if self.panel is not None:
            self.panel.update_rows(lines, active, self.jobs, show_settings=self._bar_mode >= 1)

    # ----- layout: large / small, column width, action-bar fallbacks -----
    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        large = self.root.winfo_width() >= self.theme.px(640)
        if large != self.large:
            self.large = large
            if large:
                self._close_panel()
                self.left.configure(width=self.theme.px(max(200, 12 * self.font_size)))
                self.left.pack(side="left", fill="y", padx=(0, self.theme.px(8)), before=self.center)
            else:
                self.left.pack_forget()
        self._fit_bar()
        self._fit_hint()
        self._fit_chip()
        if self.card is not None:
            self.card.fit_height(int(self.root.winfo_height() * 0.45))

    def _on_text_configure(self, event):
        if event.widget is not self.textbox:
            return
        self._fit_columns(event.width)
        wrap = event.width - 2 * int(self.textbox.cget("padx")) - self.theme.px(4)
        for card in self.answered:
            card.set_width(wrap)

    def _fit_columns(self, width: int):
        base = self.theme.px(16 if self.large else 12)
        extra = max(0, (width - 2 * base - self.theme.col_max) // 2)
        padx = base + extra
        if int(self.textbox.cget("padx")) != padx:
            self.textbox.configure(padx=padx)
        if extra != self._col_extra:  # the docked card follows the capped text column
            self._col_extra = extra
            if self.card is not None:
                self.dock.pack_configure(padx=extra)

    def _fit_bar(self):
        """When the four buttons do not fit: settings moves into the chip menu, then mute shrinks to an icon."""
        px = self.theme.px
        width = self.bar.winfo_width()
        if width <= 1:
            return
        need = sum(b._frame.winfo_reqwidth() for b in (self.btn_tap, self.btn_conv, self.btn_mute)) + 2 * px(8)
        settings_w = self.btn_settings._frame.winfo_reqwidth() + px(8)
        mode = 0 if need + settings_w <= width else 1 if need <= width else 2
        if mode == self._bar_mode:
            return
        self._bar_mode = mode
        if mode == 0:
            self.btn_settings._frame.pack(side="right")
        else:
            self.btn_settings._frame.pack_forget()
        self.btn_mute.configure(text=("静" if mode == 2 else ("取消静音" if self.muted else "静音")))
        if self.panel is not None:
            lines, active, _ = self._lines_snapshot
            self.panel.update_rows(lines, active, self.jobs, show_settings=mode >= 1)

    def _fit_chip(self):
        px = self.theme.px
        room = self.band.winfo_width() - (px(6) + px(6) + self.orb.winfo_reqwidth() + px(12) + self.status_label.winfo_reqwidth()
                                          + px(8) + px(12) + px(8))
        if room > 0:
            self.chip.set(self.chip.name, self.chip.badge, self.chip.badge_kind, dark=self.chip.dark, max_width=max(px(40), room))

    def _fit_hint(self):
        text, strong = self._hint_shown[:2] if self._hint_shown else ("", "")
        avail = self.hint_row.winfo_width() - self.hint_hide.winfo_reqwidth() - self.theme.px(12)
        if avail > 40 and text:
            font = self.theme.font("ctrl_bold" if strong else "cap")
            self.hint_var.set(fit_hint(text, font.measure, avail))

    def _remember_front(self) -> None:
        """A question's card is about to open: which window you are in now (foreground_outside is replaced here by tests)."""
        self._fg_before_card = foreground_outside(self.root)

    # ----- what you are saying, while you say it -----
    def _show_hearing(self, text: str) -> None:
        """Its last lines, above the text box; while the window is aside, where the status stands."""
        px, label = self.theme.px, self.hearing_label
        self._hearing = text
        if self.overlay is not None and self.overlay.shown:
            self.overlay.set_status(self._aside_line())
        if not text:
            label.pack_forget()
            return
        wide = max(px(120), self.textbox.winfo_width() - 2 * px(12))
        label.configure(text=last_part(text, self.theme.font("body").measure, int(2.7 * wide)), wraplength=wide)  # three lines, broken before they are full
        if not label.winfo_manager():
            label.pack(side="bottom", fill="x", padx=px(12), pady=(px(4), 0), before=self.scrollbar)

    def _aside_line(self) -> str:
        return f"你在说：{overlaymod.last(self._hearing)}" if self._hearing else self.status_var.get()

    # ----- the queue the voice side fills -----
    def _drain_ui(self):
        try:
            while True:
                item = self.ui_q.get_nowait()
                kind = item[0]
                if kind == "status":
                    self._status_raw, self._status_at = item[1], time.monotonic()
                elif kind == "level":
                    self._level = float(item[1])
                elif kind == "hearing":
                    self._show_hearing(item[1])
                elif kind == "font":
                    self._apply_font()
                elif kind == "devices":
                    self._devices = (item[1], item[2])
                    self.mic_var.set(item[1])
                    self.spk_var.set(item[2])
                elif kind == "lines":
                    self._update_lines(item[1], item[2], item[3])
                elif kind == "call":
                    item[1]()
                elif kind == "access":
                    self._open_access(item[1] if len(item) > 1 else None)
                elif kind == "line":
                    self._handle_line(item[1], item[2])
                elif kind == "append":
                    self._handle_append(item[1])
                elif kind == "note":
                    self._handle_note(item[1])
                if self._closing:
                    return  # quit() destroyed the window
        except queue.Empty:
            pass
        except Exception:
            log.exception("ui item failed")
            try:
                self.textbox.configure(state="disabled")  # an item that failed between _begin_insert and _end_insert
            except tk.TclError:
                pass
        if self._closing:
            return
        try:
            self._tick_ui()
        except Exception:
            log.exception("ui tick failed")
        self._drain_after = self.root.after(50, self._drain_ui)

    def _tick_ui(self):
        """Everything that is derived from the current state: band colour, orb, buttons, hint, countdown."""
        now = time.monotonic()
        self._tick_wake(now)
        self._tick_asks(now)
        self._tick_tasks(now)
        self._tick_notify()
        self._tick_words()
        self._end_stuck_turn()
        if self._aside and self.state != BUSY and not (self.state == APPROVING and self.turn_open):
            self._come_back()  # the desktop work is over (a card asked mid-work: the approved step comes next)
        if self.from_standby and self._maybe_back_to_standby(now):
            return  # the window is gone
        state, conv, muted, asked = self.state, self.conversation, self.muted, self.approval
        yes_no, plan = asked is not None and asked.kind == "approve", asked is not None and asked.action == "plan"
        raw = self._status_raw
        key = classify_status(raw)
        text = raw
        if now < self._estop_until:
            key, text = "estopped", "已紧急停止"
        elif state == BUSY and conv and self.player is not None and getattr(self.player, "ducked", False):
            key, text = ("you_stopped", "停了，在听你说") if self.cut else ("you_talking", "你在说…")
        elif self._awaits_model(key):
            key, text = "starting", LOADING
        elif key == "waiting" and asked is not None and not asked.front:
            text = f"{asked.line_name} 在等你"
        elif key == "thinking" and now - self._status_at >= 3:  # it may go on for minutes
            text = f"{raw} {for_how_long(now - self._status_at)}"
        text = status_display(text, muted)
        mic_open = conv and self.cfg.barge_in and state == BUSY
        band = band_for(key, mic_open, muted)
        bg_token, edge_token = BAND_COLORS[band]
        bg = COLORS[bg_token]
        orb_kind, fg_token, _ = STATES[key]
        fg = COLORS[fg_token]
        if muted and key in ("listening", "recording", "you_talking", "you_stopped"):
            fg = COLORS["text_secondary"]
        barge = key in ("thinking", "tool", "speaking", "transcribing") and mic_open and not muted
        shown = (text, key, bg, fg, muted, barge)
        if shown != self._band_shown:
            self._band_shown = shown
            self.status_var.set(text)
            if self.overlay is not None and self.overlay.shown:
                self.overlay.set_status(self._aside_line())
            self.root.after_idle(self._fit_chip)
            self.band.configure(bg=bg)
            self.edge.configure(bg=COLORS[edge_token] if edge_token else bg)
            self.status_label.configure(bg=bg, fg=fg)
            self.transparent_label.configure(bg=bg, fg=fg)
            self.orb.set(orb_kind, bg, muted, barge)
            self.chip.set(self.chip.name, self.chip.badge, self.chip.badge_kind, bg=bg, dark=(band == "ask"))
        self.orb.set_level(self._level)
        # buttons
        enabled = self.ready and not self.daemon_gone
        conv_text = "■ 结束对话" if conv else "● 开始对话"
        tap = {IDLE: "说一段", RECORDING: "发送", LISTENING: "发送", BUSY: "打断", APPROVING: "不行" if yes_no else "说一段"}[state]
        if state == BUSY and self.queued:
            tap = f"撤销排队 · {len(self.queued)}"
        tap_kind = "disabled" if not enabled else "danger" if yes_no else "primary"
        mute_text = "静" if self._bar_mode == 2 else ("取消静音" if muted else "静音")
        mute_kind = "disabled" if not enabled else "mute" if muted else "secondary"
        if yes_no:
            mute_text, mute_kind = "可以", ("disabled" if not enabled else "primary")
        elif plan:
            mute_text, mute_kind = "就这么做", ("disabled" if not enabled else "primary")
        for b, txt, kind in ((self.btn_tap, tap, tap_kind), (self.btn_conv, conv_text, "disabled" if not enabled else "secondary"),
                             (self.btn_mute, mute_text, mute_kind)):
            if b.cget("text") != txt:
                b.configure(text=txt)
            if b._kind != kind:
                style_button(b, self.theme, kind)
        # hint row and card footnote
        if not self.ready:
            situation = "disconnected" if key in ("failed", "disconnected") else "starting"
        elif self.daemon_gone:
            situation = "closed" if "已关闭" in self.daemon_gone else "disconnected"
        elif yes_no:
            situation = "ask_waits" if not asked.listening else "ask_muted" if muted else "ask"
        elif plan:
            situation = "plan_waits" if not asked.listening else "plan_muted" if muted else "plan"
        elif asked is not None:
            situation = "muted" if muted else "question_waits" if not (asked.listening or conv) else "choose" if asked.options else "question"
        elif muted:
            situation = "muted"
        elif state == RECORDING:
            situation = "recording"
        elif state == LISTENING:
            situation = "listening"
        elif state == BUSY:
            situation = ("busy_queue" if self.queued else "busy_conv") if conv else "busy_single"
        else:
            situation = "idle"
        hint = hint_for(situation, key_name(self.cfg.hotkey), key_name(self.cfg.send_key) if self.cfg.send_key else "", self.cfg.hold_seconds)
        text, strong = hint.text, hint.strong
        if self.card is not None and self.card_info.get("override"):
            text, strong = self.card_info["override"], "ask"
        if (text, strong) != self._hint_shown:
            self._hint_shown = (text, strong)
            self.hint_label.configure(font=self.theme.font("ctrl_bold" if strong else "cap"),
                                      fg=COLORS["state_listen"] if strong == "listen" else COLORS["state_ask"] if strong == "ask" else COLORS["text_secondary"])
            self.hint_var.set(text)
            self._fit_hint()
        self._tick_card()
        if self.follow and self.page == "transcript" and not self._at_bottom():
            self.textbox.see("end")
        # jobs disappear ten minutes after they ended
        stale = [jid for jid, j in self.jobs.items() if j.get("ended") and time.time() - j["ended"] > 600]
        if stale:
            for jid in stale:
                del self.jobs[jid]
            self._update_lines(*self._lines_snapshot)
        # the access page opens by itself when the service has no way to reach Claude
        if self.ready and not self._access_checked:
            self._access_checked = True
            acc = (self.client.info or {}).get("access")
            if isinstance(acc, dict):
                self._access_info = acc
                self._paint_access_summary()
                if not acc.get("ok"):
                    self._open_access(acc)


SPEAKERS = {"claude": "Claude", "deepseek": "DeepSeek", "openai": "GPT"}
