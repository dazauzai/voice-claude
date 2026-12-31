"""Quitting and going back to standby (docs/architecture.md, "Standby"): is the window idle, what quitting would
interrupt, the shutdown handshake with the service, and the dialogs asked on the way (守卫 kept or stopped, OK /
Cancel). Mixed into App; separate because the quit path is one story of its own that touches the service, the
standby process and the window, and reads most easily in one place. The state names live here too, so the other
mixins can read App.state without importing app.py."""
from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from tkinter import messagebox

from . import config, standby, testing
from .ui_theme import COLORS
from .ui_widgets import CheckRow, flat_button, place_button

log = logging.getLogger("voiceclaude.app")  # the window's logger: tests watch voiceclaude.app's log

IDLE, RECORDING, LISTENING, BUSY, APPROVING = "idle", "recording", "listening", "busy", "approving"  # App.state
STANDBY_QUIT_WORDS = {"ask": "问我", "keep": "保留守卫", "stop": "关掉守卫"}  # [ui] standby_on_quit


def standby_choice(pref: str, ask) -> tuple[str | None, str | None]:
    """What to do with a running standby on quit: (action, remembered). pref "keep" / "stop" decides without asking;
    "ask" calls ask() -> (choice, remember) or None (the question closed: no quit). remembered is the value to write
    to config when the box was ticked, else None."""
    if pref in ("keep", "stop"):
        return pref, None
    r = ask()
    if r is None:
        return None, None
    choice, remember = r
    choice = "stop" if choice == "stop" else "keep"
    return choice, (choice if remember else None)


def ask_standby(parent, theme) -> tuple[str, bool] | None:
    """退出后守卫保留吗？ 保留 / 关掉, with 记住，以后不再问. (choice, remember), or None when closed. Tests replace it."""
    return _choose(parent, theme, "守卫（听唤醒词的那个）还在。退出后保留它吗？", [("stop", "关掉守卫"), ("keep", "保留守卫")], "记住，以后不再问")


CLOSED_TOO = [("on", "关着也做"), ("off", "关着就不做")]


def closed_question(n: int) -> str:
    return f"有 {n} 个定时任务。voice-claude 关着的时候，到点也自己打开来做吗？\n会加一个开机启动项。"


def ask_closed(parent, theme, n: int) -> tuple[str, bool] | None:
    """关着的时候，定时任务也做吗？ Tests replace it."""
    return _choose(parent, theme, closed_question(n), CLOSED_TOO)


