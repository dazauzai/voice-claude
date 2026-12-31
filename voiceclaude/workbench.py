"""The workbench: the default window. A page in Edge WebView2 (workbench_ui/) with every conversation in a sidebar, tool
calls and file changes in the transcript, and the settings; `--classic` opens the small Tk window (app.py) instead.

The voice side is the classic window's own (voice_loop.py), so a hotkey, a spoken 可以 or a queued sentence behave the
same in both. This class gives it a face: what it wants shown becomes events for the page (workbench_server.py), and the
page's requests become calls here. Typing works without the speech models: until they are there, Silence stands in."""
from __future__ import annotations

import logging
import os
import queue
import re
import secrets
import threading
import time
import urllib.parse
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from . import __version__, access, attachments, audio, board_window, config, money, notify, opening, past, paths, personas, shortcuts, standby, testing, \
    text as textmod, tts, update, usage_view, voices, web_search, webwindow
from .app_attachments import AttachmentsMixin
from .app_quit import APPROVING, BUSY, CLOSED_TOO, LISTENING, RECORDING, STANDBY_QUIT_WORDS, QuitMixin, closed_question
from .app_requests import RequestsMixin
from .settings_ops import SettingsOps
from .ui_theme import classify_status, key_name, status_display
from .voice_asks import Ask, Given
from .voice_loop import GO_ON, NEW_CHAT, Sending, Silence, VoiceLoop, outgoing
from .workbench_server import EventBus, make_http_server

log = logging.getLogger("voiceclaude.workbench")

MANAGER = "manager"  # its line id
LINE_EVENTS = {"thought", "text", "writing", "tool", "tool_result", "todos", "diff", "done", "delivery", "context", "compacted"}  # shown in the conversation they belong to
THEME_NAMES = {"auto": "跟随系统", "light": "浅色", "dark": "深色"}
SETTINGS_PAGES = {"access": "AI 服务商", "look": "外观和通知", "listen": "麦克风和断句", "aloud": "朗读", "wake": "唤醒和值守", "persona": "人设",
                  "tasks": "定时任务", "memory": "记忆", "words": "认错的词", "permissions": "权限", "search": "搜索", "usage": "用量", "about": "更新和文件"}  # as in app.js
HALF_SAID = "（没说完）"
IMAGE_MIMES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
    ".gif": "image/gif", ".bmp": "image/bmp", ".ico": "image/x-icon", ".avif": "image/avif", ".svg": "image/svg+xml",
}
MAX_IMAGE_BYTES = 25 * 1024 * 1024
# what the voice side also writes as notes for the classic window; the page shows each of these in its own way
SHOWN_OTHERWISE = ("· ", "——", "附件：", "出错：", "（撤销了排队", "提醒：", "定时任务 · ")