def _choose(parent, theme, text: str, buttons: list[tuple[str, str]], check: str = "") -> tuple[str, bool] | None:
    """(the button's id, the box ticked), or None when closed; the last button is the one Enter presses. As the workbench's _dialog."""
    px = theme.px
    win = tk.Toplevel(parent)
    win.title("退出 voice-claude")
    win.transient(parent)
    win.resizable(False, False)
    win.configure(bg=COLORS["bg_card"])
    out: list = [None]
    pad = px(16)
    tk.Label(win, text=text, font=theme.font("ctrl"), fg=COLORS["text_primary"],
             bg=COLORS["bg_card"], anchor="w", justify="left", wraplength=px(360)).pack(fill="x", padx=pad, pady=(pad, px(8)))
    remember = tk.BooleanVar(value=False)
    if check:
        CheckRow(win, theme, check, remember, lambda on: None, COLORS["bg_card"]).pack(fill="x", padx=(pad - px(2), pad))
    row = tk.Frame(win, bg=COLORS["bg_card"])
    row.pack(fill="x", padx=pad, pady=(px(8), pad))

    def pick(choice):
        out[0] = (choice, bool(remember.get()))
        win.destroy()

    last = buttons[-1][0]
    for i, words in buttons:
        b = flat_button(row, theme, words, lambda i=i: pick(i), **({"kind": "primary"} if i == last else {}))
        place_button(b, theme, side="right", **({"padx": (0, px(8))} if i == last else {}))
    win.bind("<Return>", lambda e: pick(last))
    win.bind("<Escape>", lambda e: win.destroy())
    win.protocol("WM_DELETE_WINDOW", win.destroy)
    win.update_idletasks()
    x = parent.winfo_rootx() + max(0, (parent.winfo_width() - win.winfo_reqwidth()) // 2)
    y = parent.winfo_rooty() + max(0, (parent.winfo_height() - win.winfo_reqheight()) // 3)
    win.geometry(f"+{x}+{y}")
    win.grab_set()
    win.focus_set()
    parent.wait_window(win)
    return out[0]


def ask_ok(parent, title: str, text: str) -> bool:
    """A native OK / Cancel question, Cancel being the default. Tests replace it."""
    return bool(messagebox.askokcancel(title, text, parent=parent, icon="warning", default="cancel"))


class QuitMixin:
    """Quitting, idle detection, the shutdown handshake and the timers around it. How a window asks (_ask_ok,
    _ask_standby, _ask_closed), waits (_after) and what it holds unsent (_draft, _reading_settings) is the window's; here as Tk has it."""

    def _after(self, ms: int, fn) -> None:
        self.root.after(ms, fn)

    def _draft(self) -> str:
        """What is typed and not sent."""
        return self.typebox.value().strip()

    def _reading_settings(self) -> bool:
        return self.page != "transcript"

    def _show_standby_on_quit(self, value: str) -> None:
        """Any window: 退出时 was answered with 记住."""

    def _serviceless(self) -> bool:
        return not self.ready or bool(self.daemon_gone) or not getattr(self.client, "connected", False)

    def _request_quit(self, then=None):
        """then: run once the quit is confirmed, before the service is asked to shut down (现在进入值守)."""
        with self.lock:
            if self._quit_requested or self._quit_asking:  # (× once more, with its questions up)
                return
            self._quit_asking = True
        try:
            self._ask_and_quit(then)
        finally:
            self._quit_asking = False

    def _ask_and_quit(self, then) -> None:
        jobs, busy, stop_standby = "ask", False, False
        if not self._serviceless():
            asked = self._quit_questions(then is None)
            if asked is None:
                return
            jobs, busy, stop_standby = asked
        if stop_standby:
            try:
                standby.stop_standby()
                log.info("quit: standby stopped as chosen")
            except Exception as e:
                log.warning("standby not stopped: %s", e)
        alone = self._serviceless()  # from the start, or it went while you were asked
        self._quit_requested = True
        if then is not None:
            try:
                then()
            except Exception as e:
                log.warning("before quitting: %s", e)
                self._note(f"（{e}）")
        if alone:
            log.info("quit without the service (ready=%s, gone=%r)", self.ready, self.daemon_gone)
            self.quit()
            return
        log.info("quit: asking the service to shut down (jobs=%s)", jobs)
        self._status("正在退出…")
        threading.Thread(target=self._shutdown_for_quit, args=(jobs, len(self._lines_snapshot[0]), busy), daemon=True, name="quit").start()

    def _quit_questions(self, about_standby: bool) -> tuple[str, bool, bool] | None:
        """(what becomes of the running jobs, whether a line is cut off, whether standby is to stop as well); None: one of them was closed,
        or answered with no, and the window stays."""
        # The standby (守卫, the wake-word listener) is its own process and outlives the window: keep it or not, asked
        # once per quit unless you chose to be asked no more (设置 → 唤醒词 → 退出时). Entering standby never asks.
        action = "keep"
        if about_standby and not testing.under_test_runner() and standby.standby_running():  # tests: never this machine's standby
            action, remember = standby_choice(getattr(self.cfg, "standby_on_quit", "ask"),
                                              self._ask_standby)
            if action is None:
                return None
            if remember:
                self.cfg.standby_on_quit = remember
                config.save("ui", "standby_on_quit", remember)
                self._show_standby_on_quit(remember)
        # Whether the 定时任务 are to be done with voice-claude closed as well is asked when it matters, and once.
        if self.tasks["ask_closed"] and not self._serviceless():
            too = self._ask_closed(self.tasks["on"])
            if too is None:
                return None
            if not self._serviceless():  # (or it is asked another time)
                try:
                    r = self.client.task("", f"closed_{too[0]}")
                except Exception as e:
                    r = {"ok": False, "message": str(e)}
                if (r.get("problem") or not r.get("ok")) and not self._ask_ok("退出 voice-claude", f"{r.get('message')}\n仍要退出吗？"):
                    return None
        # One question for everything that quitting interrupts. Running jobs are stopped, not left behind: whether a
        # job outlives the service depends on how the service was started, and nobody would be watching it anyway.
        parts = []
        busy = self._busy_lines()
        if busy:
            parts.append(f"{busy[0]} 正在回答。" if len(busy) == 1 else f"{len(busy)} 条线路正在进行。")
        running = [j for j in self.jobs.values() if j.get("state") == "running"]
        if running:
            parts.append(f"有 {len(running)} 个后台任务正在运行，退出会停止{'它' if len(running) == 1 else '它们'}。")
        if parts and not self._serviceless() and not self._ask_ok("退出 voice-claude", "\n".join(parts) + "\n仍要退出吗？"):
            return None
        return "stop" if running else "ask", bool(busy), action == "stop"  # jobs this window has not seen: the service asks about them out loud

    def _quit_unanswered(self):
        if self._ask_ok("退出 voice-claude", "后台服务未响应。\n关闭窗口？"):
            self.quit()
            return
        self._quit_requested, self.served_until = False, 0.0
        self._status("空闲")

    # ----- 退出 voice-claude: stop the background service, then close the window -----
    def _busy_lines(self) -> list[str]:
        """Names of the lines that are still working or waiting for you (the manager counts as 总机)."""
        lines, active, _ = self._lines_snapshot
        names = []
        for lid, l in lines.items():
            if l.get("state") in ("working", "waiting"):
                names.append("总机" if (l.get("kind") == "manager" or lid == "manager") else str(l.get("name") or lid))
        if (self.turn_open or any(self._in_front(a) for a in self.asks.values())) and active:
            current = lines.get(active, {})
            name = "总机" if (current.get("kind") == "manager" or active == "manager") else str(current.get("name") or active)
            if name not in names:
                names.insert(0, name)
        return names

    def _end_service(self, **how) -> dict:
        """It answers with the time up to which the 定时任务 have been dealt with. Its bye says so again, but no window waits for ever for that."""
        self.served_until = self.served_until or time.time()
        r = self.client.shutdown(**how)
        self.served_until = float(r.get("done_until") or self.served_until)
        return r

    def _shutdown_for_quit(self, jobs: str, n_lines: int, lines_confirmed: bool = False):
        """lines_confirmed: the dialog above already asked about the lines that are answering."""
        try:
            try:
                r = self._end_service(jobs=jobs, lines_confirmed=lines_confirmed)
            except TypeError:  # an older client: the service asks about busy lines (and, older still, jobs) by voice
                try:
                    r = self._end_service(jobs=jobs)
                except TypeError:
                    r = self._end_service()
        except Exception as e:
            log.warning("shutdown for quit failed: %s", e)
            self.ui_q.put(("call", self._quit_unanswered))
            return
        if "先问" in str(r.get("message", "")):  # the service asks by voice; its bye closes the window
            wait_ms = int((self.ASK_SECONDS + 15 + 3 * max(1, n_lines)) * 1000)
            self.ui_q.put(("call", lambda: self._after(wait_ms, self._quit_turned_down)))
            return
        # A normal bye closes the window immediately. Allow for the daemon's
        # 15 s record budget even with just one conversation.
        wait_ms = int(max(20, 5 + 3 * max(1, n_lines)) * 1000)
        self.ui_q.put(("call", lambda: self._after(wait_ms, self._quit_anyway)))

    def _quit_anyway(self):
        if not self._closing:
            log.info("no bye after the shutdown; closing the window anyway")
            self.quit()

    def _idle_now(self) -> bool:
        """Nothing that going back to standby would interrupt or lose: no turn, question, queue, rewind, draft; no line
        working and nothing unread on any line; no running job; no reply from another session on its way; no reminder up,
        nothing of a 定时任务 still to be said, none due within the hour (nobody does it while the window is closed; when they are done then
        as well, none due in a moment), and not a window that the alarm has opened for one and nobody has looked at;
        not muted (going back would open the microphone again); not on a settings page."""
        lines, soon = self._lines_snapshot[0], 120 if self.tasks["closed"] else 3600
        return (self.ready and not self._quit_requested and not self.muted and self.state == IDLE and not self.conversation
                and (self.speaker is None or self.speaker.idle() or self.speaker.stuck())  # still reading out
                and not self.turn_open and not self.asks and not self.queued and not self._rewinding
                and not self.reminders and not self._to_say and not 0 < self.next_task < time.time() + soon and not self.by_alarm
                and not self._reading_settings() and not self._draft() and not self._relays_waiting
                and not any(l.get("state") == "working" or int(l.get("unread") or 0) for l in lines.values())
                and not any(j.get("state") == "running" for j in self.jobs.values()))

    @staticmethod
    def _relay_key(data: dict) -> str:
        """One wait per message sent (the SendMessage id); older services only name the session."""
        return str(data.get("relay") or data.get("session") or data.get("to") or "?")

    def _touched(self, _event=None):
        """You used the window (a key, a click, the wheel): the idle clock starts again, and a window shrunk aside
        comes back and stays for a while."""
        self._idle_since = time.monotonic()
        if self._aside:  # a window event: already on the Tk thread
            self._hands_off_until = time.monotonic() + self.ASIDE_HOLD_SECONDS
            self._come_back()

    def _maybe_back_to_standby(self, now: float) -> bool:
        """True when the window has just been closed."""
        gone = bool(self.daemon_gone)
        if gone:  # what the service last said (lines working, jobs, unread) will never change now
            idle = not self.muted and not self._reading_settings() and not self._draft()
        else:
            idle = self._idle_now()
        if not idle:
            self._idle_since = now
            return False
        minutes = float(getattr(self.cfg, "wake_idle_minutes", 0) or 5)
        if now - self._idle_since < minutes * 60:
            return False
        log.info("idle %.0f min: back to standby", minutes)
        if self.speaker is not None and not self.speaker.idle() and self.speaker.stuck():
            log.warning("speech has not moved for over a minute (the sound card stopped taking audio?); closing anyway")
        self._quit_requested = True
        if self.daemon_gone or not getattr(self.client, "connected", True):
            self.quit()  # nothing to shut down: just close (standby takes over)
            return True
        self._status("回到值守…")
        # "keep": a timer never stops a job (one this window never heard about included)
        threading.Thread(target=self._shutdown_for_quit, args=("keep", len(self._lines_snapshot[0]), True), daemon=True,
                         name="standby").start()
        return False

    def _quit_turned_down(self):
        """No bye long after the service's question: the answer was 不行 (or none), so the window stays."""
        if self._closing or not self._quit_requested:
            return
        log.info("quit: the service stayed up after its question")
        self._quit_requested, self.served_until = False, 0.0
        self._status("空闲")
        self._note("（没有退出：后台服务还开着）")