class WorkbenchController(SettingsOps, VoiceLoop, RequestsMixin, QuitMixin, AttachmentsMixin):
    TICK = 0.1
    DIALOG_SECONDS = 300

    def __init__(self, cfg: config.Config, *, woken: bool = False, from_standby: bool = False, by_alarm: bool = False,
                 client_factory=None, enable_voice: bool = True):
        super().__init__(cfg, woken=woken, from_standby=from_standby, by_alarm=by_alarm)
        if client_factory is not None:
            self.client = client_factory(self._on_event)
        self.client.markdown = not cfg.read_aloud
        self.speaker = self.player = self.mic = self.endpointer = self.answer_endpointer = Silence(cfg)
        self.enable_voice = enable_voice and not testing.under_test_runner()
        self.voice_ready, self.voice_loading, self.voice_problem = False, self.enable_voice, ""
        self.token = secrets.token_urlsafe(24)
        self.bus = EventBus()
        self.window: Any = None  # the pywebview window
        self.problem = ""  # why the service could not be reached
        self._draft_parts = {}  # attachments and speech corrections by conversation
        self._chat_cwds: dict[str, str] = {}  # line -> cwd cache for resolving relative image paths
        self._background: dict[str, Any] = {"running_chats": [], "subagents": [], "active_subagents": 0, "total_subagents": 0, "jobs": []}
        self.parked: dict[str, list[str]] = {}  # queued in a conversation you left: sent there when its turn ends
        self.outbox: dict[str, list[dict]] = {}  # per conversation: messages on their way, and those that did not go out
        self.dialogs: dict[str, dict] = {}
        self._taken = ""  # the line whose turn was joined midway (_take_up)
        self._stopped: deque[str] = deque(maxlen=50)  # ids of the turns stopped here: they are not joined again
        self._status_raw = "正在连接后台服务…"
        self._lines_snapshot: tuple = ({}, "", "")
        self._devices = ("", "")
        self._level = 0.0
        self._shown_voice: dict = {}
        self._chats_dirty = False
        self._chats_at = 0.0
        self._healthy = False
        self._last_providers: dict = {}
        self._aside = False

    # ---------- startup and the end ----------

    def start(self) -> None:
        for fn, name in ((self._ui_loop, "wb-ui"), (self._start, "wb-start")):
            threading.Thread(target=fn, daemon=True, name=name).start()

    def _start(self) -> None:
        try:
            self._open_service()
            self._land()
            self.ready = True
            self._status("空闲")
        except Exception as e:
            log.exception("the service cannot be reached")
            if self._gone_again():
                return
            self.problem = str(e)
            self._status("启动失败")
            self.bus.publish("reload")
            return
        self.bus.publish("reload")
        if self.enable_voice:
            self._start_sound()

    def _start_sound(self) -> None:
        self.voice_loading = True
        try:
            self._open_sound()
            self.voice_ready, self.voice_problem = True, ""
            self._start_listening()
            self._greet()
        except Exception as e:
            log.exception("no sound")
            self._no_microphone(e)
        finally:
            self.voice_loading = False

    def _no_microphone(self, e: Exception) -> None:
        self.voice_ready, self.voice_problem = False, str(e)
        self._note(f"（语音没有加载：{e}）")

    def _looked_at(self) -> None:
        super()._looked_at()
        self.from_standby = False  # what you type is on the page, unseen here: only you close this window

    def _unfold(self) -> None:
        notify.unfold()

    def _greet(self) -> None:
        if self.woken:
            super()._greet()

    def _land(self) -> None:
        """Always in a conversation, never on the manager nor, by itself, in a 定时任务's: the one in front, else the latest, else a new one."""
        chats = [c for c in self.client.list_chats().get("chats") or [] if not c.get("task")]
        pick = next((c["line"] for c in chats if c.get("active")), chats[0]["line"] if chats else "")
        r = self.client.select_chat(pick) if pick else self.client.create_chat(title=NEW_CHAT)
        if not r.get("ok"):
            log.info("no conversation in front: %s", r.get("message"))
        self._chats_dirty = True

    @property
    def closing(self) -> bool:
        return self._closing

    def request_close(self) -> bool:
        """The window's ×. True: close now. Otherwise the same questions as 退出 are asked on the page first."""
        if self._closing:
            return True
        threading.Thread(target=self._close_asked, daemon=True, name="wb-close").start()
        return False

    def _close_asked(self) -> None:
        if self.bus.listeners:
            self._request_quit()
            return
        log.info("no page to ask on: closing")  # a page that never came up must not keep the window open
        self._quit_requested = True
        try:
            if getattr(self.client, "connected", False):
                self._end_service(jobs="keep", lines_confirmed=True)
        except Exception as e:
            log.warning("shutdown: %s", e)
        self.quit()

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.bus.publish("closing")
        self.notifier.close()
        self._close_sound()
        self.client.close()
        try:
            board_window.close_all()  # the boards are the window's: they go with it
        except Exception:
            log.warning("board windows not closed", exc_info=True)
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                log.info("the window is already gone", exc_info=True)

    # ---------- the window's own thread ----------

    def _ui_loop(self) -> None:
        last = 0.0
        while not self._closing:
            try:
                self._ui_item(self.ui_q.get(timeout=self.TICK))
            except queue.Empty:
                pass
            except Exception:
                log.exception("ui item failed")
            now = time.monotonic()
            if now - last >= self.TICK and not self._closing:
                last = now
                try:
                    self._tick(now)
                except Exception:
                    log.exception("ui tick failed")

    def _ui_item(self, item: tuple) -> None:
        kind = item[0]
        if kind == "call":
            item[1]()
        elif kind == "level":
            self._level = max(self._level, float(item[1]))
        elif kind == "font":
            self.bus.publish("font", {"size": item[1]})
        elif kind == "devices":
            self._devices = (str(item[1]).strip(), str(item[2]).strip())
            self.bus.publish("saved")

    def _tick(self, now: float) -> None:
        self._tick_wake(now)
        self._tick_asks(now)
        self._tick_tasks(now)
        self._tick_notify()
        self._tick_words()
        self._end_stuck_turn()
        if self.from_standby and self._maybe_back_to_standby(now):
            return
        self._push_voice()
        if self.state in (RECORDING, LISTENING, APPROVING) and self.voice_ready:
            self.bus.publish("level", {"level": round(self._level, 4)})
        self._level = 0.0
        if self._chats_dirty and self.ready and now - self._chats_at > 0.3:
            self._chats_dirty, self._chats_at = False, now
            self._push_chats()

    def _push_voice(self) -> None:
        shown = self.voice()
        if shown != self._shown_voice:
            self._shown_voice = shown
            self.bus.publish("voice", shown)

    def _push_chats(self) -> None:
        try:
            r = self.client.list_chats()
        except Exception as e:
            log.warning("no list of conversations: %s", e)
            return
        if r.get("ok"):
            cwds = self.__dict__.setdefault("_chat_cwds", {})
            for c in r.get("chats") or []:
                if c.get("line") and c.get("cwd"):
                    cwds[str(c["line"])] = str(c["cwd"])
            self.bus.publish("chats", {"active": self._front(r), "chats": r.get("chats") or []})

    def _push_providers(self, force: bool = False) -> dict:
        try:
            r = self.client.list_providers(force=True) if force else self.client.list_providers()
        except (ConnectionError, TimeoutError) as e:
            log.warning("provider refresh failed: %s", e)
            return {"ok": False, "message": str(e)}
        if r.get("ok"):
            self._last_providers = r
            self.bus.publish("providers", r)
        return r

    def _front(self, chats: dict) -> str:
        """The conversation in front: one of the list, or the manager after 回到总机; "" while there is no conversation."""
        line, rows = str(getattr(self.client, "active", "") or chats.get("active") or ""), chats.get("chats") or []
        return line if any(c["line"] == line for c in rows) or (rows and line == MANAGER) else ""

    # ---------- what the voice side wants shown (voice_loop.py) ----------

    def _status(self, s: str) -> None:
        self._status_raw = s

    def _append(self, s: str) -> None:
        """The answer goes to the page as events with their conversation and turn (_line_event)."""

    def _line(self, who: str, s: str) -> None:
        """What you said is shown when it is sent (_say), waits in the queue (voice()), or was an order (_route)."""

    def _note(self, s: str) -> None:
        text = str(s).strip()
        if not text or text.startswith(SHOWN_OTHERWISE):
            return
        if text.startswith("（") and text.endswith("）"):
            text = text[1:-1]
        self.bus.publish("note", {"line": self.client.active, "text": text})

    @staticmethod
    def _card(a: Ask) -> dict:
        return {"id": a.id, "line": a.line, "action": a.action, "kind": a.kind, "question": a.question, "detail": a.detail, "always": a.always,
                "options": a.options, "many": a.many, "seconds": a.seconds, "until": a.expires}

    def cards(self) -> list[dict]:
        """Every question that waits, oldest first."""
        with self.lock:
            return [self._card(a) for a in self.asks.values()]

    def _asked(self, a: Ask) -> None:
        self.bus.publish("ask", self._card(a))

    def _ask_heard(self, a: Ask, text: str) -> None:
        self.bus.publish("ask_heard", {"id": a.id, "text": text})

    def _ask_over(self, a: Ask, given: Given | None) -> None:
        self.bus.publish("ask_over", {"id": a.id, "answer": given.yes if given else None})

    def _show_todos(self, data: dict) -> None:
        """Above the text box, from the event itself."""

    def _show_transparent(self, on: bool) -> None:
        self.transparent = on
        self.bus.publish("saved")

    def _show_saved(self, text: str = "已保存") -> None:
        self.bus.publish("saved")

    def _show_autostart(self, on: bool) -> None:
        self.bus.publish("saved")

    def _show_standby_on_quit(self, value: str) -> None:
        self.bus.publish("saved")

    def _usage_changed(self) -> None:
        self.bus.publish("usage_changed")

    def _open_access(self, access_info: dict | None = None) -> None:
        self.bus.publish("show_page", {"page": "access"})

    def _open_settings(self) -> None:
        self.bus.publish("show_page", {"page": "settings"})

    def _req_open_settings(self, args: dict) -> dict:
        page = str(args.get("page") or "").strip().lower()
        if page not in SETTINGS_PAGES:
            return super()._req_open_settings(args)
        self.bus.publish("show_page", {"page": page})
        return {"ok": True, "message": f"设置的「{SETTINGS_PAGES[page]}」打开了"}

    def _show_reminders(self) -> None:
        self.bus.publish("reminders", {"reminders": list(self.reminders.values())})

    def _voice_coming(self) -> bool:
        return self.voice_loading

    def _insert_labelled(self, kind: str, label: str, text: str) -> None:
        self.bus.publish("relay", {"line": self.client.active, "who": label, "text": text})

    def _refresh_attach_row(self) -> None:
        self.bus.publish("attachments", {"line": getattr(self, "turn_line", ""), "files": self._files()})

    def _step_aside(self) -> None:
        """The workbench is an ordinary window: nothing to shrink."""

    def _record_tool_event(self, item: dict) -> None:
        """Shown from the event itself (_line_event); likewise a result and a file change."""

    _record_tool_result = _insert_diff_notice = _insert_delivery = _record_tool_event

    def _refresh_lines(self) -> None:
        active = self.client.active
        self._lines_snapshot = (dict(self.lines), active, str(self.lines.get(active, {}).get("name", active or "")))
        self._chats_dirty = True

    def _files(self) -> list[dict]:
        with self.lock:
            files = list(self.attachments)
        return [{"path": f, "name": Path(f).name} for f in files]

    @staticmethod
    def _waits_as(part: str) -> str:
        """A waiting sentence as the page shows it."""
        said, files = attachments.split(part)
        return f"{said}（附 {'、'.join(Path(f).name for f in files)}）" if files else said

    def voice(self) -> dict:
        """The state the page shows around the conversation: the status words, the buttons, the queue."""
        with self.lock:
            state, busy = self.state, self.turn_open
            queued = [self._waits_as(q) for q in self.queued] + [HALF_SAID + t for t in self.held]
            a = self.approval
            hears = a.id if a is not None and self.voice_ready and not self.muted and (a.listening or self.conversation) else ""
        raw = self._status_raw
        key, text = classify_status(raw), raw
        if state == BUSY and self.conversation and self.player.ducked:
            key, text = ("you_stopped", "停了，在听你说") if self.cut else ("you_talking", "你在说…")
        return {"text": status_display(text, self.muted), "key": key, "state": state, "busy": busy, "queue": queued, "hears": hears,
                "conversation": self.conversation, "muted": self.muted, "read_aloud": self.cfg.read_aloud,
                "transparent": self.transparent, "ready": self.voice_ready, "loading": self.voice_loading,
                "problem": self.voice_problem, "gone": self.daemon_gone}

    # ---------- questions on the page ----------

    def _dialog(self, title: str, text: str, buttons: list[tuple[str, str]], check: str = "") -> tuple[str, bool] | None:
        """(the button's id, the box ticked), or None: closed, not answered, or no page to ask on. The last button is
        the one that goes on."""
        if not self.bus.listeners:
            return None
        self._unfold()
        d = {"id": uuid.uuid4().hex[:8], "title": title, "text": text, "check": check,
             "buttons": [{"id": i, "label": w} for i, w in buttons]}
        done, out = threading.Event(), []
        self.dialogs[d["id"]] = {"shown": d, "done": done, "out": out}
        self.bus.publish("dialog", d)
        done.wait(self.DIALOG_SECONDS)
        self.dialogs.pop(d["id"], None)
        self.bus.publish("dialog_over", {"id": d["id"]})
        return out[0] if out else None

    def answer_dialog(self, d: dict) -> dict:
        waiting = self.dialogs.get(str(d.get("id") or ""))
        if waiting is None:
            return {"ok": False, "message": "这个问题已经过去了"}
        if d.get("button"):
            waiting["out"].append((str(d["button"]), bool(d.get("checked"))))
        waiting["done"].set()
        return {"ok": True}

    def _ask_ok(self, title: str, text: str) -> bool:
        r = self._dialog(title, text, [("no", "取消"), ("yes", "确定")])
        return r is not None and r[0] == "yes"

    def _ask_standby(self) -> tuple[str, bool] | None:
        return self._dialog("退出 voice-claude", "守卫（听唤醒词的那个）还在。退出后保留它吗？",
                            [("stop", "关掉守卫"), ("keep", "保留守卫")], check="记住，以后不再问")

    def _ask_closed(self, n: int) -> tuple[str, bool] | None:
        return self._dialog("退出 voice-claude", closed_question(n), CLOSED_TOO)

    def _off_ui(self, fn) -> None:
        """A question waits for you: not on the thread that keeps the page up to date."""
        threading.Thread(target=fn, daemon=True, name="wb-question").start()

    def _on_ui(self, fn, wait: float = 5.0):
        return fn()  # nothing here belongs to one thread

    def _settings_undo_update(self) -> None:
        self._off_ui(super()._settings_undo_update)

    def _quit_unanswered(self) -> None:
        self._off_ui(super()._quit_unanswered)

    def _after(self, ms: int, fn) -> None:
        t = threading.Timer(ms / 1000, fn)
        t.daemon = True
        t.start()

    def _draft(self) -> str:
        return ""

    def _reading_settings(self) -> bool:
        return False

    # ---------- events of the lines ----------

    def _on_daemon(self, kind: str, data: dict) -> None:
        if kind == "caught_up":
            data["done"].set()
            return
        if kind in LINE_EVENTS:
            self._line_event(kind, data)
        elif kind == "usage":
            self.bus.publish("usage", {"line": data.get("line"), "turn": data.get("turn"), "text": usage_view.turn_line(data),
                                       "spent": usage_view.chat_money(data.get("chat_cny"))})
            self._usage_changed()
            return
        elif kind == "spent":
            self.bus.publish("spent", {"line": data.get("line"), "spent": usage_view.chat_money(data.get("chat_cny"))})
            self._usage_changed()
            return
        elif kind == "memory":
            self.bus.publish("memory", {"texts": data.get("texts") or []})
            return
        elif kind == "goto":
            self.bus.publish("goto", {"line": data.get("line"), "turn": data.get("turn")})
            return
        elif kind == "shortcuts":
            self.bus.publish("shortcuts", {"list": data.get("list") or []})
            return
        elif kind == "words":
            self.bus.publish("words", {"list": data.get("list") or []})
            return
        elif kind == "word":
            self.bus.publish("word", {"heard": str(data.get("heard") or ""), "means": str(data.get("means") or ""), "kept": bool(data.get("kept")),
                                      "message": str(data.get("message") or ""), "before": data.get("before") or []})
            return
        elif kind == "job":
            job = str(data.get("job") or "")
            self.jobs[job] = {"id": job, "state": str(data.get("state") or ""), "note": str(data.get("note") or ""),
                              "started": (self.jobs.get(job) or {}).get("started", time.time())}
            self.bus.publish("jobs", {"jobs": self._running_jobs()})
            return
        elif kind == "tasks_changed":
            self.bus.publish("tasks", {k: data.get(k) or 0 for k in self.tasks})
            self._chats_dirty = True  # whose conversations are a task's, and which of them you have not looked at
        elif kind == "bypass":
            self._chats_dirty = True
            self.bus.publish("saved")
            return
        elif kind == "background":
            self._background = data
            self.bus.publish("background", data)
            return
        elif kind == "notice" and (data.get("greeting") or data.get("background_done")):  # where the microphone is / background unread: the sidebar shows it
            return
        elif kind in ("rewound", "rolled_back"):  # the history is shorter now, or its files are as they were
            self.bus.publish("reload", {"line": data.get("line")})
            return
        super()._on_daemon(kind, data)

    def _line_event(self, kind: str, data: dict) -> None:
        self.bus.publish(kind, {**data, "line": str(data.get("line") or self.client.active or "")})

    def _on_line(self, data: dict) -> None:
        line, old = data["line"], getattr(self, "turn_line", None)
        moved, in_turn = bool(data.get("active")) and old is not None and old != line, False
        if moved:
            with self.lock:
                self._draft_parts[old] = (self.attachments, self._in_box)
                self.attachments, self._in_box = self._draft_parts.pop(line, ([], []))
                in_turn = self.turn_open  # its line event comes after its end
                if self.queued:  # said to the conversation you are leaving: it still goes there
                    self.parked.setdefault(old, []).extend(self.queued)
                    self.queued.clear()
        super()._on_line(data)
        if data.get("active"):
            self._chats_dirty = True
            self._take_up(line, bool(data.get("busy")), str(data.get("turn") or ""))
        elif not data.get("busy"):
            self._send_parked(line)
        if moved:
            self._refresh_attach_row()
        if moved and not in_turn and not (self.lines.get(old) or {}).get("busy"):
            self._send_parked(old)

    def _take_up(self, line: str, busy: bool, turn: str) -> None:
        """The conversation in front may be in a turn this window did not start (you came back to it, the whiteboard
        was handed over, the window has just opened): what you say waits for its end, and the answer is read out."""
        over = False
        with self.lock:
            waiting = self.parked.pop(line, [])
            if busy:
                if not self.turn_open and not self._rewinding and turn not in self._stopped:
                    self.splitter = textmod.SentenceSplitter()
                    self.reply = ""
                    self.turn_open, self._turn_id = True, turn
                    self._taken = line
                    if self.state not in (RECORDING, APPROVING):
                        self.state = BUSY
                        self._status("思考中…")
            else:
                if self._taken == line and self.turn_open:  # a turn of the service's own has no done
                    self.turn_open, self._turn_id, self.splitter, over = False, "", None, True
                self._taken = ""
            self.queued[:0] = waiting
        if over:
            self._check_turn_finished()
        if not busy:
            self._send_queued()

    def _begin_turn(self, parts: list[str] | None = None, drop_reading: bool = True, line: str = "") -> Sending:
        self._taken = ""
        return super()._begin_turn(parts, drop_reading, line)

    def _stop_turn(self, why: str, quiet: bool = True) -> None:
        if self._turn_id:
            self._stopped.append(self._turn_id)  # its last events must not open it again
        super()._stop_turn(why, quiet)

    def _words_waiting(self) -> dict[str, str]:
        parked = {line: str((self.lines.get(line) or {}).get("turn") or "") for line in self.parked}
        return {**{line: turn for line, turn in parked.items() if turn}, **super()._words_waiting()}

    def _on_hold(self) -> None:
        with self.lock:
            if self.ready:
                self.parked.clear()  # nothing goes on after an emergency stop, in no conversation
        super()._on_hold()

    def _stopped_behind(self, line: str) -> None:
        with self.lock:
            self.parked.setdefault(line, [GO_ON])  # the words for it go out with its next `line` event

    def _send_parked(self, line: str) -> None:
        with self.lock:
            parts = self.parked.pop(line, [])
            out = outgoing(line, parts)
            out = out._replace(heard=self._as_heard(out.parts))
        if parts:
            threading.Thread(target=self._say, args=(out,), daemon=True, name="wb-parked").start()

    # ---------- what you say ----------

    def _route(self, text: str, typed: bool = False) -> Sending | None:
        waiting = len(self.queued)
        out = super()._route(text, typed)
        if out is None and len(self.queued) <= waiting:  # an order to voice-claude itself, not a message
            self.bus.publish("order", {"line": self.client.active, "text": text})
            if textmod.fixed_phrase(shortcuts.text_for(text) or text) == "open_access":
                self._open_access()
        return out

    @staticmethod
    def _image_items(paths: list[str]) -> list[dict[str, str]]:
        return [{"path": str(f), "name": Path(f).name} for f in paths if Path(f).suffix.lower() in IMAGE_MIMES]

    def _say(self, out: Sending) -> None:
        with self.lock:
            self.outbox.setdefault(out.line, []).append({"id": out.turn, "user": out.text, "files": out.files, "status": "running", "message": "",
                                                         "at": time.time(), "heard": out.heard})
        self._push_voice()
        self.bus.publish("turn_start", {"line": out.line, "turn": out.turn, "parts": out.parts, "files": [Path(f).name for f in out.files],
                                        "images": self._image_items(out.files), "heard": bool(out.heard)})
        super()._say(out)

    def _went_out(self, out: Sending, turn: str) -> None:
        self._take_out(out.line, out.turn)
        if turn != out.turn:  # the service gave it another id
            self.bus.publish("reload", {"line": out.line})

    def _say_failed(self, out: Sending, why: str, spoken: str) -> None:
        """It stays in its conversation, to be changed and sent again."""
        with self.lock:
            for m in self.outbox.get(out.line, []):
                if m["id"] == out.turn:
                    m.update(status="failed", message=why)
            if out.line == self.client.active:
                self._files_back(out.files)
            if out.turn == self._turn_id:
                self.speaker.say(spoken)
                self.turn_open, self._turn_id = False, ""
                self._after_turn()
        self.bus.publish("turn_failed", {"line": out.line, "turn": out.turn, "text": out.text, "message": why})

    def _take_out(self, line: str, turn: str) -> dict | None:
        with self.lock:
            m = next((m for m in self.outbox.get(line, []) if m["id"] == turn), None)
            if m is not None:
                self.outbox[line].remove(m)
            return m

    def take_unsent(self, d: dict) -> dict:
        """改了再发: a message that did not go out goes back into the text box, its files with it. drop: it only goes."""
        line = str(d.get("line") or "")
        m = self._take_out(line, str(d.get("turn") or ""))
        if m is None:
            return {"ok": False, "message": "这句不在了"}
        if not d.get("drop"):
            with self.lock:
                if line == getattr(self, "turn_line", self.client.active):
                    self._files_back(m["files"])
                    self._came_back(m["heard"], m["user"])
                else:
                    files, heard = self._draft_parts.setdefault(line, ([], []))
                    files[:0] = [f for f in m["files"] if f not in files]
                    if m["heard"]:
                        heard.append((m["heard"], m["user"]))
        return {"ok": True, "text": m["user"]}

    def _to_box(self, text: str) -> None:
        self.bus.publish("draft", {"line": self.client.active, "text": text})

    def _still_waiting(self) -> list[str]:
        waiting = super()._still_waiting() + [p for parts in self.parked.values() for p in parts]
        self.parked.clear()
        return waiting

    def send(self, d: dict) -> dict:
        """The text box. answering: the question of this conversation that was on the page when you began to type. anew: it was empty then."""
        text, line = str(d.get("text") or "").strip(), str(d.get("line") or "")
        if not text and not self.attachments:
            return {"ok": False, "message": ""}
        if not self.ready:
            return {"ok": False, "message": self.problem or "正在连接后台服务"}
        if self.daemon_gone:
            return {"ok": False, "message": f"后台服务断开了：{self.daemon_gone}"}
        if not self.attachments and (m := re.fullmatch(r"/compact(?:\s+(.*))?", text, re.I)):
            return self.compact_chat({"line": line or self.client.active, "focus": (m.group(1) or "").strip()})
        if not line or line != self.client.active:
            r = self._bring_front(line) if line else self.create_chat({})
            if not r.get("ok"):
                return r
        text = text or "看附件。"
        with self.lock:
            if line and line != (getattr(self, "turn_line", None) or self.client.active):
                return {"ok": False, "message": "对话正在切换，草稿已保留"}
            self._idle_since = time.monotonic()
            if self.state == RECORDING:
                return {"ok": False, "message": "正在录音"}
            log.info("typed input: %d chars", len(text))
            asked = self.asks.get(str(d.get("answering") or ""))
            if asked is not None and (not asked.line or asked.line == line) and (asked.in_words or not self.attachments):
                if self._type_answer(asked, self._with_files(text) if asked.in_words else text):
                    return {"ok": True}
            if d.get("anew"):  # nothing of what had come back is in it
                self._in_box = []
            out = self._route(text, typed=True)
            self.endpointer.reset()  # a sound picked up while you typed must not hold back the turn's requests
        if out:
            threading.Thread(target=self._say, args=(out,), daemon=True).start()
        return {"ok": True}

    def drop_queued(self, d: dict) -> dict:
        """不发了; back: 拿回来改, its files go back above the text box."""
        text = str(d.get("text") or "")
        with self.lock:
            if d.get("line") and d["line"] != self.client.active:
                return {"ok": False, "message": "对话已切换，排队内容未改动"}
            shown = [self._waits_as(q) for q in self.queued] + [HALF_SAID + t for t in self.held]
            if text not in shown:
                return {"ok": False, "message": "这句已经发出去了"}
            i = shown.index(text)
            part = self.queued.pop(i) if i < len(self.queued) else self.held.pop(i - len(self.queued))
            said, files = attachments.split(part)
            if d.get("back"):
                self._files_back(files)
                self._came_back(self._as_heard([said]), said)
        return {"ok": True, "text": said}

    def send_queued(self, d: dict) -> dict:
        """立刻发送: interrupt the current turn (if any) and send this queued sentence right away, keeping any others."""
        text = str(d.get("text") or "")
        with self.lock:
            if not self.ready or self.daemon_gone:
                return {"ok": False, "message": "后台服务未连接"}
            if self._rewinding:
                return {"ok": False, "message": "正在撤回，撤回完成后马上发"}
            if self.state == RECORDING:
                return {"ok": False, "message": "正在录音"}
            if d.get("line") and d["line"] != self.client.active:
                return {"ok": False, "message": "对话已切换，排队内容未发送"}
            shown = [self._waits_as(q) for q in self.queued] + [HALF_SAID + t for t in self.held]
            if text:
                if text not in shown:
                    return {"ok": False, "message": "这句已经发出去了"}
                i = shown.index(text)
                parts = [self.queued.pop(i) if i < len(self.queued) else self.held.pop(i - len(self.queued))]
            elif self.queued:
                parts = list(self.queued)
                self.queued.clear()
            elif self.held:
                parts = ["\n".join(self.held)]
                self.held.clear()
            else:
                return {"ok": False, "message": "没有排队的话"}
            rest_queued, rest_held = list(self.queued), list(self.held)
            had_turn, target = self.turn_open, self.client.active
            if had_turn:
                self._stop_turn("马上发排队的话", quiet=False)
            else:
                self.queued.clear()
                self.held.clear()
            self.queued[:] = rest_queued
            self.held[:] = rest_held
            self._idle_since = time.monotonic()
            self._line("你", "\n".join(attachments.split(p)[0] for p in parts))
            out = self._begin_turn(parts, line=target)
        self._push_voice()
        threading.Thread(target=self._send_after_interrupt, args=(out, parts, had_turn), daemon=True, name="wb-send-now").start()
        return {"ok": True}

    def _send_after_interrupt(self, out: Sending, parts: list[str], had_turn: bool) -> None:
        if had_turn:
            self._safe(self.client.interrupt, out.line)
        with self.lock:
            if out.turn in self._stopped:
                return
            if self._gone():
                self._words_back(parts)
                return
        self._say(out._replace(parts=[out.text]))

    def stop(self, d: dict) -> dict:
        """■ stops the answer (and drops what waits behind it), in the conversation in front."""
        with self.lock:
            if not self.ready or self.daemon_gone:
                return {"ok": False, "message": "后台服务未连接"}
            if self._end_news():
                return {"ok": True}
            self._stop_turn("")
            line = self.client.active
        self._safe(self.client.interrupt, line)
        return {"ok": True}

    def stop_all(self, d: dict) -> dict:
        self._on_hold()
        return {"ok": True}

    def answer(self, d: dict) -> dict:
        """The buttons and the field of a question's card. picked: options, counted from 0."""
        yes, text = bool(d.get("yes")), str(d.get("text") or "").strip()
        with self.lock:
            a = self.asks.get(str(d.get("id") or ""))
            if a is None:
                return {"ok": False, "message": "这个申请已经过去了"}
            picked = [i for i in d.get("picked") or [] if isinstance(i, int) and 0 <= i < len(a.options)]
            if a.kind != "approve" and yes and not text and not picked:
                return {"ok": False, "message": "选一个，或者写一句" if a.options else "写一句回答"}
            self._idle_since = time.monotonic()
            self._settle(a, yes, text, always=bool(d.get("always")), picked=picked, via="button", said=text)
        return {"ok": True}

    def rewind(self, d: dict) -> dict:
        line, turn = str(d.get("line") or self.client.active), str(d.get("turn") or "")
        if not turn:
            return {"ok": False, "message": "这一句还没有编号，等它答完"}
        self._start_rewind(line, str(d.get("text") or ""), turn=turn)
        return {"ok": True}

    def _rewound_here(self, r: dict, text: str, here: bool = True) -> None:
        self._rewinding = False
        said = str(r.get("message") or "")
        if said:
            self.speaker.say(said)
            self._note(f"（{said}）")
        if r.get("ok"):
            self.bus.publish("draft", {"line": r.get("line") or self.client.active, "text": str(r.get("text") or text)})
            self.bus.publish("reload", {"line": r.get("line") or self.client.active})
        self._send_queued()

    # ---------- the voice buttons ----------

    def _need_voice(self) -> dict | None:
        if self.voice_ready:
            return None
        if self.voice_loading:
            return {"ok": False, "message": "正在加载语音模型"}
        return {"ok": False, "message": f"语音没有加载：{self.voice_problem or '重启后再试'}"}

    def tap(self, d: dict) -> dict:
        """说话. A question that has the voice is read out again and listened to: its yes and no have buttons of their own."""
        no = self._need_voice()
        if no is None:
            with self.lock:
                if self.approval is not None and self.approval.kind == "approve":
                    self._ask_again(self.approval)
                else:
                    self._on_tap()
        return no or {"ok": True}

    def talk(self, d: dict) -> dict:
        no = self._need_voice()
        if no is None:
            self._on_double()
        return no or {"ok": True}

    def mute(self, d: dict) -> dict:
        no = self._need_voice()
        if no is None:
            with self.lock:
                self._flip_mute()  # only a mute button here: a question has buttons of its own
        return no or {"ok": True}

    # ---------- conversations ----------

    def _bring_front(self, line: str) -> dict:
        r = self.client.select_chat(line)
        if r.get("ok"):
            self._caught_up()
        return r

    def _show_line(self, line: str) -> None:
        threading.Thread(target=self._bring_front, args=(line,), daemon=True, name="wb-show").start()

    def _caught_up(self) -> None:
        """The events up to now are handled: a sentence sent next must not meet an older 'another line is in front'."""
        events = getattr(self.client, "events", None)
        if isinstance(events, queue.Queue):
            done = threading.Event()
            events.put(("caught_up", {"line": "", "done": done}))
            done.wait(2.0)

    def history(self, line: str, earlier: bool = False) -> dict:
        """A conversation as the page shows it: the stored turns, the running one with what it has said so far, and what
        did not go out. Events up to seq are in it; later ones may be too, and say where they belong (a text's at, a tool's
        id). earlier: how many turns are kept apart because the conversation got long; with earlier=True, those turns."""
        seq = self.bus.seq
        with self.lock:
            out = [dict(m) for m in self.outbox.get(line, [])]
        r = self.client.chat_history(line, earlier=earlier)
        if not r.get("ok"):
            return r
        if (cwd := str((r.get("chat") or {}).get("cwd") or "")):
            self.__dict__.setdefault("_chat_cwds", {})[line] = cwd
        turns = []
        for t in r.get("turns") or []:
            said, files = attachments.split(str(t.get("user") or ""))
            t = {**t, "user": said, "files": [Path(f).name for f in files], "images": self._image_items(files), "heard": bool(t.get("heard"))}
            if t.get("status") == "running":
                t["assistant"], t["thinking"] = str(r.get("reply") or ""), r.get("thinking") or {}
            t["used"] = usage_view.turn_line(t["used"]) if isinstance(t.get("used"), dict) else ""
            turns.append(t)
        for m in [] if earlier else out:
            if all(t["id"] != m["id"] for t in turns):  # else it has got there meanwhile
                i = next((i for i, t in enumerate(turns) if float(t.get("timestamp") or 0) > m["at"]), len(turns))
                turns.insert(i, {**m, "files": [Path(f).name for f in m["files"]], "images": self._image_items(m["files"]),
                                 "timestamp": m["at"], "heard": bool(m["heard"])})
        with self.lock:
            files = self.attachments if line == getattr(self, "turn_line", "") else self._draft_parts.get(line, ([], []))[0]
            attached = [{"path": f, "name": Path(f).name} for f in files]
        return {"ok": True, "line": line, "attachments": attached, "chat": r.get("chat"), "turns": turns, "seq": seq, "earlier": int(r.get("earlier") or 0),
                "todos": r.get("todos") or {}, "spent": usage_view.chat_money(r.get("spent_cny")), "remembered": r.get("remembered") or [],
                "context": r.get("context") or {}, "compactions": r.get("compactions") or []}

    def state_now(self, d: dict) -> dict:
        """Everything the page needs to draw itself."""
        out: dict[str, Any] = {"ok": True, "ready": self.ready, "problem": self.problem, "version": __version__,
                               "theme": self.cfg.theme, "font_size": self.font_size, "voice": self.voice(),
                               "keys": {"talk": key_name(self.cfg.hotkey), "send": key_name(self.cfg.send_key) if self.cfg.send_key else ""},
                               "asks": self.cards(), "dialogs": [w["shown"] for w in list(self.dialogs.values())],
                               "attachments": self._files(), "jobs": self._running_jobs(),
                               "background": dict(getattr(self, "_background", {"running_chats": [], "subagents": [], "active_subagents": 0, "total_subagents": 0, "jobs": []})),
                               "reminders": list(self.reminders.values()), "tasks": self.tasks,
                               "active": "", "chats": [], "history": None, "shortcuts": shortcuts.load(),
                               "providers": {"default": self.cfg.provider, "providers": []}}
        if self.ready and not self.daemon_gone:
            r = self.client.list_chats()
            out["chats"], out["active"] = r.get("chats") or [], self._front(r)
            try:
                out["providers"] = self.client.list_providers()
                if out["providers"].get("ok"):
                    self._last_providers = out["providers"]
            except TimeoutError:
                log.warning("provider list timed out while loading conversations")
                if self._last_providers:
                    out["providers"] = self._last_providers
                else:
                    threading.Thread(target=self._push_providers, daemon=True, name="wb-providers").start()
            if hasattr(self.client, "background_summary"):
                bg = self.client.background_summary()
                if bg.get("ok"):
                    self._background = bg
                    out["background"] = bg
            if out["active"]:
                h = self.history(out["active"])
                out["history"] = h if h.get("ok") else None
            if not self._healthy:  # the page is up and has the service's answers: this version works
                self._healthy = True
                threading.Thread(target=self._report_healthy, daemon=True, name="wb-healthy").start()
        return out

    def create_chat(self, d: dict) -> dict:
        cwd, provider = str(d.get("cwd") or ""), str(d.get("provider") or "")
        if not cwd and not d.get("hasDraft") and not self.attachments:  # an empty one is already there: use it instead of piling them up
            r = self.client.list_chats()
            line = self._front(r)
            now = next((c for c in r.get("chats") or [] if c["line"] == line), None)
            if now and not now.get("turn_count") and now.get("state") != "working" and provider in ("", now.get("provider")) \
                    and not self.outbox.get(line):
                return {"ok": True, "line": line, "history": self.history(line)}
        r = self.client.create_chat(title=NEW_CHAT, cwd=cwd, provider=provider)
        return self._chat_opened(r)

    def _new_chat(self) -> None:
        """Said: 新对话."""
        r = self.create_chat({})
        if r.get("ok"):
            self.speaker.say("新对话开好了。")
        else:
            self._say_back(str(r.get("message") or "新对话没有开成。"))

    def select_chat(self, d: dict) -> dict:
        line = str(d.get("line") or "")
        if line != self.client.active:
            self.speaker.stop()  # you went to another conversation: the last one's answer stays on its page
        return self._chat_opened(self.client.select_chat(line, with_turns=False))

    def _chat_opened(self, r: dict) -> dict:
        self._chats_dirty = True
        if not r.get("ok"):
            return r
        self._caught_up()
        return {"ok": True, "line": r["line"], "history": self.history(r["line"])}

    def rename_chat(self, d: dict) -> dict:
        self._chats_dirty = True
        return self.client.rename_chat(str(d.get("line") or ""), str(d.get("title") or ""))

    def delete_chat(self, d: dict) -> dict:
        line = str(d.get("line") or "")
        r = self.client.delete_chat(line, force=bool(d.get("force")))
        if r.get("ok"):
            self.parked.pop(line, None)
            self.outbox.pop(line, None)
            if all(c.get("task") for c in self.client.list_chats().get("chats") or []):
                self._land()
            self._caught_up()
            self._draft_parts.pop(line, None)
            self._chats_dirty = True
        return r

    def stop_chat(self, d: dict) -> dict:
        """Stop a background conversation or sub-session; close=True also releases its process while keeping history."""
        line = str(d.get("line") or "").strip()
        if not line:
            return {"ok": False, "message": "缺少对话 ID"}
        if d.get("close"):
            r = self.client.close_chat_line(line)
        else:
            r = self.client.interrupt(line)
        self._chats_dirty = True
        return r

    def fork_chat(self, d: dict) -> dict:
        """Fork a conversation (all turns, or up through `turn`) into a new branch conversation."""
        line = str(d.get("line") or self.client.active or "").strip()
        if not line:
            return {"ok": False, "message": "缺少对话 ID"}
        r = self.client.fork_chat(line, str(d.get("turn") or ""), str(d.get("title") or ""), bool(d.get("activate", True)))
        if r.get("ok"):
            self._chats_dirty = True
            if r.get("active") and r.get("line") == r.get("active"):
                return {**r, "history": self.history(r["line"])}
        return r

    def compact_chat(self, d: dict) -> dict:
        """Compact context for a conversation (button, /compact, or panel)."""
        line = str(d.get("line") or self.client.active or "").strip()
        if not line:
            return {"ok": False, "message": "缺少对话 ID"}
        r = self.client.compact_chat(line, str(d.get("focus") or "").strip())
        if r.get("ok"):
            self._chats_dirty = True
        return r

    def set_auto_compact(self, d: dict) -> dict:
        line = str(d.get("line") or self.client.active or "").strip()
        if not line:
            return {"ok": False, "message": "缺少对话 ID"}
        return self.client.set_auto_compact(line, bool(d.get("on")))

    def export_chat(self, d: dict) -> dict:
        new = past.place(str(d.get("cwd") or ""), str(d.get("title") or ""))
        got = self._file_dialog("SAVE", directory=str(new.parent), save_filename=new.name,
                                file_types=("Word 文档 (*.docx)", "Markdown (*.md)", "文本 (*.txt)"))
        if self.window is not None and not got:
            return {"ok": True}  # 取消
        return self.client.export_chat(str(d.get("line") or ""), got[0] if got else str(new))

    def roll_back(self, d: dict) -> dict:
        return self.client.rollback_diffs(str(d.get("line") or self.client.active), str(d.get("turn") or ""))

    # ---------- AI 服务商 ----------

    def switch_provider(self, d: dict) -> dict:
        """With a line: that conversation (and its model); without: the default for all."""
        line, provider, model = (str(d.get(k) or "") for k in ("line", "provider", "model"))
        r = self.client.switch_provider(provider, line, model=model)
        self._chats_dirty = True
        # Login probes can take longer than the switch itself. Their result
        # reaches the page separately, and must not mask a successful switch.
        threading.Thread(target=self._push_providers, daemon=True, name="wb-providers").start()
        return r

    def provider_key(self, d: dict) -> dict:
        r = self.client.set_provider_key(str(d.get("provider") or ""), str(d.get("key") or ""), bool(d.get("switch", True)))
        self._push_providers()
        self._voice_again(str(d.get("provider") or ""))
        if r.get("ok") and self._front(self.client.list_chats()) in ("", MANAGER):
            self._land()  # the first key: now there can be a conversation
            self.bus.publish("reload")
        return r

    def provider_clear(self, d: dict) -> dict:
        r = self.client.clear_provider_key(str(d.get("provider") or ""))
        self._push_providers()
        self._voice_again(str(d.get("provider") or ""))
        return r

    # ---------- attachments ----------

    def attach_paths(self, files: list[str]) -> dict:
        added = self._attach(files, via="drop")
        if not added and files:
            return {"ok": False, "message": "只能附文件，不能附文件夹" if any(os.path.isdir(f) for f in files) else "这几个已经附上了"}
        return {"ok": True}

    def attach_clipboard(self, d: dict) -> dict:
        files, _ = attachments.read_clipboard()
        return self.attach_paths(files) if files else {"ok": False, "message": "剪贴板里没有文件或图片"}

    def attach_pick(self, d: dict) -> dict:
        line = self.client.active
        files = self._file_dialog("OPEN", allow_multiple=True)
        with self.lock:
            if line != self.client.active:
                return {"ok": False, "message": "已切换对话，未附加文件"}
            return self.attach_paths(files) if files else {"ok": True}

    def attach_remove(self, d: dict) -> dict:
        self._remove_attachment(str(d.get("path") or ""))
        return {"ok": True}

    def pick_folder(self, d: dict) -> dict:
        got = self._file_dialog("FOLDER")
        return {"ok": True, "path": got[0] if got else ""}

    def _file_dialog(self, kind: str, **kw) -> list[str]:
        if self.window is None:
            return []
        import webview
        return [str(p) for p in self.window.create_file_dialog(getattr(webview.FileDialog, kind), **kw) or []]

    # ---------- settings ----------

    def settings(self, d: dict) -> dict:
        engine = self.cfg.tts_engine
        if engine == "fish":
            options = [{"id": v["id"], "name": v.get("title") or v["id"]} for v in tts.fish_recent()]
        elif engine in tts.ONLINE_VOICES:
            options = [{"id": vid, "name": f"{what}（{sex}）"} for vid, what, sex in tts.ONLINE_VOICES[engine]]
        else:
            options = [{"id": str(sid), "name": name} for name, sid in voices.NAMED.items()]
        voice = self._online_voice() if engine != "kokoro" else str(self.speaker.voice)
        if voice and voice != "默认" and all(o["id"] != voice for o in options):
            options.append({"id": voice, "name": voices.name_of(int(voice)) if engine == "kokoro" else (tts.fish_title(voice) or voice)})
        service = self.client.service_settings() if self.ready and not self.daemon_gone else {}
        keyword, _ = self.wake_settings()
        fish, (minimax, group), search = access.fish_key(), access.minimax_key(), access.search_api_key()
        return {"ok": True, "version": __version__, "theme": self.cfg.theme, "font_size": self.font_size, "notify": self.cfg.notify,
                "sound": {"ready": self.voice_ready, "loading": self.voice_loading, "problem": self.voice_problem,
                          "microphone": self._devices[0], "speaker": self._devices[1]},
                "read_aloud": self.cfg.read_aloud, "engine": engine, "engines": [{"id": k, "name": n} for k, n in self.ENGINE_NAMES.items()],
                "engine_price": money.reading_words(engine),
                "voice": voice, "voices": options, "speed": self.speaker.speed,
                "end_by": self.cfg.end_by, "silence": self.cfg.silence_seconds,
                "keys": {"fish": access.mask(fish) if fish else "", "minimax": access.mask(minimax) if minimax else "", "group": group,
                         "search": access.mask(search) if search else ""},
                "search": str(service.get("search") or "auto"),
                "searches": [{"id": k, "name": n} for k, n in web_search.PROVIDER_NAMES.items()],
                "persona": personas.current()[0], "personas": personas.names(),
                "permissions": [{"id": k, "name": label, "value": (service.get("permissions") or {}).get(k, "ask")}
                                for k, label in config.PERMISSION_LABELS.items()],
                "bypass": bool(service.get("bypass")),
                "transparent": bool(service.get("transparent", self.transparent)),
                "memory": service.get("memory") or {"on": False, "list": []}, "words": service.get("words") or [],
                "allowed": [{"what": a["what"], "name": a["name"]} for a in service.get("allowed") or []],
                "wake": {"keyword": keyword, "problem": self._wake_problem(), "running": standby.standby_running(),
                         "autostart": standby.autostart_enabled(), "on_quit": self.cfg.standby_on_quit,
                         "quit_words": [{"id": k, "name": w} for k, w in STANDBY_QUIT_WORDS.items()]},
                "backup": bool(update.latest_backup())}

    def devices(self, d: dict) -> dict:
        return {"ok": True, "microphones": audio.current_devices(False), "speakers": audio.current_devices(True)}

    def usage(self, d: dict) -> dict:
        r = self.client.usage()
        rows: list[dict] = [{"name": n, "value": v, "warn": w} for n, v, w in usage_view.settings_rows(r)]
        for row, pid in zip(rows, r.get("balances") or {}):  # they come first
            row["pay"] = (r.get("top_up") or {}).get(pid) or ""
        return {"ok": True, "rows": rows}

    def change(self, d: dict) -> dict:
        """One setting from the settings page: {name, value}."""
        name, value = str(d.get("name") or ""), d.get("value")
        fn = getattr(self, f"_change_{name}", None)
        if fn is None:
            return {"ok": False, "message": f"没有 {name} 这一项设置"}
        out = fn(value)
        return out if isinstance(out, dict) else {"ok": True, "message": out if isinstance(out, str) else ""}

    def _change_theme(self, value) -> None:
        self.cfg.theme = value if value in config.THEMES else "auto"
        self._persist("ui", "theme", self.cfg.theme)
        self.bus.publish("theme", {"theme": self.cfg.theme})

    def _req_set_theme(self, args: dict) -> dict:
        said = str(args.get("theme") or "").strip().lower()
        theme = said if said in THEME_NAMES else next((k for k, name in THEME_NAMES.items() if name in said), "")
        if not theme:
            return {"ok": False, "message": "颜色只有：" + "、".join(f"{k}（{name}）" for k, name in THEME_NAMES.items())}
        self._change_theme(theme)
        return {"ok": True, "message": f"换成{THEME_NAMES[theme]}了"}

    def _set_read_aloud(self, on: bool) -> str:
        said = super()._set_read_aloud(on)  # answers that are only shown may have lists and tables
        threading.Thread(target=self._safe, args=(self.client.answer_style, not on), daemon=True, name="wb-style").start()
        return said

    def _change_font_size(self, value) -> None:
        self._set_font(int(value))

    def _change_read_aloud(self, value) -> str:
        return self._set_read_aloud(bool(value))

    def _change_notify(self, value) -> str:
        return self._set_notify(bool(value))

    def _change_engine(self, value) -> dict:
        return self._req_set_tts_engine({"engine": value})

    def _change_voice(self, value) -> dict:
        return self._req_set_voice({"name": str(value)})

    def _change_speed(self, value) -> dict:
        return self._req_set_speed({"speed": value})

    def _change_end_by(self, value) -> str:
        return self._set_end_by(str(value))

    def _change_silence(self, value) -> str:
        return self._set_silence(float(value))

    def _change_microphone(self, value) -> dict | None:
        return self._need_voice() or self._req_set_microphone({"name": value})

    def _change_speaker(self, value) -> dict | None:
        return self._need_voice() or self._req_set_speaker({"name": value})

    def _change_fish_key(self, value) -> dict:
        return self._voice_key("fish", access.set_fish_key(str(value)) if value else access.clear_fish_key())

    def _change_minimax_key(self, value) -> dict:
        v = value if isinstance(value, dict) else {}
        return self._voice_key("minimax", access.set_minimax_key(str(v["key"]), str(v.get("group") or "")) if v.get("key")
                               else access.clear_minimax_key())

    def _voice_key(self, engine: str, result: tuple[bool, str]) -> dict:
        if result[0]:
            self._voice_again(engine)
        return {"ok": result[0], "message": result[1]}

    def _change_search_key(self, value) -> dict:
        ok, msg = access.set_search_api_key(str(value)) if value else access.clear_search_api_key()
        return {"ok": ok, "message": msg}

    def _change_search(self, value) -> dict:
        return self.client.set_search_provider(str(value))

    def _change_persona(self, value) -> dict:
        return self.client.persona_switch(str(value))

    def _change_permission(self, value) -> dict:
        v = value if isinstance(value, dict) else {}
        return self.client.set_permission(str(v.get("id") or ""), str(v.get("value") or ""))

    def _change_forget_allowed(self, value) -> dict:
        return self.client.forget_allowed(str(value or ""))

    def _change_memory(self, value) -> dict:
        return self.client.set_memory(bool(value))

    def _change_remember(self, value) -> dict:
        v = value if isinstance(value, dict) else {}
        return self.client.remember(str(v.get("text") or ""), str(v.get("instead_of") or ""))

    def _change_forget(self, value) -> dict:
        return self.client.forget(str(value or ""))

    def _change_bypass(self, value) -> dict:
        line = self.client.active
        if value is True and not self._ask_ok("开启当前对话的 Bypass？",
                "允许普通桌面操作、命令和原生工具编辑已有文件时免确认。后台桌面、删除和明确禁止的操作仍受限制。"
                "切换对话、紧急停止或后台服务重启后关闭。"):
            return {"ok": False, "message": "没有开启 Bypass"}
        return self.client.set_bypass(line, value is True)

    def _change_transparent(self, value) -> dict:
        """Turning it on is asked like the spoken 打开通透模式."""
        r = self.client.phrase("transparent_on" if value else "transparent_off")
        return {"ok": bool(r.get("ok", True)), "message": str(r.get("spoken") or ("等你回答" if value else ""))}

    def _change_wake_word(self, value) -> dict:
        return self._req_set_wake_word({"keyword": str(value)})

    def _change_standby_on_quit(self, value) -> None:
        self._set_standby_on_quit(str(value))

    def _change_autostart(self, value) -> dict:
        return self._req_standby({"action": "autostart_on" if value else "autostart_off"})

    # ---------- things to do ----------

    ACTIONS = {"board": lambda s, d: s._opened(s._open_board(str(d.get("line") or ""))),
               "records": lambda s, d: s._open_records(),
               "config": lambda s, d: s._open_config(),
               "folder": lambda s, d: s._open_folder(str(d.get("line") or "")),
               "check_update": lambda s, d: s._update_state(),
               "update": lambda s, d: s._update("now"),
               "undo_update": lambda s, d: s._settings_undo_update(),
               "enter_standby": lambda s, d: s._off_ui(s._enter_standby),
               "stop_standby": lambda s, d: s._stop_standby(),
               "quit": lambda s, d: s._off_ui(s._request_quit)}

    def action(self, d: dict) -> dict:
        fn = self.ACTIONS.get(str(d.get("name") or ""))
        if fn is None:
            return {"ok": False, "message": "没有这个操作"}
        out = fn(self, d)
        return out if isinstance(out, dict) else {"ok": True}

    @staticmethod
    def _opened(outcome: str | None) -> dict:
        ok = outcome in (board_window.OPENED, board_window.FRONT, board_window.COMING)
        return {"ok": ok, "message": "" if ok else str(outcome or "白板打不开")}

    def _update_state(self) -> dict:
        info = self._check_update()
        return {"ok": not info.get("error"), "message": update.words(info), "newer": bool(info.get("newer")), "latest": str(info.get("latest") or "")}

    def _open_folder(self, line: str) -> dict:
        r = self.client.chat_history(line or self.client.active)
        cwd = str((r.get("chat") or {}).get("cwd") or "")
        if not os.path.isdir(cwd):
            return {"ok": False, "message": f"文件夹不在了：{cwd}"}
        os.startfile(cwd)
        return {"ok": True}

    def _open_delivered(self, d: dict) -> dict:
        r = self.client.delivered(str(d.get("line") or ""), str(d.get("turn") or ""), int(d.get("n") or 0))
        why = str(r.get("message") or "") or opening.open_file(str(r["path"]), bool(d.get("folder")))
        return {"ok": not why, "message": why}

    def _chat_cwd(self, line: str) -> str:
        lid = line or self.client.active or ""
        cwds = self.__dict__.setdefault("_chat_cwds", {})
        if lid and lid in cwds:
            return cwds[lid]
        if lid:
            try:
                r = self.client.chat_history(lid)
                cwd = str((r.get("chat") or {}).get("cwd") or "")
                if cwd:
                    cwds[lid] = cwd
                    return cwd
            except Exception:
                pass
        return str(Path.home())

    def _resolve_image(self, raw: str, line: str = "") -> Path | None:
        text = str(raw or "").strip()
        if text.startswith("<") and text.endswith(">"):
            text = text[1:-1].strip()
        if not text:
            return None
        low = text.lower()
        if low.startswith(("http://", "https://", "data:", "javascript:", "mailto:")):
            return None
        if low.startswith("file://"):
            u = urllib.parse.urlparse(text)
            path_part = urllib.parse.unquote(u.path or "")
            if os.name == "nt" and re.match(r"^/[A-Za-z]:", path_part):
                path_part = path_part[1:]
            if u.netloc and u.netloc.lower() != "localhost":
                path_part = f"//{u.netloc}{path_part}"
            text = path_part
        else:
            text = re.split(r"[?#]", text, maxsplit=1)[0]
            if "%" in text:
                cand = urllib.parse.unquote(text)
                if os.path.isfile(os.path.expanduser(cand)):
                    text = cand
        expanded = os.path.expanduser(text)
        p = Path(expanded)
        if not p.is_absolute():
            p = Path(self._chat_cwd(line)) / p
        if p.suffix.lower() not in IMAGE_MIMES:
            return None
        try:
            resolved = p.resolve(strict=True)
            if not resolved.is_file():
                return None
            return resolved
        except OSError:
            return None

    def image_bytes(self, d: dict) -> tuple[bytes, str, int, dict[str, str]]:
        """Serve a validated local image file to the authenticated workbench window."""
        p = self._resolve_image(str(d.get("path") or ""), str(d.get("line") or ""))
        if p is None:
            return b"not found", "text/plain; charset=utf-8", 404, {}
        try:
            size = p.stat().st_size
            if size > MAX_IMAGE_BYTES:
                return b"image too large", "text/plain; charset=utf-8", 413, {}
            body = p.read_bytes()
        except OSError:
            return b"unreadable", "text/plain; charset=utf-8", 404, {}
        mime = IMAGE_MIMES[p.suffix.lower()]
        extra = {"Content-Security-Policy": "sandbox"} if mime == "image/svg+xml" else {}
        return body, mime, 200, extra

    def open_image(self, d: dict) -> dict:
        p = self._resolve_image(str(d.get("path") or ""), str(d.get("line") or ""))
        if p is None:
            return {"ok": False, "message": "图片文件不在了"}
        why = opening.open_file(str(p), bool(d.get("folder")))
        return {"ok": not why, "message": why}

    def _running_jobs(self) -> list[dict]:
        return [j for j in list(self.jobs.values()) if j.get("state") == "running"]

    # ---------- the page's requests ----------

    def routes(self) -> dict:
        return {
            "GET /api/state": self.state_now,
            "GET /api/history": lambda d: self.history(str(d.get("line") or self.client.active), earlier=bool(d.get("earlier"))),
            "GET /api/settings": self.settings,
            "GET /api/devices": self.devices,
            "GET /api/usage": self.usage,
            "GET /api/tasks": lambda d: self.client.tasks(),
            "POST /api/tasks": lambda d: self.client.task(str(d.get("task") or ""), str(d.get("do") or "")),
            "POST /api/send": self.send,
            "POST /api/stop": self.stop,
            "POST /api/stop_all": self.stop_all,
            "POST /api/plan": lambda d: self.client.plan(str(d.get("line") or ""), bool(d.get("on"))),
            "POST /api/depth": lambda d: self.client.choose_depth(str(d.get("line") or ""), str(d.get("level") or "")),
            "POST /api/stop_job": lambda d: self.client.stop_job(str(d.get("id") or "")),
            "POST /api/answer": self.answer,
            "POST /api/dialog": self.answer_dialog,
            "POST /api/queue/drop": self.drop_queued,
            "POST /api/queue/send": self.send_queued,
            "POST /api/unsent/take": self.take_unsent,
            "POST /api/rewind": self.rewind,
            "POST /api/rollback": self.roll_back,
            "POST /api/delivered": self._open_delivered,
            "POST /api/image/open": self.open_image,
            "POST /api/chats/new": self.create_chat,
            "POST /api/chats/select": self.select_chat,
            "POST /api/chats/rename": self.rename_chat,
            "POST /api/chats/delete": self.delete_chat,
            "POST /api/chats/fork": self.fork_chat,
            "POST /api/chats/compact": self.compact_chat,
            "POST /api/chats/auto_compact": self.set_auto_compact,
            "POST /api/chats/stop": self.stop_chat,
            "POST /api/chats/search": lambda d: self.client.search_chats(str(d.get("words") or "")),
            "POST /api/chats/export": self.export_chat,
            "POST /api/words/save": lambda d: self.client.save_word(str(d.get("heard") or ""), str(d.get("means") or ""), str(d.get("was") or "")),
            "POST /api/words/drop": lambda d: self.client.drop_word(str(d.get("heard") or ""), str(d.get("means") or ""), d.get("before") or []),
            "POST /api/words/fix": lambda d: self.client.fix_words(str(d.get("line") or ""), str(d.get("turn") or ""), str(d.get("text") or "")),
            "POST /api/shortcuts/save": lambda d: self.client.save_shortcut(str(d.get("name") or ""), str(d.get("text") or ""), str(d.get("was") or "")),
            "POST /api/shortcuts/drop": lambda d: self.client.drop_shortcut(str(d.get("name") or "")),
            "POST /api/providers/switch": self.switch_provider,
            "POST /api/providers/key": self.provider_key,
            "POST /api/providers/clear": self.provider_clear,
            "POST /api/providers/login": lambda d: self.client.login_provider(str(d.get("provider") or ""), str(d.get("mode") or "browser")),
            "POST /api/providers/logout": lambda d: (self.client.logout_provider(str(d.get("provider") or "")), self._push_providers())[0],
            "POST /api/providers/test": lambda d: self.client.test_provider(str(d.get("provider") or "")),
            "POST /api/providers/refresh": lambda d: self._push_providers(force=True),
            "POST /api/voice/tap": self.tap,
            "POST /api/voice/talk": self.talk,
            "POST /api/voice/mute": self.mute,
            "POST /api/attach/clipboard": self.attach_clipboard,
            "POST /api/attach/pick": self.attach_pick,
            "POST /api/attach/remove": self.attach_remove,
            "POST /api/pick_folder": self.pick_folder,
            "POST /api/settings": self.change,
            "POST /api/action": self.action,
        }


# ---------- the window ----------

def unavailable() -> str:
    """Why this window cannot open here, for the user ("" when it can); the small one opens then and says it."""
    if testing.under_test_runner():
        return testing.REFUSAL
    why = webwindow.missing()
    if not why:
        try:  # .NET and the browser control: start() would only find out when there is no way back to the small window
            from webview.platforms import winforms  # noqa: F401
        except Exception as e:
            log.warning("the parts of the window do not load", exc_info=True)
            why = f"组件 pywebview 加载失败（{e}）。退出 voice-claude，{paths.repair_hint()}"
    return f"工作台打不开：{why}。" if why else ""


class WorkbenchApp:
    def __init__(self, cfg: config.Config, *, woken: bool = False, from_standby: bool = False, by_alarm: bool = False):
        self.cfg = cfg
        self.ctrl = WorkbenchController(cfg, woken=woken, from_standby=from_standby, by_alarm=by_alarm)

    @property
    def served_until(self) -> float:
        return self.ctrl.served_until

    def run(self) -> None:
        if testing.under_test_runner():
            raise RuntimeError(testing.REFUSAL)
        import webview
        ctrl = self.ctrl
        srv = make_http_server(ctrl)
        threading.Thread(target=srv.serve_forever, daemon=True, name="wb-http").start()
        ctrl.start()
        win = webview.create_window("voice-claude", f"http://127.0.0.1:{srv.server_address[1]}/?token={ctrl.token}",
                                    width=1160, height=780, min_size=(720, 520), text_select=True, minimized=ctrl.by_alarm,
                                    background_color=webwindow.background(self.cfg.theme))
        ctrl.window = win
        if ctrl.by_alarm:
            there = notify.hands_off()
            win.events.shown += lambda: threading.Timer(0.5, there).start()
        win.events.closing += lambda: ctrl.request_close()  # False keeps it open
        win.events.loaded += lambda: self._accept_drops(win)
        try:
            if not ctrl.closing:  # (the alarm's, without a service: gone again before it is there)
                webwindow.start(webview, win, gui="edgechromium", icon=str(config.ICON))
        finally:
            ctrl.quit()
            srv.shutdown()
            srv.server_close()

    def _accept_drops(self, win) -> None:
        """Files dragged onto the page: only pywebview knows their paths (the page itself gets a copy without one)."""
        from webview.dom import DOMEventHandler

        def dropped(e: dict) -> None:
            files = [f.get("pywebviewFullPath") for f in (e.get("dataTransfer") or {}).get("files") or []]
            r = self.ctrl.attach_paths([f for f in files if f])
            if not r["ok"]:
                self.ctrl._note(r["message"])
        try:
            win.dom.document.events.drop += DOMEventHandler(dropped, prevent_default=True, stop_propagation=False)
        except Exception:
            log.warning("files cannot be dropped on the page", exc_info=True)
