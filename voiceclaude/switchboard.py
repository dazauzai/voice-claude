"""The switchboard: every line (manager, scratch, projects), which one the microphone is on, the mailboxes, the
permission gate, and the control requests coming from the lines' tool servers. Lives inside the daemon."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple

from . import access as accessmod, allowed, attachments, board, delivery, depths, engine_native, files, gateway, managers, memory, money, moves, native_context, native_tools, past, paths, personas, plan, projects, prompts, records, relay, risk, self_dev, session_store, shortcuts, task_runs, testing, text as textmod, todos, ui_theme, undo, usage, web_search, words
from .claude import DESKTOP_SERVER, MANAGER_SERVER, PERMISSION_MODE, SETTINGS_SERVER, ClaudeSession, desktop_script, server_spec
from .engine_codex import CodexSession
from .config import ALWAYS_ASK, PERMISSION_LABELS, PERMISSION_VALUES, TTS_ENGINES_ARE, Config, normalize_permission_value, save as config_save
from .jobs import Job, Jobs, looks_endless
from .line import CLOSED, DEAD, IDLE, STARTING, WAITING, WORKING, Line, file_hash, for_how_long
from .projects import Project

log = logging.getLogger(__name__)

MANAGER, SCRATCH = "manager", "scratch"
DESKTOP_ACTIONS = {"screenshot", "click", "type", "hotkey", "scroll", "open_app"}
POLICY_RANK = {"allow": 0, "ask": 1, "deny": 2}
# Spoken name -> what Claude Code is given. Fable is slow and expensive, so its approval question says so.
MODELS = dict(accessmod.CLAUDE_MODELS)  # one source; [providers.claude] models may override the ids
MODEL_ALIASES = {"飞宝": "fable", "飞five": "fable", "飞五": "fable", "飞5": "fable", "菲宝": "fable"}
MODEL_NOTES = {"fable": "Fable 回答慢、额度贵。"}
# Spoken name -> provider id (who answers). Keys are compared without spaces, lower-case.
PROVIDER_ALIASES = {"claude": "claude", "克劳德": "claude", "anthropic": "claude", "cloud": "claude",
                    "deepseek": "deepseek", "深度求索": "deepseek", "dipsik": "deepseek", "deepsick": "deepseek",
                    "antigravity": "antigravity", "agy": "antigravity", "gemini订阅": "antigravity", "谷歌订阅": "antigravity",
                    "gemini": "gemini", "google": "gemini", "谷歌": "gemini", "双子座": "gemini",
                    "kimi": "kimi", "月之暗面": "kimi", "moonshot": "kimi", "kimmy": "kimi", "基米": "kimi",
                    "gpt": "openai", "openai": "openai", "chatgpt": "openai", "open-ai": "openai"}


def _board_window(window_title: str) -> tuple[bool, bool]:
    """(a window with this exact title is there, it is the foreground window), from the desktop; never read in a unit
    test or off Windows (False, False). Only looks: nothing is moved or brought up."""
    if testing.under_test_runner() or sys.platform != "win32":
        return False, False
    try:
        import ctypes
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, window_title)
        return bool(hwnd), bool(hwnd) and u.GetForegroundWindow() == hwnd
    except Exception:
        log.debug("board window not read", exc_info=True)
        return False, False


def normalize_provider(text: str) -> str | None:
    t = str(text).strip().lower().replace(" ", "").replace("　", "")
    return PROVIDER_ALIASES.get(t)


def normalize_model(text: str) -> str | None:
    """'飞 five' / 'Fable 5' / 'claude-fable-5-2' -> 'fable', whatever its version; unknown -> None."""
    t = str(text).strip().lower().replace(" ", "").replace("　", "")
    named = re.fullmatch(r"(?:claude-?)?(opus|sonnet|fable)[-.\d]*", t)
    return named[1] if named else MODEL_ALIASES.get(t)
FRONTEND_PATHS = {"get_settings", "list_devices", "set_font_size", "set_microphone", "set_speaker",
                  "list_voices", "set_voice", "set_speed", "set_silence_seconds", "set_end_by", "set_tts_engine", "set_read_aloud", "set_theme", "set_notify",
                  "open_board", "open_settings", "standby", "set_wake_word", "check_update", "clipboard"}
PHRASES = {"back_to_manager", "scratch", "background_mode", "background_status", "shutdown_daemon", "transparent_on", "transparent_off",
           "forget_allowed", "rewind_last", "usage_status", "money", "progress", "delivery", "memories", "export_chat", "shortcuts", "words", "tasks", *depths.PHRASES}
TRANSPARENT_QUESTION = "开启通透模式：除了删除、修改或覆盖已有文件，所有操作直接执行，不再询问。设为禁止的仍然禁止。可以吗？"
BYPASS_QUESTION = "开启当前对话的 Bypass 模式？允许普通桌面操作、命令和编辑已有文件时免确认；后台桌面、删除和明确禁止的操作仍受限制，切换对话或重启后关闭。可以吗？"
SKILLS_TOO_OLD = "Claude Code 太旧，自带技能集不可用：运行 claude update 升级。"
TRANSPARENT_PASSED = "通透模式：直接执行。"  # what the model hears: nobody was asked, so never "用户同意了"
ALLOWED_BEFORE = "用户在这个对话里说过这类都允许：直接执行。"
PUT_RIGHT = "（用户改正了语音认错的一句话，原话是：「{}」）"
_PUT_RIGHT = re.compile("(.*)".join(map(re.escape, PUT_RIGHT.split("{}"))), re.S)
MEMORY_CHANGED = "（关于用户的记忆变了："
STILL_IN_THE_BIN = "删掉的还在回收站里，要拿回来在那里选中，点还原。"  # the turn that knew how they get back is taken back itself


class Answer(NamedTuple):
    """What came back from the user. As a condition: they said yes."""
    yes: bool | None = None  # None: nobody answered
    text: str = ""  # an answer in words; with a no, what to do instead
    always: bool = False  # and the next ones of this kind too (allowed.py)
    picked: tuple[int, ...] = ()  # of the options, counted from 0

    def __bool__(self) -> bool:
        return self.yes is True


class Switchboard:
    def __init__(self, cfg: Config, *, jobs: Jobs, emit: Callable[[str, dict], None],
                 forward: Callable[[str, dict], dict], session_factory: Callable[[Line, str], Any] | None = None,
                 scan_projects: Callable[[], list[Project]] = projects.scan, now: Callable[[], float] = time.monotonic,
                 ask_timeout: float = 60.0, patience: float | None = None, control_port: int = 0,
                 detect_access: Callable[[str], accessmod.AccessStatus] = accessmod.detect,
                 detect_provider: Callable[..., accessmod.AccessStatus] = accessmod.detect_provider,
                 reach: Callable[..., tuple[bool, str]] | None = None, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.jobs = jobs
        self.emit = emit  # events to the front end
        self.forward = forward  # requests only the front end can serve
        self.session_factory = session_factory or self._claude_session
        self.scan_projects = scan_projects
        self.now = now
        self.ask_timeout = ask_timeout  # a question about something the user has just asked for: no answer is a no
        self.patience = patience  # a question in the middle of a line's work: None = it waits until it is answered
        self.control_port = control_port
        self.detect_access = detect_access  # Claude (subscription / key); tests patch it
        self.detect_provider = detect_provider  # the other providers
        self.reach = reach or accessmod.check_reach  # 3-second TLS probe of a vendor before Claude Code is started on it
        self.access = accessmod.AccessStatus(False, "none", "还没检测接入方式")
        # Who answers by default (new lines, and the manager): [providers] default. Each line keeps its own.
        self.provider = str(getattr(cfg, "provider", "claude") or "claude").lower()
        if not accessmod.known_provider(self.provider):
            log.warning("unknown provider %r in config; using claude", self.provider)
            self.provider = "claude"
        # The translation gateway (LiteLLM) for OpenAI-format providers; started on first use, stopped with us.
        self.gateway = gateway.Gateway(cfg)
        self.manager_fallback = False  # the model manager could not start (its gateway, say): rules until access changes
        # Which brain serves the manager: "auto" = Claude Code when it is reachable, else the plain rules;
        # "claude" / "rules" force one. The manager is never tied to one vendor.
        self.manager_engine = str(getattr(cfg, "manager_engine", "auto") or "auto").lower()
        self.lock = threading.RLock()
        self.lines: dict[str, Line] = {}
        self.active_id: str = ""
        self.index: list[Project] = []
        self.pending: dict[str, dict] = {}  # questions waiting for the user's answer
        self.ask_locks: dict[str, threading.Lock] = {}  # one question of a line at a time ("" = the service's own)
        self.skills_told = False  # SKILLS_TOO_OLD said (once per daemon)
        self.bypass_line = ""  # foreground only, not persisted
        self.brake_gen = 0  # counts emergency stops: a request queued before one is never asked after it
        self.rewound_backup: dict[str, tuple[list[dict], int]] = {}  # line -> (turns its latest rewind dropped, files restored)
        self.transcript_tail = projects.transcript_tail  # tests replace it
        self.frontend_pid = 0  # the window's process: the desktop tools never type into it
        self.markdown = False  # answers are shown on a page and not read out (set_answer_style)
        self.forgotten: set[str] = set()  # projects whose saved conversation was dropped in this run
        self.lines_lock = threading.Lock()  # every read-modify-write of lines.json, from any thread
        self.usage = usage.Ledger(paths.USAGE_FILE)  # tokens and money per day and provider; the latest quota snapshots
        self.balances = money.Balances(cfg, self.usage, self._balance_came)
        self.tasks = task_runs.Runs(self, paths.TASKS_FILE, clock)  # 定时任务
        self.boards = board.Boards(paths.BOARDS_DIR)  # the shared whiteboard, one per project (board.py)
        self.boards.on_user_snapshot = self.board_shown_by_user
        self.last_usage: dict[str, dict] = {}  # line -> its latest "usage" event
        self.relays: dict[str, dict] = {}  # tool_use_id -> a message to another session, approved, not yet sent
        self.relay_watch = lambda target, path, offset, message, on_state, **kw: \
            relay.Watch(target, path, offset, message, on_state=on_state, **kw).run()
        self.max_lines = int(getattr(cfg, "max_lines", 3))
        self.idle_seconds = float(getattr(cfg, "idle_minutes", 10)) * 60
        # VOICECLAUDE_START_WITH lets a self-test pick its own project without touching config.toml
        self.start_with = os.environ.get("VOICECLAUDE_START_WITH") or str(getattr(cfg, "start_with", MANAGER) or MANAGER)
        self.stopping = False
        self.shutdown_hook: Callable[[], None] | None = None  # set by the daemon: how to actually exit
        self.restart_hook: Callable[[], None] | None = None  # the same, with the window closing as well (self_dev)
        self.turn_started: dict[str, float] = {}  # line id -> when the current turn was sent (latency log)
        self._last_bg_sig: Any = None  # dedup identical background summary events
        self.line_started: dict[str, float] = {}  # line id -> when its claude process was launched

    # ---------- startup ----------

    GREETING = "我是总机，要去哪个项目？"

    def start(self) -> None:
        """Check how we reach Claude; with a working access method bring up the manager line. Without one the
        daemon still runs (settings, jobs, the access page) and tells the front end what is missing."""
        paths.ensure()
        self.refresh_index()
        self.access = self.provider_status(self.provider)
        log.info("access: %s %s; manager engine %s -> %s", self.access.method, self.access.message,
                 self.manager_engine, self.manager_brain())
        if not self.access.ok:
            self.emit("notice", {"text": self._not_connected() + " 总机先用基本功能。"})
        self.start_lines()
        self.tasks.begin()

    def manager_brain(self) -> str:
        """'claude' or 'rules' for the manager line, given the config and what is reachable."""
        if self.manager_engine == "rules" or self.manager_fallback:
            return "rules"
        if self.manager_engine == "claude":
            return "claude" if self.access.ok else "rules"
        return "claude" if self.access.ok else "rules"

    def start_lines(self) -> None:
        """Only the manager line starts now; the scratch line and project lines come up when first needed
        (every Claude process plus its tool servers costs seconds of CPU at startup)."""
        if MANAGER in self.lines and self.lines[MANAGER].state not in (DEAD, CLOSED):
            return
        self.open_line(MANAGER, "总机", str(paths.MANAGER_DIR), MANAGER)
        if self.lines[MANAGER].state == DEAD and self.manager_brain() == "claude":
            # e.g. the default vendor's gateway would not start: a manager on rules beats no manager at all
            self.manager_fallback = True
            self.emit("notice", {"text": "总机的模型线起不来，先用规则总机（只能转接和报后台）。"})
            self.open_line(MANAGER, "总机", str(paths.MANAGER_DIR), MANAGER)
        if self.start_with.lower() in (MANAGER, "总机", ""):
            self.switch(MANAGER)  # announces the greeting; the line takes the user's words right away
        else:
            r = self.switch_to_project(self.start_with)
            if not r["ok"]:
                self.switch(MANAGER, announce=r["message"])

    # ---------- access (how we reach Claude) ----------

    def access_status(self) -> dict:
        return {"ok": True, "message": self.access.message, "access": self.access.as_dict()}

    def provider_status(self, pid: str) -> accessmod.AccessStatus:
        """Can this provider answer right now? (Claude through detect_access, the others through detect_provider.)"""
        pid = normalize_provider(pid) or pid
        if pid == "claude":
            st = self.detect_access(self.cfg.command)
            st.provider, st.provider_name = "claude", accessmod.provider_for("claude", self.cfg).name
            st.model = st.model or str(self.cfg.model or "")
            return st
        return self.detect_provider(pid, self.cfg.command, cfg=self.cfg)

    def _after_access_change(self, mark_lines: bool = True) -> dict:
        """Re-detect the default provider and fix the manager up; mark_lines=False when the caller already marked
        the lines that actually change (a provider switch), so nothing restarts twice or is announced twice."""
        before = self.manager_brain()
        self.manager_fallback = False  # the model manager gets another chance now that something changed
        self.access = self.provider_status(self.provider)
        log.info("access now: %s %s", self.access.method, self.access.message)
        if self.access.ok:
            manager = self.lines.get(MANAGER)
            if manager is None or manager.state in (DEAD, CLOSED):
                self.start_lines()
            elif before != self.manager_brain():  # the manager was running on rules: swap in the real brain
                self._close_line(manager, "接入好了，换成真正的总机")
                self.start_lines()
            elif mark_lines:  # lines are up: reconnect them so the new method takes effect after their turns
                for l in self.lines.values():
                    l.pending_restart = True
                self.emit("notice", {"text": "接入方式变了，各条线这一轮结束后重新连接。"})
        return {"ok": self.access.ok, "message": self.access.message, "access": self.access.as_dict()}

    def set_api_key(self, key: str) -> dict:
        st = accessmod.set_api_key(key)
        if not st.ok and st.method == "none" and "样子不对" in st.message:
            return {"ok": False, "message": st.message, "access": st.as_dict()}
        return self._after_access_change()

    def clear_api_key(self) -> dict:
        accessmod.clear_api_key()
        return self._after_access_change()

    def test_access(self) -> dict:
        """test_provider("claude") under its 7a name."""
        r = self.test_provider("claude")
        return {**r, "access": self.provider_status("claude").as_dict()}

    # ---------- providers: who answers (Claude / DeepSeek / Kimi / Gemini / GPT); Claude Code is the engine, except GPT
    # through a ChatGPT plan (Codex) ----------

    @staticmethod
    def _own_route(st: accessmod.AccessStatus) -> bool:
        """GPT through the user's own Codex login: Codex reaches its own endpoints, so neither our reachability probe
        nor the LiteLLM gateway applies (a signed-in Codex must work on an install without LiteLLM)."""
        return st.method in ("codex_login", "agy_login")

    def _ensure_gateway(self, pid: str) -> None:
        """OpenAI-format providers talk through the LiteLLM gateway: have it running before a line starts."""
        if accessmod.provider_for(pid, self.cfg).via != "litellm":
            return
        ok, msg = self.gateway.ensure(pid)
        if not ok:
            raise RuntimeError(f"{accessmod.provider_for(pid, self.cfg).name}：{msg}")

    def _key_changed(self, pid: str) -> None:
        """A key was saved or cleared: a proxy holding the old one stops (the next line start brings it back with
        the current keys), and lines on that provider reconnect after their turns."""
        self.balances.forget(pid)
        if accessmod.provider_for(pid, self.cfg).via == "litellm":
            self.gateway.stop()
        for l in self.lines.values():
            if l.provider == pid and l.state not in (DEAD, CLOSED):
                l.pending_restart = True

    def _provider_models(self, pid: str) -> dict[str, str]:
        p = accessmod.provider_for(pid, self.cfg)
        if pid == "antigravity":
            from . import engine_antigravity
            return engine_antigravity.available_models(p.models)
        return dict(p.models)

    def _provider_info(self, pid: str) -> dict:
        p = accessmod.provider_for(pid, self.cfg)
        st = self.access if pid == self.provider and pid != "antigravity" else self.provider_status(pid)
        d = p.as_dict()
        if pid == "antigravity":
            login_state = "logged_in" if st.ok else ("not_installed" if not st.claude else "not_logged_in")
            d["installed"] = bool(st.claude)
            models = self._provider_models(pid)
            d["models"], d["model_ids"] = list(models), models
        elif pid == "claude":
            login_state = "logged_in" if st.method == "subscription" else ("not_installed" if not st.claude else "not_logged_in")
        elif pid == "openai":
            login_state = "logged_in" if st.method == "codex_login" else accessmod.codex_login_state()[0]
        else:
            login_state = ""
        d.update(configured=bool(accessmod.provider_key(pid)), account=st.account, ok=st.ok, message=st.message,
                 is_default=pid == self.provider, model=st.model or d["model"], login_state=login_state,
                 engine="acp" if pid == "antigravity" else "codex" if st.method == "codex_login" else "native" if p.via == "native" else "claude")
        return d

    def login_provider(self, pid: str, mode: str = "browser") -> dict:
        """The access page's "登录…" button: run that vendor's own login (we never handle the tokens)."""
        pid = normalize_provider(pid) or pid
        if pid == "antigravity":
            from . import engine_antigravity
            r = engine_antigravity.start_login()
        elif pid == "openai":
            from . import engine_codex
            r = engine_codex.start_login(mode=mode)
        elif pid == "claude":
            r = accessmod.start_claude_login(self.cfg.command)
        elif accessmod.known_provider(pid):
            return {"ok": False, "message": f"{accessmod.provider_for(pid, self.cfg).name}没有登录这种方式，填 key 就行。", "default": self.provider}
        else:
            return {"ok": False, "message": f"没有叫 {pid} 的厂商", "default": self.provider}
        return {**r, "provider": self._provider_info(pid), "default": self.provider, "access": self.access.as_dict()}

    def logout_provider(self, pid: str) -> dict:
        pid = normalize_provider(pid) or pid
        if pid == "openai":
            from . import engine_codex
            ok, msg = engine_codex.logout()
        elif pid == "claude":
            ok, msg = False, "Claude Code 的登录请在终端里用 claude 自己退出（/logout）。"
        else:
            return {"ok": False, "message": "这家没有登录可退", "default": self.provider}
        r = self._after_access_change() if (ok and pid == self.provider) else {"access": self.access.as_dict()}
        return {"ok": ok, "message": msg, "provider": self._provider_info(pid), "default": self.provider, "access": r["access"]}

    def list_providers(self, force: bool = False) -> dict:
        if force:
            accessmod.invalidate_status_caches()
        return {"ok": True, "message": "", "default": self.provider,
                "providers": [self._provider_info(pid) for pid in accessmod.PROVIDER_ORDER],
                "lines": [{"line": l.id, "name": l.name, "provider": l.provider, "model": getattr(l.session, "model", "") or ""}
                          for l in self.lines.values() if l.state not in (DEAD, CLOSED)]}

    def set_provider_key(self, pid: str, key: str, switch: bool = False) -> dict:
        """Save a key. switch=True (the access page's "save and use it") makes it the default when it can answer;
        otherwise the default only moves to it when the current default cannot answer at all, and then also when its
        host is out of reach just now: that is told, and it passes."""
        pid = normalize_provider(pid) or pid
        ok, msg = accessmod.set_provider_key(pid, key)
        if not ok:
            return {"ok": False, "message": msg, "default": self.provider}
        self._key_changed(pid)
        if pid == self.provider:  # ok = stored; whether it can answer is in provider.ok / message (docs 7b)
            r = self._after_access_change()
            return {"ok": True, "message": f"{msg} {r['message']}", "provider": self._provider_info(pid),
                    "default": self.provider, "access": r["access"]}
        if (switch or not self.access.ok) and self.provider_status(pid).ok:
            there, why = self.reach(pid, self.cfg)
            if there or not self.access.ok:
                self._set_default_provider(pid)
                msg += f" 默认改成了{accessmod.provider_for(pid, self.cfg).name}。"
            if not there:
                msg += f" 现在{why}"
        return {"ok": True, "message": msg, "provider": self._provider_info(pid), "default": self.provider,
                "access": self.access.as_dict()}

    def clear_provider_key(self, pid: str) -> dict:
        pid = normalize_provider(pid) or pid
        ok, msg = accessmod.clear_provider_key(pid)
        if not ok:
            return {"ok": False, "message": msg, "default": self.provider}
        self._key_changed(pid)
        if pid == self.provider:
            # The default lost its key: the first provider that can answer takes over, else the rules manager.
            fallback = next((q for q in accessmod.PROVIDER_ORDER
                             if q != pid and self.provider_status(q).ok and self.reach(q, self.cfg)[0]), None)
            if fallback:
                self._set_default_provider(fallback)
                msg += f" 默认改成了{accessmod.provider_for(fallback, self.cfg).name}。"
                return {"ok": True, "message": msg, "provider": self._provider_info(pid), "default": self.provider,
                        "access": self.access.as_dict()}
            r = self._after_access_change()
            return {"ok": True, "message": f"{msg} {r['message']}", "provider": self._provider_info(pid),
                    "default": self.provider, "access": r["access"]}
        return {"ok": True, "message": msg, "provider": self._provider_info(pid), "default": self.provider,
                "access": self.access.as_dict()}

    def test_provider(self, pid: str) -> dict:
        """Really talk to one provider once through Claude Code (starts a claude process, 5-40 s)."""
        pid = normalize_provider(pid) or pid
        if accessmod.known_provider(pid) and accessmod.provider_for(pid, self.cfg).via == "litellm" \
                and not self._own_route(self.provider_status(pid)):
            ok, msg = self.gateway.ensure(pid)
            if not ok:
                return {"ok": False, "message": msg, "seconds": 0.0, "provider": self._provider_info(pid)}
        r = accessmod.test_provider(pid, self.cfg.command, cfg=self.cfg)
        return {**r, "provider": self._provider_info(pid) if accessmod.known_provider(pid) else {"id": pid}}

    def switch_provider(self, pid: str, line_id: str = "", model: str = "") -> dict:
        """From the front end (the click is the approval) or the rules manager. line_id="" = the default plus
        every open line; a line id = that line only. model: optional target model on `pid`, validated and queued atomically."""
        key = normalize_provider(pid) or pid
        if not accessmod.known_provider(key):
            return {"ok": False, "message": f"厂商只能是 Claude、DeepSeek、Kimi、Gemini 或 GPT（OpenAI），不认识 {pid}", "default": self.provider}
        st = self.provider_status(key)
        if not st.ok:
            return {"ok": False, "message": st.message, "default": self.provider, "access": self.access.as_dict()}
        resolved_model = ""
        if model:
            models = self._provider_models(key)
            resolved_model = models.get(model, model)
            if resolved_model not in models.values():
                return {"ok": False, "message": f"{accessmod.provider_for(key, self.cfg).name}没有 {model} 这个模型", "default": self.provider}
        if not self._own_route(st):
            ok, why = self.reach(key, self.cfg)
            if not ok:
                return {"ok": False, "message": why, "default": self.provider, "access": self.access.as_dict()}
            try:
                self._ensure_gateway(key)  # a vendor behind the translation layer must prove the layer starts first
            except RuntimeError as e:
                return {"ok": False, "message": str(e), "default": self.provider, "access": self.access.as_dict()}
        if line_id:
            line = self.lines.get(line_id)
            if line is None or line.state in (DEAD, CLOSED):
                return {"ok": False, "message": "那条线不在了", "default": self.provider}
            if line.provider == key:
                if line.pending_provider:
                    line.pending_provider = None
                    line.pending_model = None
                if resolved_model:
                    return {**self.choose_model(line_id, resolved_model), "default": self.provider}
                return {"ok": True, "message": f"{line.name}现在就在{st.provider_name}上", "default": self.provider}
            line.pending_provider = key
            line.pending_model = resolved_model or None
            why = self._apply_pending(line, tell=False)  # an idle line changes right away; a busy one after its turn
            if why:
                return {"ok": False, "message": why, "default": self.provider, "access": self.access.as_dict()}
            shown = resolved_model or st.model
            pending = bool(line.pending_provider or line.pending_model)
            msg = f"{line.name}将在本轮结束后换到{st.provider_name}（{shown}）" if pending else f"{line.name}换到{st.provider_name}（{shown}）"
            return {"ok": True, "message": msg, "default": self.provider, "pending": pending,
                    "access": self.access.as_dict()}
        if key == self.provider:
            return {"ok": True, "message": f"默认现在就是{st.provider_name}", "default": self.provider,
                    "access": self.access.as_dict()}
        self._set_default_provider(key)
        return {"ok": True, "message": f"默认改成{st.provider_name}（{st.model}）；开着的线路这一轮结束后换过去。",
                "default": self.provider, "access": self.access.as_dict()}

    def choose_model(self, line_id: str, model: str) -> dict:
        """The window's model menu (the click is the approval): one of the vendor's own models, for this line only."""
        line = self.lines.get(line_id)
        if line is None or line.session is None or line.state in (DEAD, CLOSED):
            return {"ok": False, "message": "那条线不在了"}
        target_provider = line.pending_provider or line.provider
        p = accessmod.provider_for(target_provider, self.cfg)
        models = self._provider_models(target_provider)
        model = models.get(model, model)
        if model not in models.values():
            return {"ok": False, "message": f"{p.name}没有 {model} 这个模型"}
        if line.pending_provider or getattr(line.session, "model", "") != model:
            line.pending_model = model
            why = self._apply_pending(line, tell=False)  # an idle line changes right away; a busy one after its turn
            if why:
                return {"ok": False, "message": why}
        return {"ok": True, "message": f"{line.name}换到 {model}"}

    # ---------- how deep it thinks (depths.py) ----------

    def _depths(self, line: Line, provider: str = "", model: str = "") -> tuple[str, ...]:
        """What can be picked for this conversation (provider, model: if it had that one)."""
        here = provider in ("", line.provider)
        engine, model = line.engine if here else self._engine_for(provider), model or here and getattr(line.session, "model", "")
        provider = provider or line.provider
        return depths.levels(engine, provider, str(model or accessmod.provider_for(provider, self.cfg).model), self.cfg)

    def _effort(self, line: Line, provider: str = "", model: str = "") -> str:
        """The one it is to have, or would have there: what was picked for it, else what config.toml says."""
        engine = line.engine if provider in ("", line.provider) else self._engine_for(provider)
        usual = depths.configured(engine, provider or line.provider, self.cfg, manager=line.kind == MANAGER)
        some = self._depths(line, provider, model)
        return depths.nearest(line.store.meta()["effort"], some) or depths.nearest(usual, some) or usual

    def _depth_waits(self, line: Line) -> bool:
        """It was started with another one than it is to have: Claude Code hears of it only then."""
        told = getattr(line.session, "started_with", None)
        return told is not None and told != self._effort(line)

    def choose_depth(self, line_id: str, said: str) -> dict:
        """Deeper or less deep from now on, in this conversation: picked on the page, said, or by the model for the user. Nobody
        is asked: nothing is changed but the answers to come."""
        line = self.lines.get(line_id)
        if line is None or line.session is None or line.state in (DEAD, CLOSED):
            return {"ok": False, "message": "那条线不在了"}
        model = line.pending_model or ""  # (picked just before: it is for that one)
        some = self._depths(line, model=model)
        if line.kind == MANAGER or not some:
            return {"ok": False, "message": "总机的思考深浅不能调。" if line.kind == MANAGER else "这个模型的思考深浅不能调。"}
        now = self._effort(line, model=model)
        level = depths.meant(said, some, now)
        if not level:
            return {"ok": False, "message": f"思考只能选：{depths.named(some)}。"}
        least = "，这个模型不能不思考" if level != "off" and depths.meant(said, depths.ORDER, now) == "off" else ""
        line.store.set_meta(effort=level)
        if level == now == getattr(line.session, "effort", level) and not self._depth_waits(line):
            return {"ok": True, "message": f"思考已经是「{depths.NAMES[level]}」了{least}。"}
        line.session.effort = self._effort(line)
        why = self._apply_pending(line, tell=False)
        if why:
            return {"ok": False, "message": why}
        when = "" if not line.in_turn else {"claude": "，这一轮回答结束后生效", "codex": "，下一句起生效", "acp": "，下一句起生效"}.get(line.engine, "")
        self._emit_line(line)
        return {"ok": True, "message": f"思考改成「{depths.NAMES[level]}」{least}{when}。"}

    def _set_default_provider(self, pid: str) -> None:
        """New lines use it; open lines (the manager too) follow after their turns."""
        before = self.manager_brain()
        self.provider = pid
        self.cfg.provider = pid
        config_save("providers", "default", pid)
        for l in self.lines.values():
            if l.state in (DEAD, CLOSED) or l.provider == pid:
                continue
            if l.kind == MANAGER and before == "rules":
                continue  # _after_access_change replaces the rules manager with a real one on the new provider
            l.pending_provider = pid
        self._after_access_change(mark_lines=False)  # the lines that change are marked above, once
        for l in list(self.lines.values()):
            if l.pending_provider:
                self._apply_pending(l)

    def _switch_provider_spoken(self, line_id: str, text: str) -> dict:
        """The switch_provider tool: "切到 DeepSeek" said to a line changes that line, said to the manager changes
        the default and every project line. Always through the spoken gate (permissions: switch_provider)."""
        key = normalize_provider(text)
        if key is None:
            return {"ok": False, "message": "厂商只能是 Claude、DeepSeek、Kimi、Gemini 或 GPT（OpenAI）"}
        line = self.lines.get(line_id)
        if line is None or line.session is None:
            return {"ok": False, "message": "那条线不在了"}
        st = self.provider_status(key)
        if not st.ok:
            return {"ok": False, "message": f"{st.provider_name or key}现在用不了：{st.message}"}
        if not self._own_route(st):
            ok, why = self.reach(key, self.cfg)
            if not ok:
                return {"ok": False, "message": f"{st.provider_name}现在用不了：{why}"}
            try:
                self._ensure_gateway(key)
            except RuntimeError as e:
                return {"ok": False, "message": f"现在用不了：{e}"}
        if line.kind == MANAGER:
            targets = [l for l in self.lines.values() if l.kind != MANAGER and l.state not in (DEAD, CLOSED)]
            if key == self.provider and all(t.provider == key for t in targets):
                return {"ok": True, "message": f"现在默认就是{st.provider_name}"}
            ok, why = self.gate(line_id, "switch_provider", f"要把默认和所有项目线路换到{st.provider_name}（{st.model}）吗？")
            if not ok:
                return {"ok": False, "message": why}
            self._set_default_provider(key)
            return {"ok": True, "message": f"用户同意了。默认改成{st.provider_name}，开着的线路这一轮结束后换过去（总机自己也会）。"}
        if line.provider == key:
            return {"ok": True, "message": f"这条线现在就在{st.provider_name}上"}
        ok, why = self.gate(line_id, "switch_provider", f"要把这条线换到{st.provider_name}（{st.model}）吗？")
        if not ok:
            return {"ok": False, "message": why}
        line.pending_provider = key
        return {"ok": True, "message": f"用户同意了。这一轮结束后换到{st.provider_name}，对话尽量保留（接不上就重新开始）。"}

    def _ensure_scratch(self) -> Line:
        line = self.lines.get(SCRATCH)
        if line is None or line.state in (DEAD, CLOSED):
            line = self.open_line(SCRATCH, "杂项", str(paths.SCRATCH_DIR), SCRATCH)
        return line

    # ---------- modern workbench direct chat management (create / list / select / rename / delete) ----------

    def _context_snapshot(self, line: Line | None, meta: dict | None = None, store: session_store.SessionStore | None = None) -> dict:
        """Normalized context occupancy snapshot for a line (open or closed), honoring per-chat auto_compact settings."""
        st = line.store if line is not None else store
        raw = dict(line.context) if (line is not None and line.context) else (
            st.context_info() if st is not None else (dict((meta or {}).get("context") or {}) if isinstance((meta or {}).get("context"), dict) else {}))
        provider = line.provider if line is not None else str((meta or {}).get("provider") or self.provider)
        model = (str(getattr(line.session, "model", "") or "") if line is not None else "") or str((meta or {}).get("model") or "")
        engine = (line.engine if line is not None else "") or str(raw.get("engine") or self._engine_for(provider))
        limit = int(raw.get("limit") or 0) or native_context.context_window(provider, model, self.cfg)
        used = int(raw.get("used") or 0)
        estimated = bool(raw.get("estimated", False))
        source = str(raw.get("source") or "")
        auto_override = st.auto_compact if st is not None else None
        if engine == "acp":
            warn_at = int(getattr(self.cfg, "warn_compact_acp", native_context.ACP_WARN_TOKENS) or 0)
            cfg_auto = int(getattr(self.cfg, "auto_compact_acp", native_context.ACP_AUTO_TOKENS) or 0)
            auto_on = (cfg_auto > 0) if auto_override is None else bool(auto_override)
            auto_at = (cfg_auto or native_context.ACP_AUTO_TOKENS) if auto_on else 0
        elif engine == "native":
            base_auto = native_context.auto_compact_limit(provider, model, self.cfg, window=limit)
            auto_on = True if auto_override is None else bool(auto_override)
            warn_at = int(base_auto * 0.85)
            auto_at = base_auto if auto_on else int(limit * 0.95)
        else:
            warn_at, auto_at = int(limit * 0.70), 0
            auto_on = True if auto_override is None else bool(auto_override)
        compacted = len(st.compactions()) if st is not None else int(raw.get("compacted") or 0)
        snap = native_context.context_payload(
            used, limit, estimated=estimated, warn_at=warn_at, auto_at=auto_at,
            auto_on=auto_on, compacted=compacted, source=source, engine=engine,
        )
        snap["compacting"] = bool(line.compacting) if line is not None else False
        return snap

    def _chat_record(self, line: Line | None, meta: dict | None = None) -> dict:
        m = meta or (line.store.meta() if line is not None else {})
        lid = line.id if line is not None else str(m.get("line_id") or "")
        title = str(m.get("title") or "") or (line.name if line is not None else "")
        if lid == MANAGER:
            title = "总机"
        elif lid == SCRATCH and title in ("", session_store.UNTITLED):
            title = "杂项"
        task = self.tasks.table.of_chat(lid)
        with self.lock:
            open_sub_chats = sum(1 for o in self.lines.values() if o.parent == lid and o.state not in (DEAD, CLOSED))
        native_subs = len(line.native_subagents) if line is not None else 0
        return {
            "line": lid,
            "title": title or session_store.UNTITLED,
            "cwd": (line.cwd if line is not None else str(m.get("cwd") or "")),
            "provider": (line.provider if line is not None else str(m.get("provider") or self.provider)),
            "engine": (line.engine if line is not None else ""),
            "model": (str(getattr(line.session, "model", "") or "") if line is not None else str(m.get("model") or "")),
            **(self._depth_record(line) if line is not None and line.session is not None and line.kind != MANAGER else {}),
            "state": (line.state if line is not None else CLOSED),
            "unread": (len(line.unread()) if line is not None else 0) + (task is not None and task.unseen),
            "active": lid == self.active_id,
            "planning": line is not None and line.store.plan == "on",
            "bypass": self._bypass(lid),
            "parent": (line.parent if line is not None else str(m.get("parent") or "")),
            "forked_from": str(m.get("forked_from") or ""),
            "activity": (line.activity if line is not None and line.in_turn else ""),
            "subagents": native_subs + open_sub_chats,
            "sub_chats": open_sub_chats,
            "context": self._context_snapshot(line, m) if lid != MANAGER else {},
            "task": task.id if task is not None else "",
            "kind": (line.kind if line is not None else ("manager" if lid == MANAGER else "chat")),
            "created_at": float(m.get("created_at") or m.get("updated_at") or 0),
            "updated_at": float(m.get("updated_at") or 0),
            "turn_count": int(m.get("turn_count") or (len(line.store.turns) if line is not None else 0)),
        }

    def _depth_record(self, line: Line) -> dict:
        """effort: how deep it thinks ("": as the vendor has it); efforts: what can be picked, [[level, name], ...]."""
        some = self._depths(line)
        return {"effort": self._effort(line), "efforts": [[k, depths.NAMES[k]] for k in some]}

    def list_chats(self) -> dict:
        """All conversations (persisted sessions + currently open lines), ordered by recent activity."""
        by_id: dict[str, dict] = {}
        for m in session_store.list_all_sessions():
            lid = str(m.get("line_id") or "")
            if not lid or lid == MANAGER:
                continue
            by_id[lid] = self._chat_record(self.lines.get(lid), m)
        with self.lock:
            open_lines = list(self.lines.values())
        for ln in open_lines:
            if ln.kind == MANAGER or ln.state == CLOSED:
                continue
            if ln.id not in by_id:
                by_id[ln.id] = self._chat_record(ln)
            else:
                by_id[ln.id].update(self._chat_record(ln, ln.store.meta()))
        chats = sorted(by_id.values(), key=lambda c: -c.get("updated_at", 0))
        return {"ok": True, "active": self.active_id, "chats": chats}

    MAX_SUB_CHATS = 3

    def _title_of(self, line_id: str) -> str:
        if not line_id:
            return ""
        if line_id in self.lines:
            return self.lines[line_id].name
        for m in session_store.list_all_sessions():
            if m.get("line_id") == line_id:
                return str(m.get("title") or line_id)
        return line_id

    def background_summary(self) -> dict:
        """Live snapshot of all running background chats, deployed subagents (sub-sessions + engine-native), and shell jobs."""
        now = self.now()
        running_chats: list[dict] = []
        subagents: list[dict] = []
        with self.lock:
            open_lines = [l for l in self.lines.values() if l.kind != MANAGER and l.state != CLOSED]
        for l in open_lines:
            model = str(getattr(l.session, "model", "") or l.store.meta().get("model") or "")
            elapsed = int(max(0, now - l.busy_since)) if l.busy_since is not None and l.in_turn else 0
            parent_title = self._title_of(l.parent) if l.parent else ""
            native_subs = l.native_subagents
            if l.in_turn or l.state == WAITING:
                running_chats.append({
                    "line": l.id, "title": l.name, "state": l.state, "active": l.id == self.active_id,
                    "parent": l.parent, "parent_title": parent_title, "is_sub": bool(l.parent),
                    "provider": l.provider, "model": model, "activity": l.activity,
                    "elapsed": elapsed, "subagents": len(native_subs),
                })
            if l.parent and l.state != DEAD:
                subagents.append({
                    "kind": "sub_chat", "id": l.id, "line": l.id, "title": l.name,
                    "parent": l.parent, "parent_title": parent_title,
                    "state": WORKING if l.in_turn else l.state, "busy": l.in_turn,
                    "activity": l.activity if l.in_turn else "空闲待命",
                    "waiting_parent": bool(l.parent_wait is not None),
                    "queued": len(l.sub_queue),
                    "provider": l.provider, "model": model, "elapsed": elapsed,
                })
            for sa in native_subs:
                subagents.append({
                    "kind": "native", "id": str(sa.get("id") or ""), "line": l.id,
                    "title": str(sa.get("detail") or sa.get("name") or "子智能体")[:60],
                    "parent": l.id, "parent_title": l.name,
                    "state": WORKING, "busy": True,
                    "activity": str(sa.get("detail") or sa.get("name") or "执行中")[:80],
                    "provider": l.provider, "model": model,
                    "elapsed": int(max(0, now - float(sa.get("at") or now))),
                })
        running_jobs = []
        for j in self.jobs.running():
            started = getattr(j, "started", 0)
            elapsed = int(max(0, time.time() - started)) if isinstance(started, (int, float)) and started > 0 else 0
            running_jobs.append({
                "id": j.id, "line": j.line, "line_name": self._title_of(j.line) if j.line else "",
                "note": j.note or str(getattr(j, "command", "") or "")[:60],
                "elapsed": elapsed,
            })
        subagents.sort(key=lambda s: (str(s.get("parent_title") or s.get("parent") or ""), 0 if s.get("kind") == "sub_chat" else 1, str(s.get("id") or "")))
        running_chats.sort(key=lambda c: str(c.get("line") or ""))
        active_subs = sum(1 for s in subagents if s.get("busy") or s.get("state") in (WORKING, WAITING, STARTING))
        return {
            "ok": True,
            "running_chats": running_chats,
            "subagents": subagents,
            "active_subagents": active_subs,
            "total_subagents": len(subagents),
            "jobs": running_jobs,
        }

    def _emit_background(self, force: bool = False) -> None:
        bg = self.background_summary()
        sig = (
            tuple((c["line"], c["state"], c["active"], c["activity"], c["subagents"]) for c in bg["running_chats"]),
            tuple((s["kind"], s["id"], s["state"], s["busy"], s["activity"], s.get("waiting_parent"), s.get("queued")) for s in bg["subagents"]),
            tuple((j["id"], j["note"]) for j in bg["jobs"]),
        )
        if not force and sig == self._last_bg_sig:
            return
        self._last_bg_sig = sig
        self.emit("background", bg)

    def spawn_sub_chat(self, parent_id: str, task: str, title: str = "", folder: str = "",
                       provider: str = "", model: str = "", inherit_context: bool = False,
                       auto_wake: bool = True) -> dict:
        """Spawn a background child conversation owned by `parent_id` without switching foreground."""
        parent = self.lines.get(parent_id)
        if parent is None or parent.kind == MANAGER or parent.state in (DEAD, CLOSED):
            return {"ok": False, "message": "总机或已关闭的会话不能开子会话。"}
        if parent.parent:
            return {"ok": False, "message": "子会话不能再继续开子会话，请直接在当前子会话完成任务。"}
        clean_task = str(task or "").strip()
        if not clean_task:
            return {"ok": False, "message": "请提供交给子会话的具体任务（task）。"}
        if inherit_context:
            handoff = parent.store.export_handoff_context(max_turns=16, max_chars=6000)
            if handoff:
                clean_task = (f"父会话「{parent.name}」的近期上下文（仅供参考）：\n{handoff}\n\n"
                              f"现在执行下面的任务：\n{clean_task}")
        with self.lock:
            open_subs = [l for l in self.lines.values() if l.parent == parent_id and l.state not in (DEAD, CLOSED)]
        if len(open_subs) >= self.MAX_SUB_CHATS:
            return {"ok": False, "message": f"当前会话最多同时开 {self.MAX_SUB_CHATS} 个活跃子会话，请先用 sub_chat_stop(id, close=True) 释放已完成的子会话。"}
        target_cwd = parent.cwd
        if folder and folder.strip():
            cand = os.path.abspath(os.path.expanduser(folder.strip()))
            if not os.path.isdir(cand):
                return {"ok": False, "message": f"没有这个文件夹：{folder}"}
            target_cwd = cand
        prov = parent.provider
        if provider and provider.strip():
            key = normalize_provider(provider) or provider.strip().lower()
            if not accessmod.known_provider(key):
                return {"ok": False, "message": f"不认识厂商 {provider}。"}
            st = self.provider_status(key)
            if not st.ok:
                return {"ok": False, "message": st.message}
            if not self._own_route(st):
                ok, why = self.reach(key, self.cfg)
                if not ok:
                    return {"ok": False, "message": why}
            prov = key
        resolved_model = ""
        if model and model.strip():
            models = self._provider_models(prov)
            resolved_model = models.get(model.strip(), model.strip())
            if resolved_model not in models.values():
                return {"ok": False, "message": f"{accessmod.provider_for(prov, self.cfg).name}没有 {model} 这个模型。"}
        elif prov == parent.provider:
            resolved_model = str(parent.store.meta().get("model") or getattr(parent.session, "model", "") or "")
            if resolved_model and resolved_model not in self._provider_models(prov).values():
                resolved_model = ""
        clean_title = " ".join((title or "").split())[:40] or session_store.title_from(clean_task) or "子会话"
        lid = "chat-" + uuid.uuid4().hex[:8]
        session_store.SessionStore(lid).set_meta(title=clean_title, cwd=target_cwd, provider=prov, model=resolved_model, parent=parent_id, auto_wake=bool(auto_wake))
        with self.lock:
            self._make_room(keep={parent_id, self.active_id})
        line = self.open_line(lid, clean_title, target_cwd, "project", provider=prov)
        line.parent = parent_id
        if line.state == DEAD:
            why = self._start_failure(line)
            self.lines.pop(lid, None)
            line.store.delete_file()
            return {"ok": False, "message": why}
        line.pending_task = clean_task
        line.last_said = clean_task
        line.busy_since = line.now()
        self._emit_line(line)
        self._emit_background(force=True)

        def _kick():
            try:
                if line.state in (DEAD, CLOSED) or self.lines.get(lid) is not line:
                    return
                r = self.say(lid, clean_task)
                if not r.get("ok") and line.state not in (DEAD, CLOSED) and self.lines.get(lid) is line:
                    line.post("error", str(r.get("message") or "启动任务失败"))
            except Exception as e:
                log.warning("[%s] sub-chat initial say failed: %s", lid, e)
                if line.state not in (DEAD, CLOSED) and self.lines.get(lid) is line:
                    line.post("error", str(e))
            finally:
                line.pending_task = ""
                if self.lines.get(lid) is line:
                    self._emit_line(line)
                self._emit_background()

        threading.Thread(target=_kick, daemon=True, name=f"sub-start-{lid}").start()
        return {"ok": True, "line": lid, "title": clean_title,
                "message": f"子会话「{clean_title}」（{lid}）已在后台启动并开始执行。你可以继续当前工作或并发再开子会话，用 sub_chat_status(id=\"{lid}\") 查进度或等结果。"}

    def _sub_belongs(self, parent_id: str, sub_id: str) -> tuple[Line | None, session_store.SessionStore | None, str]:
        sid = str(sub_id or "").strip()
        if not sid:
            return None, None, "缺少子会话 id。"
        ln = self.lines.get(sid)
        if ln is not None:
            if ln.parent != parent_id:
                return None, None, f"子会话 {sid} 不属于当前对话。"
            return ln, ln.store, ""
        if not session_store.session_file(sid).exists():
            return None, None, f"找不到子会话 {sid}。"
        st = session_store.SessionStore(sid)
        if str(st.meta().get("parent") or "") != parent_id:
            return None, None, f"子会话 {sid} 不属于当前对话。"
        return None, st, ""

    def sub_chat_status(self, parent_id: str, sub_id: str = "", wait_seconds: int = 0, wait_mode: str = "any") -> dict:
        """Inspect one sub-session (optionally waiting up to 60s) or list all sub-sessions of `parent_id`."""
        sid = str(sub_id or "").strip()
        wait = max(0, min(60, int(wait_seconds or 0)))
        mode = "all" if str(wait_mode or "any").strip().lower() == "all" else "any"

        def _unread_for(target: str, consume: bool = False) -> list[dict]:
            parent_line = self.lines.get(parent_id)
            if parent_line is None or not parent_line.sub_inbox:
                return []
            items = [m for m in parent_line.sub_inbox if str(m.get("from") or "") == target and not m.get("read")]
            if consume:
                for m in items:
                    m["read"] = True
            return items

        if not sid:
            if wait:
                with self.lock:
                    running0 = [l.id for l in self.lines.values() if l.parent == parent_id and l.state != CLOSED and l.in_turn]
                if running0:
                    deadline = time.monotonic() + wait
                    while time.monotonic() < deadline and not self.stopping:
                        with self.lock:
                            live_subs = [l for l in self.lines.values() if l.parent == parent_id and l.state != CLOSED]
                            cur = [l.id for l in live_subs if l.in_turn]
                            any_waiting = any(l.parent_wait is not None for l in live_subs)
                        if any_waiting:
                            break
                        if mode == "all":
                            if not cur:
                                break
                        elif any(i not in cur for i in running0):
                            break
                        time.sleep(0.1)
            rows = []
            seen = set()
            with self.lock:
                live = [l for l in self.lines.values() if l.parent == parent_id and l.state != CLOSED]
            for l in live:
                seen.add(l.id)
                last_reply = l.reply if l.in_turn else (str((l.store.turns[-1] if l.store.turns else {}).get("assistant") or ""))
                unread = _unread_for(l.id)
                rows.append({"id": l.id, "title": l.name, "state": WORKING if l.in_turn else l.state, "busy": l.in_turn,
                             "activity": l.activity if l.in_turn else "", "waiting_parent": bool(l.parent_wait is not None),
                             "queued": len(l.sub_queue), "provider": l.provider,
                             "model": str(getattr(l.session, "model", "") or l.store.meta().get("model") or ""),
                             "turns": len(l.store.turns), "summary": last_reply[:240], "unread": len(unread)})
            for m in session_store.list_all_sessions():
                lid = str(m.get("line_id") or "")
                if lid and lid not in seen and str(m.get("parent") or "") == parent_id:
                    rows.append({"id": lid, "title": str(m.get("title") or lid), "state": CLOSED, "busy": False,
                                 "activity": "", "waiting_parent": False, "queued": 0,
                                 "provider": str(m.get("provider") or ""), "model": "",
                                 "turns": int(m.get("turn_count") or 0), "summary": "", "unread": len(_unread_for(lid))})
            if not rows:
                return {"ok": True, "sub_chats": [], "message": "当前对话还没有开过子会话。"}
            lines = [f"- {r['id']}「{r['title']}」[{r['state']}]" + (f"（{r['activity']}）" if r["activity"] else "")
                     + ("（等待你回复）" if r.get("waiting_parent") else "")
                     + (f"（{r['unread']} 条未读汇报）" if r["unread"] else "")
                     + (f"：{r['summary'][:120]}" if r["summary"] else "") for r in rows]
            return {"ok": True, "sub_chats": rows, "message": f"当前对话共有 {len(rows)} 个子会话：\n" + "\n".join(lines)}

        ln, st, err = self._sub_belongs(parent_id, sid)
        if err:
            return {"ok": False, "message": err}
        if wait and ln is not None and ln.in_turn and ln.parent_wait is None:
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline and not self.stopping:
                cur = self.lines.get(sid)
                if cur is None or not cur.in_turn or cur.parent_wait is not None:
                    ln = cur
                    break
                time.sleep(0.1)
        if ln is not None:
            busy = ln.in_turn
            state = WORKING if busy else ln.state
            reply = ln.reply if busy else str((ln.store.turns[-1] if ln.store.turns else {}).get("assistant") or "")
            activity = ln.activity if busy else ""
            title = ln.name
            turns = len(ln.store.turns)
        else:
            busy, state, activity = False, CLOSED, ""
            title = str(st.meta().get("title") or sid)
            turns = len(st.turns)
            reply = str((st.turns[-1] if st.turns else {}).get("assistant") or "")
        unread = _unread_for(sid, consume=True)
        clipped = reply[:6000] + ("…（已截断）" if len(reply) > 6000 else "")
        head = f"子会话「{title}」（{sid}）状态：{state}" + (f"（正在：{activity}）" if activity else "") + f"，共 {turns} 轮。"
        parts = [head]
        if ln is not None and ln.parent_wait is not None:
            q = str(ln.parent_wait.get("question") or "").strip()
            parts.append(f"【等待你回复】子会话正在等待决策（请用 sub_chat_send(id=\"{sid}\", message=...) 立刻回复）：{q}")
        if unread:
            items = "\n".join(f"- [{m.get('kind') or '汇报'}] {m.get('text') or ''}" for m in unread)
            parts.append(f"子会话未读汇报（{len(unread)} 条）：\n{items}")
        parts.append(f"最新输出：\n{clipped}" if clipped else "暂无输出。")
        msg = "\n\n".join(parts)
        return {"ok": True, "id": sid, "title": title, "state": state, "busy": busy, "activity": activity,
                "waiting_parent": bool(ln is not None and ln.parent_wait is not None),
                "queued": len(ln.sub_queue) if ln is not None else 0,
                "reply": clipped, "unread": unread, "message": msg}

    def sub_chat_send(self, parent_id: str, sub_id: str, message: str, interrupt: bool = False) -> dict:
        """Send a follow-up message to an owned sub-session without changing foreground."""
        text = str(message or "").strip()
        if not text:
            return {"ok": False, "message": "发送给子会话的内容不能为空。"}
        ln, st, err = self._sub_belongs(parent_id, sub_id)
        if err:
            return {"ok": False, "message": err}
        # the child is waiting inline for the parent's reply (sub_chat_report need_reply=True): deliver it now
        if ln is not None and ln.parent_wait is not None:
            slot = ln.parent_wait
            slot["reply"] = text
            slot["event"].set()
            parent_line = self.lines.get(parent_id)
            if parent_line is not None and parent_line.sub_inbox:
                for m in parent_line.sub_inbox:
                    if str(m.get("from") or "") == sub_id and m.get("need_reply"):
                        m["read"] = True
            self._emit_line(ln)
            self._emit_background(force=True)
            return {"ok": True, "line": sub_id, "message": f"已回复子会话「{ln.name}」（{sub_id}）的求助。"}
        if ln is not None and ln.in_turn:
            if interrupt:
                ln.sub_queue.clear()
                ln.sub_queue.append(text)
                ln.interrupt()
                self._cancel_pending(sub_id)
            else:
                ln.sub_queue.append(text)
            self._emit_line(ln)
            self._emit_background(force=True)
            return {"ok": True, "line": sub_id, "queued": True,
                    "message": (f"已打断子会话「{ln.name}」（{sub_id}）的当前轮次，新指令将在本轮结束后执行。"
                                if interrupt else
                                f"子会话「{ln.name}」（{sub_id}）正在执行上一轮，已把新指令排入队列（当前排队 {len(ln.sub_queue)} 条），本轮结束后自动执行。")}
        if ln is None or ln.state in (DEAD, CLOSED):
            meta = st.meta()
            prov = str(meta.get("provider") or self.provider)
            cwd = str(meta.get("cwd") or self.cfg.working_directory or "~")
            with self.lock:
                self._make_room(keep={parent_id, self.active_id})
            ln = self.open_line(sub_id, str(meta.get("title") or "子会话"), cwd, "project", provider=prov)
            ln.parent = parent_id
            if ln.state == DEAD:
                return {"ok": False, "message": self._start_failure(ln)}
        ln.pending_task = text
        ln.last_said = text
        if not ln.busy_since:
            ln.busy_since = ln.now()
        self._emit_line(ln)
        self._emit_background(force=True)

        def _send():
            try:
                if ln.state in (DEAD, CLOSED) or self.lines.get(sub_id) is not ln:
                    return
                r = self.say(sub_id, text)
                if not r.get("ok") and ln.state not in (DEAD, CLOSED) and self.lines.get(sub_id) is ln:
                    ln.post("error", str(r.get("message") or "发送失败"))
            except Exception as e:
                log.warning("[%s] sub-chat send failed: %s", sub_id, e)
                if ln.state not in (DEAD, CLOSED) and self.lines.get(sub_id) is ln:
                    ln.post("error", str(e))
            finally:
                ln.pending_task = ""
                if self.lines.get(sub_id) is ln:
                    self._emit_line(ln)
                self._emit_background()

        threading.Thread(target=_send, daemon=True, name=f"sub-send-{sub_id}").start()
        return {"ok": True, "line": sub_id, "message": f"已向子会话「{ln.name}」（{sub_id}）发送新指令，正在后台执行。"}

    def _dispatch_queued_sub(self, line: Line, text: str) -> None:
        """Run the next queued follow-up once the child's previous turn has fully settled."""
        lid = line.id
        line.pending_task = text
        line.last_said = text
        if not line.busy_since:
            line.busy_since = line.now()
        self._emit_line(line)
        self._emit_background()

        def _send():
            try:
                if line.state in (DEAD, CLOSED) or self.lines.get(lid) is not line:
                    return
                deadline = time.monotonic() + 10
                # Wait only for the prior engine turn to finish (NOT line.in_turn, which checks pending_task).
                while (line.state == WORKING or bool(getattr(line.session, "turn_active", False))) \
                        and time.monotonic() < deadline and self.lines.get(lid) is line:
                    time.sleep(0.05)
                r = self.say(lid, text)
                if not r.get("ok") and line.state not in (DEAD, CLOSED) and self.lines.get(lid) is line:
                    line.post("error", str(r.get("message") or "发送失败"))
            except Exception as e:
                log.warning("[%s] queued sub send failed: %s", lid, e)
                if line.state not in (DEAD, CLOSED) and self.lines.get(lid) is line:
                    line.post("error", str(e))
            finally:
                line.pending_task = ""
                if self.lines.get(lid) is line:
                    self._emit_line(line)
                self._emit_background()

        threading.Thread(target=_send, daemon=True, name=f"sub-queue-{lid}").start()

    def sub_chat_stop(self, parent_id: str, sub_id: str, close: bool = False) -> dict:
        """Interrupt (and optionally close to free memory) an owned sub-session."""
        ln, _, err = self._sub_belongs(parent_id, sub_id)
        if err:
            return {"ok": False, "message": err}
        if ln is None or ln.state == CLOSED:
            return {"ok": True, "message": f"子会话 {sub_id} 已经关闭。"}
        ln.pending_task = ""
        ln.sub_queue.clear()  # stop means stop: drop any queued follow-ups too
        ln.interrupt()
        self._cancel_pending(sub_id)
        if close:
            with self.lock:
                self._close_line(ln, "父会话关闭了子会话")
                self.lines.pop(sub_id, None)
            self._emit_background(force=True)
            return {"ok": True, "message": f"子会话「{ln.name}」（{sub_id}）已停止并释放进程（历史记录仍保留）。"}
        self._emit_line(ln)
        self._emit_background(force=True)
        return {"ok": True, "message": f"已打断子会话「{ln.name}」（{sub_id}）。"}

    def fork_chat(self, parent_id: str, turn: str = "", title: str = "", activate: bool = True) -> dict:
        """Fork a conversation (all turns, or up through `turn`) into a brand-new branch conversation."""
        parent = self.lines.get(parent_id)
        if parent is not None:
            src_store = parent.store
            parent_name = parent.name
            fallback_cwd = parent.cwd or "~"
            fallback_prov = parent.provider
        elif session_store.session_file(parent_id).exists():
            src_store = session_store.SessionStore(parent_id)
            pmeta = src_store.meta()
            parent_name = str(pmeta.get("title") or parent_id)
            fallback_cwd = str(pmeta.get("cwd") or self.cfg.working_directory or "~")
            fallback_prov = str(pmeta.get("provider") or self.provider)
        else:
            return {"ok": False, "message": "找不到要分叉的对话。"}
        lid = "chat-" + uuid.uuid4().hex[:8]
        try:
            new_store, forked_at = src_store.fork_to(lid, turn_id=str(turn or "").strip(), title=title)
        except ValueError as e:
            return {"ok": False, "message": str(e)}
        meta = new_store.meta()
        clean_title = str(meta.get("title") or "分支")
        cwd = str(meta.get("cwd") or fallback_cwd or "~")
        with self.lock:
            self._make_room(keep={parent_id, self.active_id})
        line = self.open_line(lid, clean_title, cwd, "project", provider=str(meta.get("provider") or fallback_prov))
        if line.state == DEAD:
            why = self._start_failure(line)
            self.lines.pop(lid, None)
            line.store.delete_file()
            return {"ok": False, "message": why}
        line.parent = ""  # a fork is an ordinary conversation, not a sub-session
        if activate:
            self.switch(lid)
        self._emit_background(force=True)
        active = self.active_id
        return {"ok": True, "line": lid, "title": clean_title, "forked_at": forked_at, "active": active,
                "message": f"已从「{parent_name}」分叉出新对话「{clean_title}」（{lid}）。"
                           + ("已切换过去。" if activate and active == lid else "可在对话列表里找到。")}

    def parent_context(self, sub_id: str) -> dict:
        """Read-only: the parent conversation's title, cwd and recent context, for a sub-session."""
        line = self.lines.get(sub_id)
        if line is None or not line.parent:
            return {"ok": False, "message": "只有子会话能读取父会话的上下文。"}
        parent = self.lines.get(line.parent)
        st = parent.store if parent is not None else session_store.SessionStore(line.parent)
        meta = st.meta()
        handoff = st.export_handoff_context(max_turns=16, max_chars=8000)
        msg = f"父会话「{meta.get('title') or line.parent}」工作目录：{meta.get('cwd') or '（未设）'}"
        return {"ok": True, "title": str(meta.get("title") or ""), "cwd": str(meta.get("cwd") or ""), "context": handoff,
                "message": msg + (("\n\n父会话近期上下文：\n" + handoff) if handoff else "")}

    def _wake_parent(self, parent: Line, entry: dict) -> None:
        """Queue a child completion/help notice and wake an idle parent once (busy parent flushes on done)."""
        with self.lock:
            parent.pending_wakes.append(entry)
            parent.pending_wakes = parent.pending_wakes[-20:]
        self._flush_parent_wakes(parent)

    def _flush_parent_wakes(self, parent: Line, *, after_done: bool = False) -> None:
        """If `parent` is idle and under the auto-wake cap, send one consolidated wake turn for pending child notices."""
        with self.lock:
            if not parent.pending_wakes or parent.state in (DEAD, CLOSED) or self.lines.get(parent.id) is not parent:
                return
            busy = (parent.state in (WORKING, WAITING) or bool(parent._waiting) or bool(parent.pending_task)) if after_done else (parent.in_turn or parent.state in (WORKING, WAITING))
            if busy or parent._waking:
                parent.wake_pending = True
                return
            if parent.auto_wake_streak >= 3:  # loop breaker: no more than 3 consecutive unassisted wakes
                parent.wake_pending = True
                return
            parent._waking = True
            parent.wake_pending = False
            parent.auto_wake_streak += 1
            entries = list(parent.pending_wakes)
            parent.pending_wakes.clear()
        if len(entries) == 1:
            e = entries[0]
            tail = " 请用 sub_chat_send 及时回复。" if e.get("need_reply") else " 需要完整结果可调 sub_chat_status。"
            wake_msg = f"（子会话「{e.get('name') or e.get('from')}」({e.get('from')}) {e.get('kind') or '发来消息'}：{(e.get('text') or '')[:600]}。{tail}）"
        else:
            lines = [f"- 子会话「{e.get('name') or e.get('from')}」({e.get('from')}) {e.get('kind') or '发来消息'}：{(e.get('text') or '')[:300]}"
                     + ("（需要你用 sub_chat_send 回复）" if e.get("need_reply") else "")
                     for e in entries]
            wake_msg = "（以下子会话有新进展/完成回报，请酌情汇总或回复：\n" + "\n".join(lines) + "\n）"
        self._emit_line(parent)

        def _kick():
            try:
                if parent.state in (DEAD, CLOSED) or self.lines.get(parent.id) is not parent:
                    return
                r = self.say(parent.id, wake_msg, by_task="sub-chat-wake")
                if not r.get("ok") and parent.state not in (DEAD, CLOSED):
                    with self.lock:
                        parent.pending_wakes = entries + parent.pending_wakes
                        parent.wake_pending = True
            except Exception as e:
                log.warning("[%s] auto-wake failed: %s", parent.id, e)
                with self.lock:
                    parent.pending_wakes = entries + parent.pending_wakes
                    parent.wake_pending = True
            finally:
                with self.lock:
                    parent._waking = False
                self._emit_line(parent)
                self._emit_background()

        threading.Thread(target=_kick, daemon=True, name=f"wake-{parent.id}").start()

    def sub_chat_report(self, sub_id: str, message: str, need_reply: bool = False, wait_seconds: int = 0) -> dict:
        """A sub-session reports progress or asks its parent for a decision, optionally waiting inline for the reply."""
        line = self.lines.get(sub_id)
        if line is None or not line.parent:
            return {"ok": False, "message": "只有子会话能向父会话汇报。"}
        text = str(message or "").strip()
        if not text:
            return {"ok": False, "message": "汇报内容不能为空。"}
        parent = self.lines.get(line.parent)
        entry = {"ts": time.time(), "from": sub_id, "name": line.name, "text": text[:2000],
                 "kind": "请求你的回复" if need_reply else "发来进展", "need_reply": bool(need_reply), "read": False}
        wait = max(0, min(60, int(wait_seconds or 0))) if need_reply else 0
        slot = {"question": text[:200], "reply": "", "event": threading.Event(), "cancelled": False} if wait > 0 else None
        if slot is not None:
            # Set parent_wait BEFORE waking parent so an immediate sub_chat_send never misses the wait slot.
            line.parent_wait = slot
            self._emit_line(line)
            self._emit_background(force=True)
        try:
            if parent is not None and parent.state not in (DEAD, CLOSED):
                parent.sub_inbox.append(entry)
                parent.sub_inbox = parent.sub_inbox[-50:]
                if need_reply:
                    self._wake_parent(parent, entry)
            elif parent is None:
                log.info("[%s] report to closed parent %s", sub_id, line.parent)
            if slot is not None:
                slot["event"].wait(wait)
                if slot["reply"]:
                    return {"ok": True, "reply": slot["reply"], "message": f"父会话回复：{slot['reply'][:400]}"}
                if slot["cancelled"]:
                    return {"ok": False, "message": "等待父会话回复被打断。"}
                return {"ok": True, "reply": "", "message": "父会话暂时没有回复；可稍后再试，或先继续做别的。"}
        finally:
            if slot is not None:
                line.parent_wait = None
                self._emit_line(line)
                self._emit_background(force=True)
        return {"ok": True, "message": "已把汇报发给父会话。" + ("（已请求父会话回复）" if need_reply else "")}

    def close_chat_line(self, line_id: str) -> dict:
        """Close a non-active open line's backend process to free memory while keeping its persisted history."""
        lid = str(line_id or "").strip()
        if not lid or lid == MANAGER:
            return {"ok": False, "message": "不能关闭总机"}
        if lid == self.active_id:
            return {"ok": False, "message": "当前正在看的对话不能直接释放，请先切换到别的对话"}
        line = self.lines.get(lid)
        if line is None or line.state == CLOSED:
            return {"ok": True, "message": "已经关闭"}
        line.pending_task = ""
        line.interrupt()
        self._cancel_pending(lid)
        with self.lock:
            self._close_line(line, "用户在后台面板释放了进程")
            self.lines.pop(lid, None)
        self._emit_background(force=True)
        return {"ok": True, "message": f"已释放「{line.name}」的后台进程"}

    def create_chat(self, title: str = "", cwd: str = "", provider: str = "") -> dict:
        """Create and immediately activate a brand-new conversation (no manager detour)."""
        clean_title = " ".join((title or "").split())[:40] or session_store.UNTITLED
        target_cwd = os.path.abspath(os.path.expanduser(cwd.strip() or self.cfg.working_directory or "~"))
        prov = normalize_provider(provider) or (provider.strip().lower() if provider.strip() else self.provider)
        if not accessmod.known_provider(prov):
            prov = self.provider
        lid = "chat-" + uuid.uuid4().hex[:8]
        with self.lock:
            self._make_room()
        line = self.open_line(lid, clean_title, target_cwd, "project", provider=prov)
        line.store.set_meta(title=clean_title, cwd=target_cwd, provider=prov)
        if line.state == DEAD:
            why = self._start_failure(line)
            self.lines.pop(lid, None)
            line.store.delete_file()
            return {"ok": False, "message": why}
        self.switch(lid)
        return {"ok": True, "line": lid, "chat": self._chat_record(line), "turns": list(line.store.turns)}

    @staticmethod
    def _start_failure(line: Line) -> str:
        return f"{line.name}起不来：{getattr(line, 'start_error', '') or '原因见日志'}"

    def chat_history(self, line_id: str, earlier: bool = False) -> dict:
        """What was said in a conversation, without opening it or making it the one in front. earlier: the turns before
        those (their number is in `earlier` otherwise)."""
        line = self.lines.get(line_id)
        if earlier:
            st = line.store if line is not None else session_store.SessionStore(line_id)
            return {"ok": True, "line": line_id, "turns": st.earlier()}
        if line is not None:  # reply: what the turn that is still running has said so far (the store gets it at the end)
            return {"ok": True, "line": line_id, "chat": self._chat_record(line),
                    "turns": [line.in_reply(t) if t.get("status") == "running" else t for t in line.store.turns],
                    "earlier": line.store.earlier_count, "todos": line.store.steps(), "spent_cny": line.store.spent_cny, "remembered": memory.texts(),
                    "context": self._context_snapshot(line), "compactions": line.store.compactions(),
                    "reply": line.reply if line.in_turn and not line.quiet else "", "thinking": line.thinking_now()}
        if not session_store.session_file(line_id).exists():
            return {"ok": False, "message": "没有这个对话"}
        st = session_store.SessionStore(line_id)
        return {"ok": True, "line": line_id, "chat": self._chat_record(None, st.meta()), "turns": list(st.turns),
                "earlier": st.earlier_count, "todos": st.steps(), "spent_cny": st.spent_cny, "remembered": memory.texts(),
                "context": self._context_snapshot(None, st.meta(), store=st), "compactions": st.compactions()}

    # ---------- context compaction across all four engines ----------

    @staticmethod
    def _recent_user_words(store: session_store.SessionStore, room: int = 6000) -> str:
        """Latest user messages verbatim, so handoff compaction never loses exact requirements."""
        turns = [t for t in store.known() if not t.get("refused")]
        out: list[str] = []
        left = room
        for t in reversed(turns):
            text = str(t.get("user") or "").strip()
            if not text:
                continue
            text = session_store.both_ends(text, 1500 if out else left)
            left -= len(text)
            if left < 0 and out:
                break
            out.append("- " + text.replace("\n", "\n  "))
        return "用户说过的话（原文，从早到晚）：\n" + "\n".join(reversed(out)) if out else ""

    def set_auto_compact(self, line_id: str, on: bool) -> dict:
        lid = str(line_id or self.active_id or "").strip()
        if not lid or lid == MANAGER:
            return {"ok": False, "message": "总机不支持自动整理设置。"}
        line = self.lines.get(lid)
        if line is not None:
            line.store.set_auto_compact(bool(on))
            snap = self._context_snapshot(line)
            line.context = snap
            line.store.set_context(snap)
            self.emit("context", {"line": lid, **snap})
            return {"ok": True, "auto_on": snap["auto_on"], "context": snap}
        if not session_store.session_file(lid).exists():
            return {"ok": False, "message": "没有这个对话"}
        st = session_store.SessionStore(lid)
        st.set_auto_compact(bool(on))
        snap = self._context_snapshot(None, st.meta(), store=st)
        st.set_context(snap)
        return {"ok": True, "auto_on": snap["auto_on"], "context": snap}

    def _handoff_compact(self, line: Line, *, focus: str = "", mode: str = "manual") -> dict:
        """Compact an external CLI session (ACP, or fallback) by summarizing into a fresh session with verbatim user words."""
        before = int((line.context or line.store.context_info()).get("used") or 0)
        prompt = engine_native.SUM_UP + (f"\n额外保留重点：{focus.strip()}" if focus and focus.strip() else "")
        summary = ""
        if line.session is not None and hasattr(line.session, "summarize_for_compact"):
            try:
                summary = str(line.session.summarize_for_compact(prompt, timeout=90.0) or "").strip()
            except Exception as e:
                log.warning("[%s] summarize_for_compact failed, falling back to store handoff: %s", line.id, e)
        if not summary:
            summary = line.store.export_handoff_context(max_turns=16, max_chars=16000)
            if not summary:
                return {"ok": False, "message": "当前对话还没有可整理的内容。"}
            handoff_text = summary
        else:
            users_words = self._recent_user_words(line.store, room=6000)
            handoff_text = "\n\n".join(x for x in (engine_native.SUMMED, summary, users_words) if x)
        after = native_context.tokens(handoff_text) + 1200
        self._fresh_prompt(line)
        with line.anew():
            if line.session is not None:
                line.session.restart(fresh=True)
        line.session_id = ""
        line.turn_log.clear()
        line.log_from_start, line.base_point = True, None
        line.pending_note = handoff_text
        line.store.set_session({"id": "", "engine": line.engine, "note": handoff_text})
        line._last_auto_compact_turn = line.turns
        rec = line.store.record_compaction(before, after, summary, mode=mode, engine=line.engine, focus=focus)
        snap = self._context_snapshot(line)
        snap["used"] = after
        snap["estimated"] = True
        snap["source"] = "compact"
        snap = native_context.context_payload(
            after, snap["limit"], estimated=True, warn_at=snap["warn_at"], auto_at=snap["auto_at"],
            auto_on=snap["auto_on"], compacted=len(line.store.compactions()), source="compact", engine=line.engine,
        )
        snap["compacting"] = False
        line.context = snap
        line.store.set_context(snap)
        self.emit("context", {"line": line.id, **snap})
        self.emit("compacted", {"line": line.id, **rec})
        msg = f"已整理上下文：{native_context.format_tokens(before)} → 约 {native_context.format_tokens(after)}。"
        if mode == "auto":
            self.emit("notice", {"text": f"「{line.name}」上下文较长，已自动整理（{native_context.format_tokens(before)} → 约 {native_context.format_tokens(after)}）。"})
        return {"ok": True, "before": before, "after": after, "summary": summary, "compaction": rec, "context": snap, "message": msg}

    def compact_chat(self, line_id: str, focus: str = "", mode: str = "manual") -> dict:
        """Explicitly or automatically compact the conversation context for any engine."""
        lid = str(line_id or self.active_id or "").strip()
        if not lid or lid == MANAGER:
            return {"ok": False, "message": "总机不支持整理上下文。"}
        line = self.lines.get(lid)
        if line is None or line.state in (DEAD, CLOSED):
            return {"ok": False, "message": "请先打开这个对话再整理上下文。"}
        with self.lock:
            if line.compacting:
                return {"ok": False, "message": "正在整理上下文，请稍候。"}
            if not line.begin_compact():
                return {"ok": False, "message": "当前正在回复，请等这一轮结束后再整理上下文。"}
        try:
            snap_busy = self._context_snapshot(line)
            self.emit("context", {"line": lid, **snap_busy})
            before = int(snap_busy.get("used") or 0)
            if line.engine == "native":
                res = line.session.compact(focus=focus, mode=mode)
                if res.get("ok"):
                    b = int(res.get("before") or before)
                    a = int(res.get("after") or 0)
                    res.setdefault("message", f"已整理上下文：{native_context.format_tokens(b)} → 约 {native_context.format_tokens(a)}。")
                    res["context"] = {**self._context_snapshot(line), "compacting": False}
                return res
            if line.engine == "claude":
                cmd = f"/compact {focus.strip()}" if focus and focus.strip() else "/compact"
                if not line.nudge(cmd, for_compact=True):
                    return {"ok": False, "message": "Claude 当前忙碌，未能发送 /compact。"}
                td = getattr(line.session, "turn_done", None)
                if td is not None:
                    td.wait(timeout=90.0)
                snap_now = {**self._context_snapshot(line), "compacting": False}
                return {"ok": True, "before": before, "after": int(snap_now.get("used") or 0), "context": snap_now,
                        "message": "已向 Claude Code 发送 /compact 整理上下文。"}
            if line.engine == "codex":
                res = line.session.compact(focus=focus)
                if res.get("ok"):
                    rec = line.store.record_compaction(before, 0, "", mode=mode, engine="codex", focus=focus)
                    self.emit("compacted", {"line": lid, **rec})
                    return {"ok": True, "before": before, "after": 0, "compaction": rec,
                            "context": {**self._context_snapshot(line), "compacting": False},
                            "message": "Codex 已完成上下文压缩。"}
                if not res.get("unsupported"):
                    return res
                return self._handoff_compact(line, focus=focus, mode=mode)
            return self._handoff_compact(line, focus=focus, mode=mode)
        except Exception as e:
            log.exception("[%s] compact_chat failed", lid)
            return {"ok": False, "message": f"整理上下文失败：{e}"}
        finally:
            line.compacting = False
            snap_done = self._context_snapshot(line)
            line.context = snap_done
            self.emit("context", {"line": lid, **snap_done})
            if line.state == IDLE and self._change_waits(line):
                self._apply_pending(line)

    def _should_auto_compact_acp(self, line: Line) -> bool:
        if line.engine != "acp" or line.kind == MANAGER or line.compacting:
            return False
        snap = self._context_snapshot(line)
        if not snap.get("auto_on") or int(snap.get("auto_at") or 0) <= 0:
            return False
        if int(snap.get("used") or 0) < int(snap["auto_at"]):
            return False
        return (line.turns - line._last_auto_compact_turn) >= 2

    def select_chat(self, line_id: str, with_turns: bool = True) -> dict:
        """Open (if needed), activate, and return the full unified history of a conversation."""
        lid = (line_id or "").strip()
        if not lid:
            return {"ok": False, "message": "缺少对话 ID"}
        line = self.lines.get(lid)
        project = next((p for p in self.index if self._project_line_id(p.key) == lid), None) if lid.startswith("p-") else None
        if (line is None or line.state in (DEAD, CLOSED)) and lid == MANAGER:
            return {"ok": False, "message": "总机没有在运行"}
        if (line is None or line.state in (DEAD, CLOSED)) and project is not None:
            line = self.line_for_project(project)  # with its saved conversation
        elif line is None or line.state in (DEAD, CLOSED):
            if line is None and lid != SCRATCH and not session_store.session_file(lid).exists():
                return {"ok": False, "message": "这个对话不在了"}  # deleted, not one to make up again
            st = line.store if line is not None else session_store.SessionStore(lid)
            meta = st.meta()
            target_cwd = meta.get("cwd") or (str(paths.SCRATCH_DIR) if lid == SCRATCH else os.path.abspath(os.path.expanduser(self.cfg.working_directory or "~")))
            prov = meta.get("provider") or self.provider
            if not accessmod.known_provider(prov):
                prov = self.provider
            with self.lock:
                self._make_room()
            saved = st.data.get("session") if isinstance(st.data.get("session"), dict) else {}
            line = self.open_line(lid, meta.get("title") or ("杂项" if lid == SCRATCH else session_store.UNTITLED), target_cwd,
                                  SCRATCH if lid == SCRATCH else "project",
                                  resume=str(saved.get("id") or ""), resume_engine=str(saved.get("engine") or ""),
                                  resume_fork=saved.get("fork_at"), provider=prov)
            if saved.get("note") and line.engine == saved.get("engine"):
                line.pending_note = str(saved["note"])
            line.store.set_meta(title=meta.get("title") or line.name, cwd=target_cwd, provider=prov)
        if line.state == DEAD:
            return {"ok": False, "message": self._start_failure(line)}
        self.switch(lid)
        for t in list(line.store.turns):  # a job that has ended while nobody was there to tell
            if any(x["text"].startswith(delivery.STILL_RUNS) for x in (t.get("note") or {}).get("undone") or []) \
                    and not any(j.line == lid and j.state == "running" and j.turn in ("", t["id"]) for j in self.jobs.list()):
                self._note_soon(line, t["id"])
        out = {"ok": True, "line": lid, "chat": self._chat_record(line)}
        if with_turns:
            out["turns"] = list(line.store.turns)
        return out

    def rename_chat(self, line_id: str, title: str) -> dict:
        lid = (line_id or "").strip()
        clean = " ".join((title or "").split())[:40]
        if not lid or not clean:
            return {"ok": False, "message": "对话 ID 和新名称不能为空"}
        line = self.lines.get(lid)
        if line is not None:
            line.name = clean
            line.store.set_meta(title=clean)
            self._emit_line(line)
        elif session_store.session_file(lid).exists():
            if not session_store.SessionStore(lid).set_meta(title=clean):
                return {"ok": False, "message": "名字没有存下来，再试一次"}
        else:
            return {"ok": False, "message": "这个对话不在了"}
        return {"ok": True, "line": lid, "title": clean}

    def delete_chat(self, line_id: str, force: bool = False) -> dict:
        lid = (line_id or "").strip()
        if not lid or lid == MANAGER:
            return {"ok": False, "message": "不能删除总机线路"}
        line = self.lines.get(lid)
        if line is not None and line.in_turn and not force:
            return {"ok": False, "busy": True, "message": f"「{line.name}」还在做事，先停下再删。"}
        if line is not None:
            self._cancel_pending(lid)
            try:
                line.close()
            except Exception:
                log.exception("[%s] close failed", lid)
            with self.lock:
                self.lines.pop(lid, None)
            self._forget_session(line)
            gone = line.store.delete_file()
        else:
            gone = session_store.SessionStore(lid).delete_file()
        self.tasks.looked_at(self.tasks.table.of_chat(lid))
        if self.active_id == lid:
            remaining = [c for c in self.list_chats()["chats"] if not c["task"]]
            if remaining:
                self.select_chat(remaining[0]["line"])
            else:
                self.active_id = MANAGER if MANAGER in self.lines else ""
        self._emit_background(force=True)
        return {"ok": True, "line": lid, "active": self.active_id} if gone else {"ok": False, "message": "没有删掉：文件正被占着，再试一次"}

    def refresh_index(self) -> list[Project]:
        try:
            self.index = self.scan_projects()
        except Exception:
            log.exception("project scan failed")
            self.index = self.index or []
        return self.index

    # ---------- lines ----------

    def _claude_session(self, line: Line, resume: str):
        if line.kind == MANAGER:
            prompt = prompts.manager_prompt(projects.index_text(self.index)) + personas.style_block() + self._memory_block()
            servers = {MANAGER_SERVER: server_spec("manager_server.py"), SETTINGS_SERVER: server_spec("mcp_server.py")}
            # [manager] model is a Claude name; on another provider the manager uses that provider's model
            model = str(getattr(self.cfg, "manager_model", "sonnet") or "sonnet") if line.provider == "claude" else None
        else:
            prompt = self._line_prompt(line)
            servers = {SETTINGS_SERVER: server_spec("mcp_server.py")}
            if self.cfg.desktop_enabled:
                script = desktop_script(self.cfg)
                servers[DESKTOP_SERVER] = server_spec(script)
                prompt = prompts.for_desktop(prompt, script)
            model = line.store.meta()["model"]  # the one chosen for this conversation
            if model not in self._provider_models(line.provider).values():
                model = None
        st = self.provider_status(line.provider)
        will_be = model or accessmod.provider_for(line.provider, self.cfg).model  # (line.session is still the one before it)
        if line.provider == "antigravity":
            from .engine_antigravity import AntigravitySession
            if not st.ok:
                raise RuntimeError(st.message)
            line.engine = "acp"
            s = AntigravitySession(self.cfg, self._engine_prompt(prompt, line.engine), line.on_session,
                                   cwd=line.cwd, line_id=line.id, resume=resume, model=model or "",
                                   effort=self._effort(line, model=will_be), servers=servers,
                                   ask=lambda action, question, detail, facts=None, _id=line.id: self.gate(_id, action, question, detail, facts),
                                   gated=True, looks_only=lambda: bool(line.store.plan), exe=st.claude)
            s.port = self.control_port
            return s
        if st.method == "codex_login":
            # The user's own Codex (ChatGPT plan) is the engine for this line; its approvals come through our gate.
            line.engine = "codex"
            (paths.LINES_DIR / line.id).mkdir(parents=True, exist_ok=True)
            s = CodexSession(self.cfg, self._engine_prompt(prompt, line.engine), line.on_session, cwd=line.cwd, line_id=line.id, resume=resume,
                             model=model if line.provider != "claude" else None, effort=self._effort(line, model=will_be), servers=servers,
                             ask=lambda action, question, detail, facts=None, _id=line.id: self.gate(_id, action, question, detail, facts),
                             looks_only=lambda: bool(line.store.plan),
                             exe=st.claude or None, stderr_path=paths.LINES_DIR / line.id / "codex-stderr.log")
            s.port = self.control_port
            return s
        if line.provider != "claude" and accessmod.provider_for(line.provider, self.cfg).via == "native":
            # Direct native Python engine (DeepSeek / Kimi / OpenAI API key): zero claude.exe and zero LiteLLM.
            line.engine = "native"
            ok, why = self.reach(line.provider, self.cfg)
            if not ok:
                raise RuntimeError(why)
            s = engine_native.NativeSession(
                self.cfg, self._engine_prompt(prompt, line.engine), line.on_session, cwd=line.cwd, line_id=line.id, resume=resume,
                model=model, effort=self._effort(line, model=will_be), provider=line.provider, servers=servers, store=line.store,
                ask=lambda action, question, detail="", facts=None, _id=line.id: self.gate(_id, action, question, detail, facts),
                desktop_check=lambda kinds, _id=line.id: self.desktop_check(_id, kinds),
            )
            s.port = self.control_port
            return s
        line.engine = "claude"
        ok, why = self.reach(line.provider, self.cfg)
        if not ok:
            raise RuntimeError(why)
        self._ensure_gateway(line.provider)  # raises when the translation layer cannot serve this provider
        self._tell_if_no_skills()
        s = ClaudeSession(self.cfg, prompt, line.on_session, cwd=line.cwd, line_id=line.id, resume=resume,
                          model=model, effort=self._effort(line, model=will_be), servers=servers, provider=line.provider)
        s.baseline_lookup = self.usage.baseline  # a resumed session's spend so far is not counted again
        s.tool_gate = lambda tool, data, tool_use_id, _id=line.id: self.gate_tool(_id, tool, data, tool_use_id)
        s.looks_only = lambda: bool(line.store.plan)
        if resume and getattr(line, "resume_fork", None):
            s.fork_at = tuple(line.resume_fork)  # the rewind made before the line was closed, still to be made real
        s.port = self.control_port
        return s

    def _engine_for(self, pid: str) -> str:
        if pid == "antigravity":
            return "acp"
        st = self.provider_status(pid)
        if self._own_route(st):
            return "codex"
        if pid != "claude" and accessmod.known_provider(pid) and accessmod.provider_for(pid, self.cfg).via == "native":
            return "native"
        return "claude"

    def open_line(self, line_id: str, name: str, cwd: str, kind: str, resume: str = "", resume_engine: str = "",
                  resume_fork: list | None = None, provider: str = "") -> Line:
        provider = provider or self.provider  # new lines answer through the default provider
        if resume and resume_engine and resume_engine != self._engine_for(provider):
            # a Codex thread cannot be continued by Claude Code, nor the other way round: a new conversation
            log.info("[%s] saved conversation %s is %s's; this line runs on the other engine: starting fresh",
                     line_id, resume[:8], resume_engine)
            resume = ""
        with self.lock:
            if line_id in self.lines and self.lines[line_id].state not in (DEAD, CLOSED):
                return self.lines[line_id]
            Path(cwd).mkdir(parents=True, exist_ok=True)
            factory = self.session_factory
            if kind == MANAGER and self.manager_brain() == "rules":  # no model needed; whatever the factory is
                factory = lambda ln, resume: managers.RulesSession(ln, self)  # noqa: E731
            line = Line(line_id, name, cwd, kind, factory, lambda i, k, d: self.on_line_event(i, k, d), now=self.now)
            line.provider = provider
            line.resume_fork = list(resume_fork) if resume and resume_fork else None
            self.lines[line_id] = line
        self.line_started[line_id] = time.time()
        try:
            self._start_line(line, resume)
            if not resume and line.engine != "native" and kind != MANAGER:
                # kept from an engine whose conversation this one cannot continue: told in words (native reads the store)
                line.pending_note = line.store.export_handoff_context()
        except Exception as e:
            log.exception("[%s] could not start", line_id)
            line.state, line.start_error = DEAD, str(e)
            self.emit("notice", {"text": f"{name}这条线起不来：{e}"})
        self._apply_pending(line)  # what was picked while it was starting
        self._emit_line(line)
        return line

    def _start_line(self, line: Line, resume: str) -> None:
        line.start(resume)
        if resume and line.engine == "claude":
            # the point a rewind of this process's first sentence goes back to: the saved conversation's end (or the
            # pending rewind's point, when the line was closed before that rewind was made)
            at = line.resume_fork[0] if line.resume_fork else self.transcript_tail(resume)
            line.base_point = {"last": at} if at else None

    @staticmethod
    def _project_line_id(key: str) -> str:
        return "p-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]

    def line_for_project(self, p: Project) -> Line:
        line_id = self._project_line_id(p.key)
        with self.lock:
            existing = self.lines.get(line_id)
            if existing and existing.state not in (DEAD, CLOSED):
                return existing
            self._make_room()
        rec = self._read_line_record(p.key)
        if isinstance(rec, dict) and rec.get("session_id"):  # what this run saved last, not the start-up index
            p.session_id = str(rec["session_id"])
            p.session_engine = str(rec.get("engine") or projects.engine_of_session(p.session_id))
            fork = rec.get("fork_at")
            p.session_fork = list(fork) if isinstance(fork, list) and len(fork) == 2 and fork[0] else None
        elif isinstance(rec, dict) or rec is None and p.session_id and self._forgotten(p.key):
            p.session_id, p.session_engine, p.session_fork = "", "", None
        line = self.open_line(line_id, p.display_name, p.cwd, "project", resume=p.session_id,
                              resume_engine=getattr(p, "session_engine", ""), resume_fork=getattr(p, "session_fork", None))
        if isinstance(rec, dict) and rec.get("note") and rec.get("session_id") == p.session_id:
            line.pending_note = str(rec["note"])  # the model still has to hear about files put back
        return line

    def _make_room(self, keep: str | Iterable[str] = "") -> None:
        """Close the least recently used closable project line when the limit is reached (lock held); never the line(s) in keep."""
        kept = {keep} if isinstance(keep, str) else {str(x) for x in keep if x}
        open_projects = [l for l in self.lines.values() if l.kind == "project" and l.state not in (DEAD, CLOSED)]
        while len(open_projects) >= self.max_lines:
            # the active line is about to be replaced by the new one, so it is a candidate too unless explicitly kept
            victims = [l for l in open_projects if not l.keep_alive and l.id not in kept and l.id not in self.tasks.opening]
            if not victims:
                return
            victim = min(victims, key=lambda l: l.last_used)
            self._close_line(victim, "太多线路了，先关掉最久没用的")
            open_projects.remove(victim)

    def _close_line(self, line: Line, why: str) -> None:
        log.info("[%s] closing: %s", line.id, why)
        line.close()
        self._emit_line(line)

    def _emit_line(self, line: Line) -> None:
        if line.state in (DEAD, CLOSED):  # whoever asked is gone: a yes would reach nobody
            self._cancel_pending(line.id)
        self.emit("line", {"line": line.id, "name": line.name, "kind": line.kind, "state": line.state, "busy": line.in_turn,
                           "turn": self._turn_now(line) if line.in_turn and not line.quiet else "",
                           "active": line.id == self.active_id, "unread": len(line.unread()), "provider": line.provider,
                           "engine": line.engine, "bypass": self._bypass(line.id), "parent": line.parent,
                           "activity": line.activity if line.in_turn else "", "subagents": len(line.native_subagents)})
        self._emit_background()

    def active(self) -> Line | None:
        return self.lines.get(self.active_id)

    def _not_connected(self) -> str:
        """Why nobody answers yet; on a computer where nothing was ever set up, what to do about it."""
        if self.provider == "claude" and not self.access.claude and not accessmod.api_key():
            return "还没接入 AI：在「AI 服务商」页填 DeepSeek、Kimi、Gemini 或 GPT 的 API key，或者登录 Claude、ChatGPT、Antigravity。"
        return "还没接入：" + self.access.message

    def greeting(self) -> str:
        """Spoken when a front end connects: where the microphone is right now."""
        line = self.active()
        if line is None:
            return self._not_connected() if not self.access.ok else ""
        if line.kind == MANAGER:
            if not self.access.ok:
                return self._not_connected() + " 我是总机，先只能报后台和换服务商。"
            return self.GREETING
        return f"现在接着{line.name}。" + (line.summary_for_return() or "")

    def _tell_if_no_skills(self) -> None:
        """Once per daemon: a Claude Code too old for --plugin-dir runs its lines without the bundled skills (the
        line still starts; ClaudeSession.build_args leaves the flag out)."""
        if self.skills_told:
            return
        exe = accessmod.find_claude_binary(self.cfg.command)
        if exe and not accessmod.plugins_supported(exe):
            self.skills_told = True
            self.emit("notice", {"text": SKILLS_TOO_OLD})

    # ---------- records (records.py): written by the line's tool, asked for when a topic ends ----------

    RECORD_NUDGE = ("（这是 voice-claude 的提示，不是用户说的话）刚才那个话题如果已经告一段落、还没记，就用 record 工具记一条；"
                    "已经记过、或者没什么值得记的，就什么都不用做。不用回答，也不要说话。")
    # Reserve the other half of the daemon's 30 s budget for closing lines,
    # flushing stores and sending bye. Record nudges run concurrently.
    SHUTDOWN_RECORD_WAIT = 15.0

    def _line_prompt(self, line: Line) -> str:
        """A line's system prompt; a project line's carries its latest records and where the rest are; every line's
        carries the persona's style while one is on, and what is remembered about the user."""
        prompt = prompts.SCRATCH_PROMPT if line.kind == SCRATCH else prompts.PROJECT_PROMPT
        if self.markdown:
            prompt = prompts.for_page(prompt)
        if line.kind != SCRATCH:
            try:
                key, name = self._project(line)
                prompt += records.prompt_block(name, key)
            except Exception:  # a records problem never stops a line
                log.exception("[%s] could not read the records", line.id)
        if line.parent:
            prompt += ("\n\n你是父会话派出的后台子会话：专注完成交给你的子任务，结果用清晰的结构回报；"
                       "遇到缺信息、有分歧或需要决策时，用 sub_chat_report(need_reply=True) 向父会话求助；"
                       "需要了解父会话的近期上下文时用 parent_context。不要替父会话做范围之外的决定。")
        return prompt + personas.style_block() + self._memory_block(line.cwd)

    def set_answer_style(self, markdown: bool) -> dict:
        """markdown: the window in front draws it and reads nothing out (the workbench with 朗读 off); otherwise answers
        are written to be listened to."""
        markdown = bool(markdown)
        if markdown != self.markdown:
            self.markdown = markdown
            for line in list(self.lines.values()):
                if line.kind == MANAGER or line.session is None:
                    continue
                self._fresh_prompt(line)
                if line.engine != "native":  # it reads its prompt when it starts: until then, told with your next words
                    left = "\n".join(x for x in line.pending_note.split("\n") if x not in prompts.STYLE_NOTES.values())
                    line.pending_note = "\n".join(x for x in (left, prompts.STYLE_NOTES[markdown]) if x)
        return {"ok": True, "message": ""}

    # ---------- what was said before, in any conversation (past.py) ----------

    def _title(self, line_id: str, title: str) -> str:
        return self._chat_record(self.lines.get(line_id), {"line_id": line_id, "title": title})["title"]

    def search_chats(self, words: str, days: float = 0, but: str = "", **how: Any) -> list[dict]:
        rows = past.search(words, days=days, skip=(MANAGER,), but=but, **how)
        return [{**r, "title": self._title(r["line"], r["title"])} for r in rows]

    def _document_of(self, line_id: str) -> tuple[str, str, str]:
        """(its title, its folder, the whole of it as Markdown: "" when nothing was said)."""
        line = self.lines.get(line_id)
        meta = line.store.meta() if line is not None else next((m for m in session_store.list_all_sessions() if m["line_id"] == line_id), {})
        title = self._title(line_id, str(meta.get("title") or ""))
        return title, str(meta.get("cwd") or ""), past.document(line_id, title, lambda p: accessmod.vendor(p or self.provider, self.cfg)) if meta else ""

    def export_chat(self, line_id: str, path: str = "") -> dict:
        """The whole conversation as a document: where the user pointed, or a new file in its folder."""
        title, cwd, words = self._document_of(line_id)
        if not words:
            return {"ok": False, "message": "这个对话里还没有说过什么。"}
        target = Path(path) if path else past.place(cwd, title)
        if target.suffix.lower() not in past.KINDS:
            return {"ok": False, "message": "只能存成 Word（.docx）、.md 或 .txt。"}
        try:
            target.write_bytes(past.made(target, words))
        except OSError as e:
            log.warning("a conversation was not exported to %s: %s", target, e)
            return {"ok": False, "message": f"没有存成：{target.name} 正开着，或者那个文件夹不让写。"}
        return {"ok": True, "message": f"导出好了：{target.name}，在{target.parent.name or target.parent}里。", "path": str(target)}

    def _past_tool(self, line_id: str, path: str, data: dict) -> dict:
        line, chat, turn = self.lines.get(line_id), str(data.get("chat") or "").strip(), str(data.get("turn") or "").strip()
        now = line.store_turn if line is not None else ""  # the turn that asks does not count
        if path == "search_chats":
            words = str(data.get("words") or "")
            if not past.terms(words):
                return {"ok": False, "message": "要给 words：一两个当时可能说过的词。"}
            return {"ok": True, "message": past.listing(self.search_chats(words, float(data.get("days") or 0), now, chats=8, around=(40, 160)), words)}
        if path == "read_chat":
            ok, said = past.read(chat, turn, but=now)
            return {"ok": ok, "message": said}
        if path == "open_chat":
            if line_id != self.active_id:
                return {"ok": False, "message": "用户现在在别的对话里，没有打开。"}
            if turn and not past.read(chat, turn)[0]:
                return {"ok": False, "message": "那个对话里没有这一句。"}
            r = self.select_chat(chat)
            if r.get("ok") and turn:
                self.emit("goto", {"line": chat, "turn": turn})
            return {"ok": True, "message": "打开了，用户已经在那边了。"} if r.get("ok") else {"ok": False, "message": str(r.get("message") or "没有打开。")}
        if line is None:
            return {"ok": False, "message": "找不到当前线路"}
        title, cwd, words = self._document_of(chat or line_id)
        if not words:
            return {"ok": False, "message": "没有这个对话，或者里面还没有说过什么。"}
        target = str(data.get("path") or "").strip() or str(past.place(cwd, title))
        if Path(target).suffix.lower() not in past.KINDS:
            return {"ok": False, "message": "只能存成 Word（.docx）、.md 或 .txt，path 要带后缀。"}
        ok, said, _ = self._toolbox(line).run(line.tool_job, "write_file", {"path": target, "content": words})
        return {"ok": ok, "message": said}

    # ---------- memory (memory.py): what every conversation knows about the user ----------

    def _memory_block(self, folder: str = "") -> str:
        return prompts.MEMORY_RULE + memory.for_prompt(folder) if self.cfg.memory else ""

    def _memory_tool(self, line_id: str, path: str, data: dict) -> dict:
        if path == "set_memory":
            return self.set_memory(bool(data.get("on")))
        if path == "forget":
            return self.forget(str(data.get("what") or ""), by=line_id)
        if not self.cfg.memory:
            return {"ok": False, "message": (memory.NOT if path == "remember" else "") + "记忆关着。"}
        if path == "memories":
            return {"ok": True, "message": memory.listing()}
        line, text = self.lines.get(line_id), str(data.get("text") or "")
        address = memory.address(text)
        if address and line is not None and not any(address in str(t.get("user") or "") for t in line.store.turns):
            return {"ok": False, "message": f"{memory.NOT}{address} 不是用户自己写的。"}
        return self.remember(text, line.cwd if line is not None and data.get("only_here") else "", str(data.get("instead_of") or ""), by=line_id)

    def remember(self, text: str, folder: str = "", instead_of: str = "", by: str = "") -> dict:
        ok, said = memory.add(text, folder, instead_of)
        if said.startswith(memory.KEPT):
            self._memory_changed(said, by, folder)
        return {"ok": ok, "message": said}

    def forget(self, what: str, by: str = "") -> dict:
        ok, said = memory.forget(what)
        if ok:
            self._memory_changed(said, by)
        return {"ok": ok, "message": said}

    def set_memory(self, on: bool) -> dict:
        self.cfg.memory = on
        config_save("memory", "on", on)
        self._memory_changed("用户打开了记忆。" + memory.listing() if on else "用户关掉了记忆：记着的不要再用，也不要再记。", switched=True)
        return {"ok": True, "message": "记忆打开了。" if on else "记忆关掉了。"}

    def _memory_changed(self, said: str, by: str = "", folder: str = "", switched: bool = False) -> None:
        """The page hears what is remembered now; the open conversations hear of the change with the user's next words. Their
        prompt stays as it is until they start again: a changed one makes the vendor read everything anew, at the full price."""
        self.emit("memory", {"on": self.cfg.memory, "texts": memory.texts()})
        for line in list(self.lines.values()) if self.cfg.memory or switched else []:
            if line.id != by and line.session is not None and (not folder or projects.norm_key(line.cwd) == projects.norm_key(folder)):
                line.pending_note = "\n".join(x for x in (line.pending_note, f"{MEMORY_CHANGED}{said}）") if x)

    # ---------- 常用语 (shortcuts.py): what the user asks for again and again, under a short name ----------

    def save_shortcut(self, name: str, text: str, was: str | None = None) -> dict:
        return self._shortcuts_changed(*shortcuts.keep(name, text, was))

    def drop_shortcut(self, name: str) -> dict:
        return self._shortcuts_changed(*shortcuts.drop(name))

    def _shortcuts_changed(self, ok: bool, said: str) -> dict:
        if ok:
            self.emit("shortcuts", {"list": shortcuts.load()})
        return {"ok": ok, "message": said}

    def _shortcut_tool(self, line_id: str, path: str, data: dict) -> dict:
        name, text = " ".join(str(data.get("name") or "").split()), str(data.get("text") or "").strip()
        if path == "shortcuts":
            return {"ok": True, "message": shortcuts.listing(name)}
        there = shortcuts.kept(name)
        why = shortcuts.refused(name, text) if text else "" if there else f"没有叫「{name}」的常用语。"
        if why:
            return {"ok": False, "message": ("没有存：" if text else "") + why}
        question = f"去掉常用语「{name}」，可以吗？" if not text else f"常用语「{name}」换成这个，可以吗？" if there else f"存成常用语「{name}」，可以吗？"
        # it goes out later as the user's own words: they see it before that, in 通透模式 too
        answer = self.ask_frontend(line_id, "save_shortcut", question, text or there, wait=True)
        if not answer:
            return {"ok": False, "message": self._refused(answer)}
        r = self.save_shortcut(name, text) if text else self.drop_shortcut(name)
        return {**r, "message": r["message"] + "。用户说这个名字，或者在输入框里打 / 选它，就会原样发出来。"} if r["ok"] and text else r

    # ---------- 认错的词 (words.py): what the recognizer gets wrong, corrected once ----------

    def save_word(self, heard: str, means: str, was: str = "", before: list[dict] | None = None) -> dict:
        return self._words_changed(*words.keep(heard, means, was or None, given=self.cfg.replacements, before=before))

    def drop_word(self, heard: str, means: str = "", before: list[dict] | None = None) -> dict:
        """means: what a `word` event has just said it stands for; then all is as it was before that."""
        return self._words_changed(*(words.take_back(heard, means, before or []) if means else words.drop(heard, self.cfg.replacements)))

    def _words_changed(self, ok: bool, said: str) -> dict:
        if ok:
            self.emit("words", {"list": words.listing(self.cfg.replacements)})
        return {"ok": ok, "message": said}

    def learn_words(self, heard: str, text: str, back: str = "") -> dict:
        """What was recognized, and what the user has sent instead. back: what they were given to change; what was right in that already
        teaches nothing now (it did so before, or they did not want it)."""
        self._learn(p for p in self._taught(heard, text, back) if p.doubt != "part")  # (买点 -> 卖点 may be a change of mind)
        return {"ok": True, "message": ""}

    def _taught(self, heard: str, text: str, back: str) -> list[words.Pair]:
        pairs, known = (words.taught(heard, x, self.cfg.replacements) if x else [] for x in (text, back))
        return [p for p in pairs if p[:2] not in {k[:2] for k in known}]

    def _learn(self, pairs: Iterable[words.Pair]) -> str:
        """What is plainly misheard is remembered, and the window says so; of a word that also exists by itself (公式) it asks."""
        said = ""
        for p in pairs:
            before: list[dict] = []
            r = self.save_word(p.heard, p.means, before=before) if not p.doubt else {"ok": False, "message": words.as_kept(p.heard, p.means)}
            said = r["message"]
            if r["ok"] or p.doubt:
                self.emit("word", {"heard": p.heard, "means": p.means, "kept": r["ok"], "message": said, "before": before})
        return said

    def fix_words(self, line_id: str, turn_id: str, text: str) -> dict:
        """改错字: the user has put right what was misheard in a sentence of theirs. The model hears of it with their next words."""
        line, text = self.lines.get(line_id), text.strip()
        turn = line.store.get_turn(turn_id) if line is not None else None
        if turn is None:
            return {"ok": False, "message": "找不到那一句。"}
        said, given = attachments.split(str(turn.get("user") or ""))
        if not text:
            return {"ok": False, "message": "不能是空的。"}
        if text != said:
            whole, named = attachments.with_attachments(text, given), line.store.meta()["title"]
            line.store.put_right(turn_id, whole)
            if line.name == named:  # after its first sentence
                line.name = line.store.meta()["title"]
            for e in line.turn_log:
                if e["turn"] == turn_id:
                    e["text"] = whole  # (撤回重说 gives it back)
            before = said.split("\n")
            changed = "\n".join(x for x in text.split("\n") if x not in before) or text  # (of a long dictation only what is new)
            line.pending_note = "\n".join(x for x in (self._still_to_tell(line), PUT_RIGHT.format(changed)) if x)
            self._emit_line(line)
            self._learn(self._taught(str(turn.get("heard") or said), text, said))
        return {"ok": True, "message": "", "text": text}

    @staticmethod
    def _still_to_tell(line: Line, gone: Iterable[str] = ()) -> str:
        """The note that waits for the user's next words, without what was put right in sentences that are gone, or in ones that were put
        right again. gone: turns that are being taken back: whatever else was to be said of single turns goes with them."""
        there = [set(str(t.get("user") or "").split("\n")) for t in line.store.turns if t["id"] not in gone]
        left = []
        for note in re.split(r"\n(?=（)", line.pending_note):
            m = _PUT_RIGHT.fullmatch(note)
            if any(set(m[1].split("\n")) <= lines for lines in there) if m else not gone or note.startswith(MEMORY_CHANGED):
                left.append(note)
        return "\n".join(left)

    def _word_tool(self, line_id: str, data: dict) -> dict:
        heard, means = (" ".join(str(data.get(k) or "").split()) for k in ("heard", "means"))
        if not means:
            return self.drop_word(heard)
        why, line = words.refused(heard, means), self.lines.get(line_id)
        if not why and line is not None and not any(words.said(heard, str(t.get(k) or "")) for t in line.store.turns for k in ("user", "heard")):
            why = f"用户在这个对话里没有说过「{heard}」：heard 照用户那句话里写成的样子给。"
        if why:
            return {"ok": False, "message": "没有记：" + why}
        if words.plainly_misheard(heard, means):
            return {"ok": True, "message": self._learn([words.Pair(heard, means)]) + "。"}
        answer = self.ask_frontend(line_id, "fix_word", words.as_kept(heard, means) + "，可以吗？", wait=True)
        if not answer:
            return {"ok": False, "message": self._refused(answer)}
        r = self.save_word(heard, means)
        return {**r, "message": r["message"] + ("。" if r["ok"] else "")}

    # ---------- personas (personas.py): the user's own, none bundled ----------

    def _persona_switch(self, name: str) -> dict:
        """The voice in the window, the style in every line's prompt from its next start; the switching line hears
        the style in this answer and speaks in character at once."""
        ok, msg, p = personas.switch(name)
        if not ok:
            return {"ok": False, "message": msg}
        r = self.forward("apply_persona", {"engine": p["engine"], "voice": p["voice"], "speed": p["speed"]})
        voice_words = str(r.get("message") or "") if isinstance(r, dict) else ""
        for line in list(self.lines.values()):
            self._fresh_prompt(line)
        return {"ok": True, "message": " ".join(w for w in (msg, voice_words, personas.style_words(name, p)) if w)}

    def _persona_delete(self, line_id: str, name: str) -> dict:
        name = " ".join(name.split())
        if name not in personas.names():
            return {"ok": False, "message": f"没有叫「{name}」的人设。"}
        ok, why = self.gate(line_id, "persona_delete", f"要删掉人设「{name}」吗？", name)
        if not ok:
            return {"ok": False, "message": why}
        ok, msg = personas.delete(name)
        if ok and not personas.current()[0]:
            for line in list(self.lines.values()):
                self._fresh_prompt(line)
        return {"ok": ok, "message": msg}

    def _project(self, line: Line) -> tuple[str, str]:
        return self._project_at(line.id, line.name, line.cwd)

    def _project_at(self, line_id: str, name: str, cwd: str) -> tuple[str, str]:
        """(key, name) of the project a conversation's records and whiteboard belong to: its folder's, so every
        conversation in a folder has the same ones. One that has its own from before that keeps them."""
        if line_id.startswith("p-"):  # the project's own line: its id is made from the folder
            return line_id[2:], name
        if self.boards.has(line_id) or records.has(line_id):
            return line_id, name
        folder = projects.norm_key(cwd)
        p = next((p for p in self.index if p.key == folder), None)
        return self._project_line_id(folder)[2:], p.display_name if p is not None else Path(cwd).name or cwd

    def _fresh_prompt(self, line: Line) -> None:
        """Before a restart (a model or provider switch, a reconnect): the records as they are now."""
        if line.kind in ("project", SCRATCH) and line.session is not None and hasattr(line.session, "system_prompt"):
            p = self._line_prompt(line)
            if self.cfg.desktop_enabled:
                p = prompts.for_desktop(p, desktop_script(self.cfg))
            line.session.system_prompt = self._engine_prompt(p, line.engine)

    def _engine_prompt(self, prompt: str, engine: str) -> str:
        """As the engine needs it. The native one leaves the asking to the gate, unless the user has it let risky commands through."""
        if engine == "native" and self.cfg.permissions.get("native_shell", "ask") != "allow":
            return prompts.for_native(prompt)
        return prompt if engine == "claude" else prompts.for_codex(prompt)

    def _nudge_record(self, line: Line | None) -> bool:
        """At a topic's end (the user moves to another line, the line is closed for idleness, its model is switched,
        the service stops): one quiet nudge to write a record, if the user has had more than one turn since the last
        one. True when sent."""
        if line is None or line.kind != "project" or line.turns_since_record < 2 or line.record_asked or line.compacting \
                or line.state != IDLE or line.session is None \
                or getattr(line, "last_done_status", "") in ("interrupted", "error"):
            return False
        line.record_asked = True
        try:
            sent = line.nudge(self.RECORD_NUDGE)
        except Exception:
            log.exception("[%s] record nudge failed", line.id)
            return False
        if sent:
            log.info("[%s] asked to record the topic (%d turns since the last record)", line.id, line.turns_since_record)
        return sent

    def record_topic(self, line_id: str, data: dict) -> dict:
        line = self.lines.get(line_id)
        if line is None or line.kind != "project":
            return {"ok": False, "message": "这条线不记记录（只有项目线记，总机和杂项不记）。"}
        try:
            key, name = self._project(line)
            n, path = records.append(name, str(data.get("what") or ""), str(data.get("why") or ""),
                                     str(data.get("how") or ""), str(data.get("result") or ""), str(data.get("title") or ""), key=key)
        except (ValueError, OSError) as e:
            return {"ok": False, "message": str(e)}
        line.turns_since_record, line.record_asked = 0, False
        log.info("[%s] record %d written", line.id, n)
        return {"ok": True, "message": f"记好了：{name}的第 {n} 条。"}

    # ---------- the shared whiteboard (board.py): the line's tools ----------

    BOARD_CLOSED = "白板没开：要看就用 open_board 打开它（不用问用户），再看一次。"

    def _board_elsewhere(self, key: str) -> str:
        """'' unless a window shows another project's board (it was opened while another line was in front): what
        to tell the user then. Every project has its own board."""
        names = []
        for k in self.boards.open_keys():
            if k == key:
                return ""
            line = self.lines.get("p-" + k)
            names.append(line.name if line else (self.boards.scene(k)[2] or "另一个项目"))
        if not names:
            return ""
        shown = "、".join(f"「{n}」" for n in names)
        return f"开着的白板窗口是{shown}的白板，不是这个项目的（每个项目的白板是分开的）。用 open_board 打开这个项目的（不用问用户）。"

    def _board_status(self, line_id: str, which: str) -> dict:
        """Is this project's board open (its page polls the service), in front (its window is the foreground window),
        how many elements? Read only: nothing is opened, moved or written. `which`: a line id or project name, else the
        asking line's own."""
        if which:
            line = self.lines.get(which) or next((l for l in self.lines.values() if which.lower() in (
                l.name.lower(), self._project(l)[1].lower() if l.kind == "project" else "")), None)
            if line is None:
                return {"ok": False, "message": f"没有叫“{which}”的项目线。"}
        else:
            line = self.lines.get(line_id)
        if line is None or line.kind != "project":
            return {"ok": False, "message": f"{board.NO_BOARD.get(line.id if line else line_id, '这条线')}没有白板：先进入一个项目。"}
        from . import board_window  # the window's own title; imported here: board_window imports the daemon
        key, name = self._project(line)
        scene, _, _ = self.boards.scene(key, name)
        n = sum(1 for e in scene.get("elements") or [] if not e.get("isDeleted"))
        there, front = _board_window(board_window.title(name))
        if self.boards.is_open(key):
            state = "白板开着，" + ("在最前" if front else "不在最前")
        else:
            state = "白板正在打开" if there else "白板没开"
        return {"ok": True, "message": f"{state}，{self.boards.page_words(key)}，这页 {n} 个元素。"}

    def _page_list_words(self, key: str) -> str:
        p = self.boards.pages(key)
        rows = [f"{i}. 「{row['title']}」{row['n']} 个元素" + ("（现在）" if row["id"] == p["current"] else "")
                for i, row in enumerate(p["pages"], 1)]
        return "白板的页：" + "；".join(rows) + "。board_page_switch 给页码、名字或 id。"

    @staticmethod
    def board_message(snap: dict) -> str:
        texts = snap.get("texts") or []
        listed = "".join(f"\n{i}. {t}" for i, t in enumerate(texts, 1)) or "\n（白板上没有文字）"
        return (f"白板截图在 {snap['png']}（用读文件的工具打开看图；文字另存在 {snap['txt']}）。"
                f"白板上的文字，按位置从上到下，原文：{listed}")

    def board_of(self, line_id: str) -> dict:
        """For the window that opens it: the board a conversation has (`project`: what the board's page is opened with)."""
        line = self.lines.get(line_id or self.active_id or "")
        if line is None or line.kind != "project":
            return {"ok": False, "message": f"{board.NO_BOARD.get(line.id if line else line_id, '这条线')}没有白板：先进入一个项目。"}
        key, name = self._project(line)
        return {"ok": True, "message": "", "project": "p-" + key, "name": name}

    def _line_of_board(self, key: str) -> Line | None:
        """Who is shown a board: the conversation in front when it has this board, else the last one that had it."""
        have = [l for l in list(self.lines.values())
                if l.kind == "project" and l.state not in (DEAD, CLOSED) and self._project(l)[0] == key]
        if have:
            return max(have, key=lambda l: (l.id == self.active_id, l.last_used))
        for c in self.list_chats()["chats"]:  # latest first
            if c["line"] != SCRATCH and self._project_at(c["line"], c["title"], c["cwd"])[0] == key:
                r = self.select_chat(c["line"])
                if not r["ok"]:
                    raise RuntimeError(r["message"])
                return self.lines[c["line"]]
        p = next((p for p in self.index if self._project_line_id(p.key) == "p-" + key), None)
        return self.line_for_project(p) if p is not None else None

    def board_shown_by_user(self, key: str, snap: dict) -> None:
        """The user pressed 让它看 in a board window: a conversation of its project gets it as the user's words (it is
        put in front first, so its answer is heard). No question: the user asked for it."""
        try:
            line = self._line_of_board(key)
        except Exception as e:
            log.exception("board %s: could not open its project", key)
            self.emit("notice", {"text": f"白板没有交出去：{e}"})
            return
        if line is None:
            self.emit("notice", {"text": "这块白板的项目找不到了，白板没有交出去。"})
            return
        if self.active_id != line.id:
            self.switch(line.id, announce=f"接到{line.name}，把白板给它看。")
        words = "".join("\n- " + t.replace("\n", "\n  ") for t in snap.get("texts") or [])
        r = self.say(line.id, attachments.with_attachments(
            "看看白板，按我画的、写的、贴的来回答。" + (f"\n白板上的文字，从上到下：{words}" if words else ""), [snap["png"], snap["txt"]]))
        if not r.get("ok", True):
            self.emit("notice", {"text": f"白板没有交给{line.name}：{r.get('message', '')}"})

    def board_tool(self, line_id: str, tool: str, data: dict) -> dict:
        line = self.lines.get(line_id)
        if line is None or line.kind != "project":
            return {"ok": False, "message": "白板只在项目线上用（总机和杂项没有白板）。"}
        key, name = self._project(line)
        if tool == "board_show":
            kind = str(data.get("kind") or "text").strip().lower()
            title, near = str(data.get("title") or ""), str(data.get("near_id") or "")
            try:
                if kind == "text":
                    text = str(data.get("content") or "").strip()
                    if not text:
                        return {"ok": False, "message": "没有要放的文字（content）。"}
                    elements, files = board.card(text, title, 0, 0), {}
                elif kind == "image":
                    elements, files = board.image(str(data.get("path") or data.get("content") or ""), title, 0, 0)
                elif kind == "shape":
                    elements = board.shape(str(data.get("shape") or "rectangle").strip().lower(),
                                           str(data.get("content") or title or ""), 0, 0)
                    files = {}
                else:
                    return {"ok": False, "message": "kind 只能是 text、image 或 shape。"}
            except (OSError, ValueError) as e:
                return {"ok": False, "message": f"没放上白板：{e}"}
            x0 = min(e["x"] for e in elements)
            y0 = min(e["y"] for e in elements)
            w = max(e["x"] + e["width"] for e in elements) - x0
            h = max(e["y"] + e["height"] for e in elements) - y0
            page = str(data.get("page") or "")
            focus = data.get("focus", True) not in (False, "false", "False", 0, "0", "no")
            try:
                x, y = self.boards.place(key, w, h, near, page=page)
                for e in elements:
                    e["x"], e["y"] = round(e["x"] - x0 + x), round(e["y"] - y0 + y)
                ids = self.boards.add(key, elements, files, name, page=page, focus=focus)
            except ValueError as e:
                return {"ok": False, "message": str(e)}
            seen = "" if self.boards.is_open(key) else (self._board_elsewhere(key) or "白板现在没开：用 open_board 打开给用户看（不用问）。")
            where = self.boards.page_words(key) if not page else f"第「{page}」页"
            return {"ok": True, "message": f"放上白板了（{where}；id：{ids[0]}，要挨着它放下一张就把它当 near_id）。{seen}", "ids": ids}
        if tool == "board_look":
            snap = self.boards.snapshot(key)
            scene, _, _ = self.boards.scene(key, name)
            if snap is None:
                texts = board.texts_of(scene)
                self.emit("board", {"line": line_id, "want": "look"})  # the window may offer to open it
                listed = "".join(f"\n{i}. {t}" for i, t in enumerate(texts, 1))
                closed = (self._board_elsewhere(key) or self.BOARD_CLOSED) if not self.boards.is_open(key) else \
                    "白板开着，但页面这次没有交回截图（可能正忙），等一下再看一次。"
                return {"ok": False, "message": closed + (f"白板上现在的文字（按位置从上到下）：{listed}" if texts else "")}
            return {"ok": True, "message": f"（{self.boards.page_words(key)}）" + self.board_message({**snap, "texts": snap.get("texts") or board.texts_of(scene)})}
        if tool == "board_focus":
            target = str(data.get("id") or "all").strip() or "all"
            if target == "latest":
                target = self.boards.latest_id(key) or "all"
            if not self.boards.is_open(key):
                return {"ok": False, "message": self._board_elsewhere(key) or self.BOARD_CLOSED}
            self.boards.focus(key, target)
            return {"ok": True, "message": "适配全部了。" if target == "all" else f"视角移到 {target} 了。"}
        if tool == "board_pan":
            if not self.boards.is_open(key):
                return {"ok": False, "message": self._board_elsewhere(key) or self.BOARD_CLOSED}
            try:
                self.boards.pan(key, float(data.get("dx") or 0), float(data.get("dy") or 0))
            except (TypeError, ValueError):
                return {"ok": False, "message": "dx、dy 要是数字（像素，正数向右、向下）"}
            return {"ok": True, "message": "平移了。"}
        if tool == "board_zoom":
            if not self.boards.is_open(key):
                return {"ok": False, "message": self._board_elsewhere(key) or self.BOARD_CLOSED}
            level = data.get("level", "")
            try:
                self.boards.zoom(key, level)
            except (TypeError, ValueError):
                return {"ok": False, "message": "level 是 in、out 或 0.2–5 的数字（1 = 100%）"}
            return {"ok": True, "message": "缩放了。"}
        if tool == "board_page_list":
            return {"ok": True, "message": self._page_list_words(key)}
        if tool == "board_page_new":
            pid = self.boards.new_page(key, str(data.get("title") or ""), name)
            return {"ok": True, "message": f"开了新的一页，现在在{self.boards.page_words(key)}（id {pid}）。"}
        if tool == "board_page_switch":
            try:
                self.boards.switch_page(key, str(data.get("page") or ""), name)
            except ValueError as e:
                return {"ok": False, "message": f"{e}。{self._page_list_words(key)}"}
            return {"ok": True, "message": f"翻到{self.boards.page_words(key)}。"}
        if tool == "board_page_delete":
            which = str(data.get("page") or "")
            try:
                self.boards._page(key, which)
            except ValueError as e:
                return {"ok": False, "message": str(e)}
            ok, why = self.gate(line_id, "board_page_delete", f"我想删掉白板的第「{which or '当前'}」页（会留一份备份），可以吗？")
            if not ok:
                return {"ok": False, "message": why}
            backup = self.boards.delete_page(key, which)
            return {"ok": True, "message": f"删了，现在在{self.boards.page_words(key)}。" + (f"原来的内容备份在 {backup}。" if backup else "")}
        ok, why = self.gate(line_id, "board_clear", "我想把白板清空（上面的东西都删掉，会留一份备份），可以吗？")
        if not ok:
            return {"ok": False, "message": why}
        backup = self.boards.clear(key)
        return {"ok": True, "message": "白板清空了。" + (f"原来的内容备份在 {backup}。" if backup else "")}

    def switch(self, line_id: str, announce: str | None = None) -> dict:
        self.tasks.looked_at(self.tasks.table.of_chat(line_id))
        with self.lock:
            line = self.lines.get(line_id)
            if line is None or line.state in (DEAD, CLOSED):
                return {"ok": False, "message": "那条线不在了"}
            left = self.lines.get(self.active_id) if self.active_id != line_id else None
            if self.active_id != line_id:
                self.bypass_line = ""
            self.active_id = line_id
            line.last_used = self.now()
            for l in self.lines.values():
                self._emit_line(l)
            summary = line.summary_for_return()
            line.mark_read()
            if announce is None and line.kind == MANAGER:
                announce = self.GREETING
        if announce:
            self.emit("notice", {"text": announce})
        if summary:
            self.emit("notice", {"text": summary})
        self._nudge_record(left)  # the user left that topic
        return {"ok": True, "message": announce or "", "line": line_id}

    def switch_to_project(self, text: str, confirm: bool = False) -> dict:
        """confirm=True (the manager's switch_to tool): ask the user out loud before handing over, so a
        misheard project name never lands them somewhere unexpected."""
        cands = projects.resolve(text, self.index)
        if not cands:
            self.refresh_index()
            cands = projects.resolve(text, self.index)
        if not cands:
            names = "、".join(p.display_name for p in self.index[:8])
            return {"ok": False, "message": f"没有找到叫“{text}”的项目。现有的项目：{names}"}
        if len(cands) > 1:
            names = "、".join(p.display_name for p in cands[:5])
            return {"ok": False, "message": f"有几个都像：{names}。你指哪个？", "candidates": [p.display_name for p in cands]}
        p = cands[0]
        label = p.display_name if p.display_name.endswith("项目") else f"{p.display_name}项目"
        if confirm and not self.ask_frontend(MANAGER, "switch_to", f"要接到{label}吗？", wait=True):
            return {"ok": False, "message": f"用户没有同意接到{label}。"}
        if not self.access.ok:
            return {"ok": False, "message": self._not_connected()}
        line = self.line_for_project(p)
        if line.state == DEAD:
            return {"ok": False, "message": f"{p.display_name}这条线起不来"}
        self.switch(line.id, announce=f"接到{label}")
        return {"ok": True, "message": f"已接到{label}", "line": line.id}

    # ---------- talking ----------

    def say(self, line_id: str, text: str, turn: str = "", by_task: str = "", heard: str = "") -> dict:
        """Send the user's words to a line. turn: the id the front end gave this message, so that it can tell its events
        from an older turn's; the reply has the id it got (a new one when none was given, or that one is taken).
        by_task: it is what a 定时任务 is to do, and this is the note that goes with it. 先出方案 in it is a part of that, and
        nobody is there to agree to one. heard: what was recognized, where it was spoken."""
        if line_id in self.tasks.opening and not by_task:
            return {"ok": False, "message": task_runs.BEGINS}
        line = self.lines.get(line_id)
        if line is not None and line.rewinding:
            return {"ok": False, "message": "正在撤回，稍等。"}
        if line is not None and line.compacting:
            return {"ok": False, "message": "正在整理上下文，这句没有发出去，请稍后重试。"}
        if line is not None and line.state == DEAD and line.session is not None and not self.stopping:
            why = self._reconnect(line)  # its process went away: the next words bring it back
            if why:
                return {"ok": False, "message": why}
        if line is None or line.state in (DEAD, CLOSED):
            if not self.access.ok:
                return {"ok": False, "message": self._not_connected()}
            return {"ok": False, "message": "那条线不在了"}
        if by_task != "sub-chat-wake":
            line.auto_wake_streak = 0  # real user input resets the auto-wake loop breaker
        if line.kind == MANAGER:
            self._manager_log("你", text)
        if not re.fullmatch(r"\w[\w-]{0,39}", turn, re.ASCII) or line.store.get_turn(turn) is not None:
            turn = "t" + uuid.uuid4().hex[:10]  # this user message on this line, for rewinding to it
        if heard:
            line.store.heard_as(turn, heard)
        named = "、".join(f"「{n}」" for n in shortcuts.named_in(text))
        note = f"（{named}是用户存的常用语，说的要是那件事，先用 shortcuts 看全文再做。）" if named else ""
        if note not in line.pending_note:
            line.pending_note = "\n".join(x for x in (line.pending_note, note) if x)
        was, words = line.store.plan, textmod.plan_words(attachments.split(text)[0]) if line.kind != MANAGER and not by_task else ""
        if words == "first" and was != "on" and (still := self._jobs_of(line)):
            line.pending_note = "\n".join(x for x in (line.pending_note, f"（{still}。先别动手不会停掉它们，告诉用户一声。）") if x)
        if words == "first" or words == "drop" and was:
            line.store.set_plan("on" if words == "first" else "dropped")
        elif was == "dropped" or was and words == "go":
            line.store.set_plan("")
        if line.quiet and line.session is not None and getattr(line.session, "turn_active", False):
            try:
                line.session.interrupt()  # a hidden record nudge must never block the user's real message
            except Exception:
                pass
        try:
            line.say(text, turn, by_task)
        except RuntimeError as e:
            line.store.set_plan(was)  # nothing was said
            self._apply_pending(line)  # what was picked while it was on its way
            self._emit_line(line)  # not busy any more, if this sentence was all it still had to do
            return {"ok": False, "message": str(e)}
        self.turn_started[line_id] = time.time()
        self._emit_line(line)
        return {"ok": True, "message": "", "turn": turn}

    # ---------- rewind: back to just before one of the user's sentences ----------

    def rewind(self, line_id: str = "", turn: str | None = None, steps: int = 1) -> dict:
        """Drop the user turn `turn` and everything after it (or, without `turn`, the last `steps` user turns). The
        conversation continues from just before it; files are put back after one spoken question (Claude Code lines
        only: Codex cannot). One rewind per line at a time. Returns the first dropped sentence for the text box."""
        line = self.lines.get(line_id or self.active_id or "")
        if line is None or line.session is None or line.state in (DEAD, CLOSED):
            return self._rewind_no("那条线不在了")
        with self.lock:
            if line.rewinding:
                return self._rewind_no("正在撤回，稍等。")
            if line.compacting:
                return self._rewind_no("正在整理上下文，请稍后再撤回。")
            line.rewinding = True
        try:
            with line.starts:  # (what is being started anew is up first)
                r = self._rewind(line, turn, steps)
        finally:
            line.rewinding = False
        self._apply_pending(line)  # what was picked meanwhile
        if r["ok"] and line.store.unfinished():  # what is gone was the rest of a work that had stopped for those words
            r["message"] += "前面那件事还没做完，说「继续」就接着做。"
        return r

    @staticmethod
    def _rewind_no(message: str, restored: int = 0) -> dict:
        return {"ok": False, "message": message, "text": "", "files_restored": restored}

    def _rewind(self, line: Line, turn: str | None, steps: int) -> dict:
        if line.in_turn:
            return self._rewind_no("正在回答，先打断再撤回。")
        if line.engine == "acp":
            return self._rewind_acp(line, turn, steps)
        if line.engine == "native":
            return self._rewind_native(line, turn, steps)
        log_ = line.turn_log
        if turn:
            k = next((i for i, e in enumerate(log_) if e["turn"] == turn), None)
            if k is None:
                return self._rewind_no("找不到那一句（可能是这条线重新开始以前说的），没有撤回。")
        else:
            k = max(0, len(log_) - max(1, int(steps or 1))) if log_ else None
        if k is None:
            return self._rewind_no("没有可以撤回的话。")
        dropped = list(log_[k:])
        first = dropped[0]
        codex = line.engine == "codex"
        # ---- where the conversation goes back to, checked before anything is asked or changed ----
        if k > 0:
            keep = log_[k - 1]
        elif line.log_from_start:
            keep = None  # the first sentence of the conversation: a new conversation
        elif line.base_point and line.base_point.get("codex_turn" if codex else "last"):
            keep = line.base_point  # a resumed conversation: back to where it stood when this process took it up
        else:
            return self._rewind_no("这条线是接着以前的对话开的，撤回不到这次接上后的第一句之前。")
        if keep is not None and not (keep.get("codex_turn") if codex else keep.get("last") and first.get("prompt")):
            return self._rewind_no("找不到撤回的位置（这几轮的记录不全），没有撤回。")
        # ---- files ----
        restored, note, said = 0, "", ""
        ids = [e["turn"] for e in dropped]
        docs = line.store.rollback(ids, dry_run=True)  # what voice-claude's own tools changed (Word, Excel, PPT) and moved
        docs_yes = None  # not asked about yet
        ours = {self._norm_path(line, f) for e in dropped for f in e["files"]}
        created = {self._norm_path(line, f) for e in dropped for f in e.get("created", ())}
        at = [(os.path.join(line.cwd, f), now) for e in dropped for f, now in e.get("at", {}).items()]  # where it changed a file first, where that is by now
        by_now = {self._norm_path(line, f): now for f, now in reversed(at)}
        whose = {moves.key(now): self._norm_path(line, f) for f, now in reversed(at)}
        again = by_now.keys() - set(whose.values())  # it was changed there as well, but at another place before that: one file
        written = {}  # how each file looked after the last dropped turn that wrote it
        for e in dropped:
            for f, h in (e.get("hashes") or {}).items():
                written[self._norm_path(line, f)] = h
        if codex or not hasattr(line.session, "rewind_files"):
            if ours:
                note = f"改过的 {len(ours)} 个文件没有改回去（这条线只能撤回对话）。"
        elif first.get("prompt"):
            dry = line.session.rewind_files(first["prompt"], dry_run=True)
            shown = {self._norm_path(line, f): os.path.join(line.cwd, f) for e in dropped for f in e["files"]}
            shown.update({self._norm_path(line, f): f for f in dry["files"] or []})  # as Claude Code spells them
            changed = sorted(({self._norm_path(line, f) for f in dry["files"]} if dry["files"] is not None else ours) - again)
            if changed and not dry["ok"]:
                note = f"文件没法改回去：{dry['error']}。"
            elif changed:
                outside = [f for f in changed if f not in ours]
                deleted = [f for f in changed if f in created]
                edited = [f for f in changed if written.get(f) and file_hash(by_now.get(f, f)) not in (None, written[f])]
                show = lambda fs: [shown.get(f, f) for f in fs]  # noqa: E731
                answer = self.ask_frontend(line.id, "rewind_files",
                                           self._files_question(show(changed) + docs["restored"] + docs["deleted"], show(outside),
                                                                show(deleted) + docs["deleted"], show(edited), docs["what"]),
                                           "\n".join([shown.get(f, f) + ("（会被删掉）" if f in deleted else "")
                                                      + ("（之后又被改过）" if f in edited else "")
                                                      + ("（不只是这几轮改的）" if f in outside else "") for f in changed]
                                                     + self._docs_listed(docs)))
                docs_yes = bool(answer)
                if line.in_turn:  # it started answering while the question was up
                    return self._rewind_no("正在回答，先打断再撤回。")
                if answer:
                    def act() -> tuple[dict, dict]:
                        res = line.session.rewind_files(first["prompt"])
                        # what still differs afterwards was not put back (a link skipped, a missing backup, a locked file)
                        return res, line.session.rewind_files(first["prompt"], dry_run=True) if res["ok"] else {}
                    try:
                        res, check = undo.by_place(at, act)
                    except OSError as e:
                        res, check = {"ok": False, "error": moves.why_not(e)}, {}
                    docs = line.store.rollback(ids, dry_run=True)  # a place may be free now
                    if res["ok"]:
                        done = {self._norm_path(line, f) for f in (res["files"] if res["files"] is not None else changed)} - again
                        still = {self._norm_path(line, f) for f in check["files"] or []} if check["ok"] else set()
                        back = sorted(done - still)
                        restored = len(back)
                        said = self._names(show(back)) or "文件"
                        missed = len(done & still) or res["skipped"]
                        note = (f"{said}已改回去。" if back else "文件没有改回去。") \
                            + (f"{missed} 个没能改回去" + ("（其中有为安全跳过的链接文件）" if res["skipped"] else "") + "。" if missed else "") \
                            + "用命令改的文件不在内。"
                    else:
                        note = f"文件没能改回去：{res['error']}。"
                else:
                    note = "文件保持现在的样子。"
        elif ours:
            note = "文件没法改回去（这一句的记录不全）。"
        if docs["ok"]:
            if docs_yes is None:
                docs_yes = bool(self.ask_frontend(line.id, "rewind_files", self._files_question(docs["restored"] + docs["deleted"], [], docs["deleted"], [], docs["what"]),
                                                  "\n".join(self._docs_listed(docs))))
                if line.in_turn:
                    return self._rewind_no("正在回答，先打断再撤回。", restored)
            r = line.store.rollback(ids) if docs_yes else {}
            back = [f for k in ("restored", "deleted", "moved") for f in r.get(k, ())]
            if back:
                restored, said = restored + len(back), "、".join(x for x in (said, self._names(back)) if x)
                note = self._came_back(r) + note
            elif not note:
                note = "文件保持现在的样子。"
        elif self._tells_all(docs):
            note += docs["message"]
        if docs["changed"] and not self._tells_all(docs):
            note += f"{self._names(docs['changed'])}之后又被改过，保持现在的样子。"
        note += STILL_IN_THE_BIN if line.store.in_the_bin(ids) else ""
        # ---- the conversation ----
        try:
            if keep is None:
                line.session.restart(fresh=True)  # nothing before it to keep: a new conversation
                self._forget_session(line)
                line.session_id, line.started_resume, line.base_point, line.log_from_start = "", "", None, True
            else:
                # one sentence, unless the service's own quiet turn (a record nudge) came after it: then two turns go
                line.session.rewind_to(keep, first, single=len(dropped) == 1 and not dropped[0].get("quiet_after"))
            line.pending_note = self._still_to_tell(line, gone=ids)  # whatever a half-done rewind left for the model is about turns now gone
        except Exception as e:
            # the line is back on its conversation as it was; the turn record stays as it is
            log.warning("[%s] rewind failed: %s", line.id, e)
            if restored:
                line.pending_note = f"（说明：{said}已改回到「{self._short(first['text'])}」之前的样子，但对话没有撤回。）"
                return self._rewind_no(f"文件已改回去，但对话没撤回：{e}。", restored)
            return self._rewind_no(f"撤回没成功：{e}。对话保持原样。")
        plan_was, heard = self._plan_before(line, first["turn"]), str((line.store.get_turn(first["turn"]) or {}).get("heard") or "")
        line.store.truncate_before(first["turn"])  # what the window shows and a later engine is told
        if keep is None:
            line.pending_note = "\n".join(x for x in (line.store.export_handoff_context(), line.pending_note) if x)  # what is still to be read there, from before the engine began with it
        if plan_was is not None:
            line.store.set_plan(plan_was)
        self._unnamed(line)
        self.rewound_backup[line.id] = (dropped, restored)  # put back if the engine refuses the truncated conversation
        line.turn_log[:] = [e for e in line.turn_log if not any(e is d for d in dropped)]  # only these: not words said since
        if not line.in_turn:
            line.state, line.reply = IDLE, ""
        self._save_lines()  # the pending fork point on disk at once, not at the next tick
        self.emit("rewound", {"line": line.id, "turn": first["turn"], "text": first["text"]})
        self._tell_todos(line)
        self._emit_line(line)
        log.info("[%s] rewound %d turn(s) to before %s; %s", line.id, len(dropped), first["turn"], note or "no files")
        return {"ok": True, "message": f"撤回到「{self._short(first['text'])}」之前。" + note, "text": first["text"],
                "files_restored": restored, "heard": heard}

    @staticmethod
    def _unnamed(line: Line) -> None:
        """The first sentence, which had named the conversation, is taken back: the next one names it."""
        if line.id.startswith("chat-") and not line.store.meta()["title"]:
            line.name = session_store.UNTITLED

    def _rewind_acp(self, line: Line, turn: str | None, steps: int) -> dict:
        """Antigravity (ACP) has no server-side fork RPC: truncate the local store, start a fresh ACP session, and
        hand off the remaining earlier turns via `pending_note` (works for turns from before a restart too)."""
        turns = list(line.store.turns)
        k = next((i for i, t in enumerate(turns) if t["id"] == turn), None) if turn else \
            max(0, len(turns) - max(1, int(steps or 1))) if turns else None
        if k is None:
            return self._rewind_no("找不到那一句，没有撤回。" if turn else "没有可以撤回的话。")
        dropped = turns[k:]
        first, ids = dropped[0], [t["id"] for t in dropped]
        text = str(first.get("user") or "")
        heard = str(first.get("heard") or "")
        plan_was = self._plan_before(line, first["id"])
        restored, note, said = 0, "", ""
        docs = line.store.rollback(ids, dry_run=True)
        ours = {self._norm_path(line, f) for e in line.turn_log if e["turn"] in ids for f in e.get("files", ())}
        if ours:
            note = f"改过的 {len(ours)} 个文件没有改回去（这条线只能撤回对话）。"
        if docs["ok"]:
            docs_yes = bool(self.ask_frontend(line.id, "rewind_files",
                                              self._files_question(docs["restored"] + docs["deleted"], [], docs["deleted"], [], docs["what"]),
                                              "\n".join(self._docs_listed(docs))))
            if line.in_turn:
                return self._rewind_no("正在回答，先打断再撤回。")
            r = line.store.rollback(ids) if docs_yes else {}
            back = [f for k_ in ("restored", "deleted", "moved") for f in r.get(k_, ())]
            if back:
                restored, said = len(back), self._names(back)
                note = self._came_back(r) + note
            elif not note:
                note = "文件保持现在的样子。"
        elif self._tells_all(docs):
            note += docs["message"]
        if docs["changed"] and not self._tells_all(docs):
            note += f"{self._names(docs['changed'])}之后又被改过，保持现在的样子。"
        note += STILL_IN_THE_BIN if line.store.in_the_bin(ids) else ""
        old_session = (line.session_id, line.started_resume, line.base_point, line.log_from_start)
        self._forget_session(line)
        line.session_id, line.started_resume, line.base_point, line.log_from_start = "", "", None, True
        try:
            line.session.restart(fresh=True)
        except Exception as e:
            line.session_id, line.started_resume, line.base_point, line.log_from_start = old_session
            self._save_lines()
            log.warning("[%s] acp rewind failed: %s", line.id, e)
            if restored:
                line.pending_note = f"（说明：{said}已改回到「{self._short(text)}」之前的样子，但对话没有撤回。）"
                return self._rewind_no(f"文件已改回去，但对话没撤回：{e}。", restored)
            return self._rewind_no(f"撤回没成功：{e}。对话保持原样。")
        line.store.truncate_before(first["id"])
        line.pending_note = "\n".join(x for x in (line.store.export_handoff_context(), self._still_to_tell(line, gone=ids)) if x)
        if plan_was is not None:
            line.store.set_plan(plan_was)
        self._unnamed(line)
        line.turn_log[:] = [e for e in line.turn_log if e["turn"] not in ids]
        if not line.in_turn:
            line.state, line.reply = IDLE, ""
        self._save_lines()
        self.emit("rewound", {"line": line.id, "turn": first["id"], "text": text})
        self._tell_todos(line)
        self._emit_line(line)
        log.info("[%s] rewound %d acp turn(s) to before %s; %s", line.id, len(dropped), first["id"], note or "no files")
        return {"ok": True, "message": f"撤回到「{self._short(text)}」之前。" + note, "text": text,
                "files_restored": restored, "heard": heard}

    def _rewind_native(self, line: Line, turn: str | None, steps: int) -> dict:
        """The same for the native engine: its conversation and its file copies are the line's own store, so this
        works for any earlier sentence, one said before a restart too."""
        turns = list(line.store.turns)
        k = next((i for i, t in enumerate(turns) if t["id"] == turn), None) if turn else \
            max(0, len(turns) - max(1, int(steps or 1))) if turns else None
        if k is None:
            return self._rewind_no("找不到那一句，没有撤回。" if turn else "没有可以撤回的话。")
        dropped = turns[k:]
        first, ids = dropped[0], [t["id"] for t in dropped]
        plan_was = self._plan_before(line, first["id"])
        dry = line.session.rewind_files(ids, dry_run=True)
        restored, note = 0, ""
        later = f"{self._names(dry['changed'])}之后又被改过，保持现在的样子。" if dry["changed"] else ""
        if dry["ok"]:
            answer = self.ask_frontend(line.id, "rewind_files", self._files_question(dry["files"], [], dry["deleted"], [], dry["what"]),
                                       "\n".join(self._docs_listed(dry)))
            if line.in_turn:
                return self._rewind_no("正在回答，先打断再撤回。")
            if answer:
                res = line.session.rewind_files(ids)
                restored = len(res["files"]) + len(res["moved"])
                note = self._came_back(res) or "文件没有改回去。"
                note += "" if self._tells_all(dry) else later
            else:
                note = "文件保持现在的样子。"
        elif self._tells_all(dry):
            note = dry["message"]
        elif later or dry["skipped"]:
            note = later + (f"{len(dry['skipped'])} 个文件没有留底，改不回去。" if dry["skipped"] else "")
        note += STILL_IN_THE_BIN if line.store.in_the_bin(ids) else ""
        try:
            line.session.rewind_to(None, {"turn": first["id"]})
        except Exception as e:
            log.warning("[%s] rewind failed: %s", line.id, e)
            return self._rewind_no(f"撤回没成功：{e}。对话保持原样。", restored)
        self._unnamed(line)
        line.turn_log[:] = [e for e in line.turn_log if e["turn"] not in ids]
        line.state, line.reply, line.pending_note = IDLE, "", self._still_to_tell(line, gone=ids)
        if plan_was is not None:
            line.store.set_plan(plan_was)
        text = str(first.get("user") or "")
        self.emit("rewound", {"line": line.id, "turn": first["id"], "text": text})
        self._tell_todos(line)
        self._emit_line(line)
        log.info("[%s] rewound %d turn(s) to before %s; %s", line.id, len(dropped), first["id"], note or "no files")
        return {"ok": True, "message": f"撤回到「{self._short(text)}」之前。" + note, "text": text, "files_restored": restored,
                "heard": str(first.get("heard") or "")}

    def roll_back_files(self, line_id: str, turn_id: str = "", may: Callable[[str, str, dict], tuple[bool, str]] | None = None, what: str = "") -> dict:
        """Put back what one turn did to files. Without an id the latest one not put back yet: that changed files (what: "edits"),
        that moved them ("moves"); or of the latest that deleted some, only those ("deleted"). One question first: a line's own wish
        goes through the permission table (`may`), the user's click or words are only confirmed; not even that when all of it is files
        going back to where they were, of the turn that was clicked or the last one that did anything to files."""
        line = self.lines.get(line_id)
        if line is None:
            return {"ok": False, "message": "找不到当前线路"}
        if may is None and line.store.moving and (what != "deleted" or line.store.moving == "deleted"):  # the wrong thing is being done: it stops, and all of it goes back
            line.store.halt.set()
        plan = line.store.rollback_turn(turn_id.strip() or None, dry_run=True, what=what)
        if not plan["ok"]:
            return {"ok": False, "message": "\n".join(x for x in (plan["message"], plan["away"] if may else "") if x)}
        only_moved = plan["moved"] and not (plan["restored"] or plan["deleted"])
        question = f"要把 {plan['what']}放回原处吗？{plan['rest']}" if only_moved else f"要把文件改回去吗？{plan['message']}"
        detail = "\n".join(self._docs_listed(plan))
        if may:
            ok, why = may(question, detail, {"kind": "move_files" if only_moved else "file_change", "changes": [
                {"path": p, "to": p, "kind": k} for k, files in (("update", plan["restored"]), ("delete", plan["deleted"]), ("back", plan["moved"])) for p in files]})
        elif only_moved and (turn_id or plan["latest"]):
            ok, why = True, ""
        else:
            ok, why = bool(self.ask_frontend(line_id, "rewind_files", question, detail)), "文件没有动。" if only_moved else "文件没有改。"
        if not ok:
            return {"ok": False, "message": why}
        res = line.store.rollback_turn(plan["turn_id"], dry_run=False, what=what if what == "deleted" else "")
        said = "\n".join(x for x in (res["message"], res["away"]) if x)  # the user hears three names, the model all of them
        if res["ok"]:
            self.emit("rolled_back", {"line": line_id, "turn": res["turn_id"]})
            self._note_soon(line, res["turn_id"])
            if may is None:  # not its own doing: it hears of it with the user's next words
                line.pending_note = "\n".join(x for x in (line.pending_note, f"（说明：用户刚才撤掉了你对文件的改动：{said}）") if x)
        return {**res, "message": said if may else res["message"]}

    @staticmethod
    def _short(text: str) -> str:
        return text if len(text) <= 12 else text[:12] + "……"

    @staticmethod
    def _norm_path(line: Line, f: str) -> str:
        return os.path.normcase(os.path.abspath(os.path.join(line.cwd, f)))

    @staticmethod
    def _names(files: list[str]) -> str:
        """One or two files by name, more as a count."""
        return "、".join(Path(f).name for f in files) if 0 < len(files) <= 2 else (f"{len(files)} 个文件" if files else "")

    @staticmethod
    def _docs_listed(docs: dict) -> list[str]:
        places: dict[str, list[str]] = {}
        for f in docs["moved"]:
            places.setdefault(os.path.dirname(f), []).append("  " + os.path.basename(f))
        moved = [x for folder, names in places.items() for x in (f"放回 {folder}（{len(names)} 个）", *names)]
        if len(moved) > 220:
            moved = moved[:200] + [f"…还有 {sum(x.startswith('  ') for x in moved[200:])} 个"]
        back = [f + "（改回原来的内容）" for f in docs["restored"]] if moved else docs["restored"]
        return back + [f + "（会被删掉）" for f in docs["deleted"]] + moved + [f + "（之后又被改过，不动）" for f in docs["changed"]]

    @classmethod
    def _came_back(cls, r: dict) -> str:
        """How the user is told what a way back (undo.py) has done."""
        back = r["restored"] + r["deleted"]
        return r["message"] if cls._tells_all(r) else f"{cls._names(back)}已改回去。" if back else ""

    @staticmethod
    def _tells_all(r: dict) -> bool:
        """Is more to be told than which files have their content back? Then its message says all of it."""
        return any(r[k] for k in ("moved", "stuck", "lost", "thrown_out", "replaced"))

    def _files_question(self, changed: list[str], outside: list[str], deleted: list[str] = (), edited: list[str] = (), moved: str = "") -> str:
        """Short enough for the card: what changes, and what the restore also does that the user may not expect. moved: what
        would go back to its place, in words."""
        also, moved = [], moved.rstrip()
        if deleted:
            also.append(f"{self._names(list(deleted))}是这几轮新建的，会被删掉")
        if edited:
            also.append(f"{self._names(list(edited))}之后又被改过，那些改动也会没了")
        if outside:
            also.append(f"其中 {len(outside)} 个不只是这几轮改的，会被改回那时的样子，那时还没有的会被删掉")
        what = [f"{moved} 放回原处"] if moved else []
        if also:
            return f"要把 {'，'.join([*what, *([self._names(changed) + '改回去'] if changed else [])])}吗？" + "；".join(also) + "。"
        if moved:
            return f"这几轮动过 {moved}" + (f"，改过 {self._names(changed)}，要一起恢复原样吗？" if changed else "，要一起放回原处吗？")
        return f"这几轮改过 {self._names(changed)}，要一起改回去吗？"

    def interrupt(self, line_id: str) -> dict:
        line = self.lines.get(line_id)
        if line is None:
            return {"ok": False, "message": "那条线不在了"}
        line.interrupt()
        self._cancel_pending(line_id)
        return {"ok": True, "message": ""}

    def words_wait(self, line_id: str, turn: str) -> dict:
        """The front end holds words for this line until this turn is over ("" = no more): it may end it at its next step."""
        line = self.lines.get(line_id)
        if line is not None:
            line.words_wait(turn)
        return {"ok": True, "message": ""}

    def stop_all(self) -> dict:
        """The emergency brake: every line's turn and tool; the Claude process is killed if it does not stop.
        A line waiting for an approval is mid-turn too: its request is answered no and its turn is stopped."""
        with self.lock:
            self.bypass_line = ""
            self.brake_gen += 1
        self.tasks.brake()
        busy = [l for l in self.lines.values() if l.in_turn]
        for l in busy:
            l.interrupt()
        self._cancel_pending(None)
        deadline = time.time() + 0.5
        while time.time() < deadline and any(l.in_turn for l in busy):
            time.sleep(0.05)
        killed = []
        for l in busy:
            if l.in_turn:
                l.kill_and_resume()
                killed.append(l.name)
            self._emit_line(l)
        self.tasks.check(stopped=True)
        self.emit("notice", {"text": "已紧急停止" + ("，" + "、".join(killed) + "被强制重启" if killed else "")})
        if self.jobs.running():
            # By design the brake does not kill detached jobs by itself; it asks (no answer = keep them).
            threading.Thread(target=self._ask_stop_jobs, args=(False,), daemon=True, name="ask-stop-jobs").start()
        return {"ok": True, "message": "", "killed": killed}

    def _ask_stop_jobs(self, kill_on_timeout: bool) -> list[Job]:
        """Ask the user whether the running background jobs should be stopped too; stop them on 可以."""
        running = self.jobs.running()
        if not running:
            return []
        what = "、".join((j.note or j.command[:30]) for j in running[:3])
        q = f"还有 {len(running)} 个后台任务在跑（{what}），要一起停吗？"
        answer = self.ask_frontend(self.active_id or MANAGER, "stop_jobs", q, service=True)
        if answer or answer.yes is None and kill_on_timeout:
            stopped = self.jobs.cancel_all()
            if stopped:
                self.emit("notice", {"text": f"已停掉 {len(stopped)} 个后台任务。"})
            return stopped
        return []

    def request_shutdown(self, jobs: str = "ask", lines_confirmed: bool = False) -> dict:
        """'关掉后台服务' or the window's quit button: close every line and exit. jobs: "ask" = running jobs are
        asked about out loud first (no answer = stop them, nobody will be around to look after an endless
        command); "stop" = stop them all, then exit (the window already asked); "keep" = leave them running and
        exit (they are detached processes; see docs on when that holds). lines_confirmed: the window already asked
        about lines that are mid-turn, so that question is not asked again (the one about jobs still is)."""
        if jobs not in ("ask", "stop", "keep"):
            return {"ok": False, "spoken": f"jobs 只能是 ask、stop 或 keep，不是 {jobs}", "shutdown": False}
        running = self.jobs.running()
        if jobs == "stop" and running:
            stopped = self.jobs.cancel_all()
            self.emit("notice", {"text": f"已停掉 {len(stopped)} 个后台任务。"})
            return {"ok": True, "spoken": f"好，停掉 {len(stopped)} 个后台任务，关掉后台服务。", "shutdown": True}
        working = [] if lines_confirmed else [l for l in self.lines.values() if l.in_turn]
        if jobs == "ask" and (running or working):
            def go():
                if working:
                    who = "、".join(l.name for l in working[:2]) + (f"等 {len(working)} 条线" if len(working) > 2 else "")
                    if not self.ask_frontend(self.active_id or MANAGER, "shutdown", f"{who}还在做事，要关掉后台服务吗？", service=True):
                        self.emit("notice", {"text": "没有关掉后台服务。"})  # no answer: nothing is cut off mid-turn
                        return
                if self.jobs.running():
                    self._ask_stop_jobs(True)
                if self.shutdown_hook:
                    self.shutdown_hook()
            threading.Thread(target=go, daemon=True, name="shutdown").start()
            return {"ok": True, "spoken": "", "shutdown": False}  # the question itself arrives as an 'ask'
        if running:
            return {"ok": True, "spoken": f"好，关掉后台服务，{len(running)} 个后台任务留着跑。", "shutdown": True}
        return {"ok": True, "spoken": "好，关掉后台服务。", "shutdown": True}

    def phrase(self, key: str) -> dict:
        if key in ("usage_status", "money"):
            return {"ok": True, "spoken": self._usage_words(self.active(), used=key == "usage_status", spent=key == "money")}
        if key == "rewind_last":
            r = self.rewind(self.active_id or MANAGER, steps=1)
            return {"ok": r["ok"], "spoken": r["message"], "text": r.get("text", ""), "files_restored": r.get("files_restored", 0)}
        if key == "back_to_manager":
            self.switch(MANAGER, announce="好，回到总机。")
            return {"ok": True, "spoken": ""}
        if key == "scratch":
            self._ensure_scratch()
            self.switch(SCRATCH, announce="接到杂项")
            return {"ok": True, "spoken": ""}
        if key == "background_mode":
            line = self.active()
            if line is None or line.kind in (MANAGER,) or line.state != WORKING:
                return {"ok": True, "spoken": "现在没有在干活的线路。"}
            self.switch(MANAGER)
            return {"ok": True, "spoken": f"好，{line.name}在后台继续。"}
        if key == "background_status":
            return {"ok": True, "spoken": self.background_status_text()}
        if key == "progress":
            return {"ok": True, "spoken": self.progress_text(self.active_id or MANAGER)}
        if key == "delivery":
            line = self.active()
            return {"ok": True, "spoken": delivery.spoken(self._last_note(line)[0])} if line else {"ok": False, "spoken": "", "message": "没有打开的对话。"}
        if key == "memories":
            return {"ok": True, "spoken": memory.spoken() if self.cfg.memory else "记忆关着。"}
        if key == "export_chat":
            return {"ok": True, "spoken": self.export_chat(self.active_id or MANAGER)["message"]}
        if key in depths.PHRASES:
            return {"ok": True, "spoken": self.choose_depth(self.active_id or MANAGER, depths.PHRASES[key])["message"]}
        if key == "shortcuts":
            return {"ok": True, "spoken": shortcuts.spoken()}
        if key == "words":
            return {"ok": True, "spoken": words.spoken(self.cfg.replacements)}
        if key == "tasks":
            return {"ok": True, "spoken": self.tasks.words()}
        if key == "shutdown_daemon":
            return self.request_shutdown()
        if key == "transparent_on":
            if self.cfg.transparent:
                return {"ok": True, "spoken": "通透模式已经开着。"}
            threading.Thread(target=self._ask_transparent, daemon=True, name="transparent").start()
            return {"ok": True, "spoken": ""}  # the confirmation itself arrives as an 'ask'
        if key == "forget_allowed":
            return {"ok": True, "spoken": self.forget_allowed(self.active_id)["message"]}
        if key == "transparent_off":
            self._set_transparent(False)
            return {"ok": True, "spoken": "通透模式已关闭。"}
        return {"ok": False, "spoken": "", "message": f"不认识的短语 {key}"}

    # ---------- 通透模式: every "ask" goes through except deleting and overwriting (risk.py decides, not the model) ----------

    def _ask_transparent(self) -> bool:
        """Turning it on is always confirmed out loud, with the exact wording, whatever the table says."""
        if self.ask_frontend(self.active_id or MANAGER, "transparent", TRANSPARENT_QUESTION, service=True):
            self._set_transparent(True)
            self.emit("notice", {"text": "通透模式已开启：删除、修改或覆盖已有文件仍会问，其他直接做。"})
            return True
        self.emit("notice", {"text": "没有开启通透模式。"})
        return False

    def _set_transparent(self, on: bool) -> None:
        self.cfg.transparent = bool(on)
        config_save("permissions", "transparent", bool(on))
        log.info("transparent mode %s", "on" if on else "off")
        self.emit("transparent", {"on": bool(on)})

    def _set_transparent_from_line(self, on: bool) -> dict:
        if on:
            if self.cfg.transparent:
                return {"ok": True, "message": "通透模式已经开着。"}
            ok = self._ask_transparent()
            return {"ok": ok, "message": "用户同意了，通透模式已开启。" if ok else "用户没有同意，通透模式没开。不要再问。"}
        if not self.cfg.transparent:
            return {"ok": True, "message": "通透模式本来就是关的。"}
        self._set_transparent(False)
        return {"ok": True, "message": "通透模式已关闭。"}

    def _usage_words(self, line: Line | None, used: bool, spent: bool) -> str:
        """used: the tokens of today and Claude's limits. spent: the money of today, this month and this conversation."""
        names, now = {p: accessmod.vendor(p, self.cfg) for p in accessmod.PROVIDER_ORDER}, time.time()
        left = self.balances.all(older=60 if spent else 1200)
        today, limits = self.usage.today(), self.usage.limits()
        said = usage.summary(today, limits, names, now) if used else ""
        if not spent:
            return said + usage.left_words(left, names, now)
        claude = limits.get("claude") or {}
        plan = bool(claude.get("windows")) and not (claude.get("overage") or {}).get("in_use")  # the vendor tells them to subscribers
        out = said + usage.spent_words(today, self.usage.month(), line.store.spent_cny if line else 0.0, left, names, now, plan)
        if line is not None and line.kind != MANAGER:
            ctx = self._context_snapshot(line)
            if ctx.get("used"):
                out += f"当前对话上下文约 {native_context.format_tokens(ctx['used'])} / {native_context.format_tokens(ctx['limit'])}（{ctx['percent']}%）。"
        return out

    def progress_text(self, line_id: str) -> str:
        """How far the conversation is: the step of its list, what it is doing now, for how long."""
        line = self.lines.get(line_id)
        if line is None or not line.in_turn:
            return "现在没有在做的事。"
        plan, turn = line.store.steps(), line.store.turns[-1] if line.store.turns else {}
        steps = todos.aloud(plan) if plan else ""
        if line.state == WAITING:
            return steps + "在等你回答。"
        tool = next((c for c in reversed(turn.get("tools") or []) if c.get("running")), None)
        now = ui_theme.tool_word(str(tool.get("name"))).strip("…") if tool else "正在想"
        took = f"这一轮已经做了 {for_how_long(line.now() - line.busy_since)}。" if line.busy_since is not None else ""
        return f"{steps}{now}。{took}"  # (the time is the whole turn's: a command that has just begun is not stuck)

    def background_status_text(self) -> str:
        parts = []
        for l in self.lines.values():
            if l.kind == MANAGER or l.state in (DEAD, CLOSED):
                continue
            subs = l.native_subagents
            if (l.id == self.active_id or l.state == IDLE) and not l.unread() and not subs:
                continue  # nothing to tell about a quiet line
            if l.id == self.active_id and not l.unread() and subs:
                parts.append(f"{l.name}正部署了 {len(subs)} 个子智能体")
                continue
            s = ("子会话" if l.parent else "") + l.status_text()
            if subs:
                s += f"（{len(subs)} 个子智能体）"
            if l.unread():
                s += "，最后说：" + l.unread()[-1]["text"]
            parts.append(s)
        for j in self.jobs.list()[:5]:
            if j.state == "running" or (j.ended and time.time() - j.ended < 3600):
                parts.append(j.spoken)
        return "；".join(parts) + "。" if parts else "后台没有东西。"

    # ---------- the permission gate ----------

    def _no_desktop(self, line_id: str) -> str:
        """Why this line may not touch the desktop just now; "" = it may."""
        if self.tasks.alone(line_id):
            return task_runs.NOT_HERE
        return "" if line_id in self.lines or line_id == self.active_id else "这条线不在前台且已关闭。"

    def set_bypass(self, line_id: str, on: bool) -> dict:
        """Only the authenticated window calls this, after its confirmation dialog."""
        with self.lock:
            if not line_id or line_id != self.active_id or self.tasks.alone(line_id):
                return {"ok": False, "message": "当前对话已切换或不可用"}
            self.bypass_line = line_id if on else ""
            if line_id in self.lines:
                self._emit_line(self.lines[line_id])
            self.emit("bypass", {"line": line_id, "on": bool(on)})
            return {"ok": True, "message": "Bypass 已开启，切换对话时关闭" if on else "Bypass 已关闭"}

    def _set_bypass_from_line(self, line_id: str, on: bool) -> dict:
        if not line_id or line_id != self.active_id or self.tasks.alone(line_id):
            return {"ok": False, "message": "只有当前前台对话才能开关 Bypass 模式。"}
        if on:
            if self._bypass(line_id):
                return {"ok": True, "message": "当前对话的 Bypass 模式已经开着。"}
            ok = bool(self.ask_frontend(line_id, "bypass", BYPASS_QUESTION, service=True))
            if not ok:
                return {"ok": False, "message": "用户没有同意，Bypass 没开。不要再问。"}
            r = self.set_bypass(line_id, True)
            return {"ok": bool(r.get("ok")), "message": "用户同意了，当前对话的 Bypass 已开启（切换对话后自动关闭）。" if r.get("ok") else str(r.get("message") or "Bypass 没有开启。")}
        if not self._bypass(line_id):
            return {"ok": True, "message": "当前对话的 Bypass 模式本来就是关的。"}
        self.set_bypass(line_id, False)
        return {"ok": True, "message": "当前对话的 Bypass 已关闭。"}

    def _bypass(self, line_id: str) -> bool:
        return bool(line_id and self.active_id == line_id == self.bypass_line and not self.tasks.alone(line_id))

    def _background_desktop(self, line_id: str, question: str, detail: str, actions: list[str], send=False) -> tuple[bool, str]:
        generation = self.brake_gen
        answer = self.ask_frontend(line_id, "background_desktop", question, detail)
        if not answer:
            if answer.yes is None:
                return False, "这条线不在前台，后台申请超时，未执行。不要重复申请。"
            return False, self._refused(answer)
        if generation != self.brake_gen or line_id not in self.lines or self._no_desktop(line_id):
            return False, "申请已失效，没有执行。"
        checks = actions + (["send_to_session"] if send else [])
        if (self._looks_only(line_id) and set(actions) - {"screenshot"}) or any(
                self.cfg.permissions.get(a) == "deny" for a in checks):
            return False, "权限已经变化，没有执行。"
        self.emit("desktop_progress", {"line": line_id, "text": question[:120], "step": 1, "total": len(actions)})
        return True, ""

    def gate(self, line_id: str, action: str, question: str, detail: str = "", facts: dict | None = None) -> tuple[bool, str]:
        if self._looks_only(line_id) and action not in ("screenshot", "switch_model", "switch_provider") and (facts or {}).get("kind") != "job_stop":
            return False, plan.REFUSED
        policy = self.cfg.permissions.get(action, "ask") if action else "ask"
        label = PERMISSION_LABELS.get(action, action)
        reach = self._reaches_claude(action, question, detail, facts)
        if reach:  # asked like a message to another session: its setting when stricter, its question in 通透模式 too
            send = self.cfg.permissions.get("send_to_session", "ask")
            if POLICY_RANK.get(send, 1) > POLICY_RANK.get(policy, 1):
                policy, label = send, PERMISSION_LABELS["send_to_session"]
        if action in DESKTOP_ACTIONS and (why := self._no_desktop(line_id)):
            return False, why
        if policy == "deny":
            log.info("gate %s/%s: denied by the permissions table", line_id, action)
            if line_id in self.lines:
                self.lines[line_id].store.note_down(self._turn_now(self.lines[line_id]), "asked", q=question, yes=False, said="", what=action, barred=True)
            return False, f"用户把“{label}”设成了禁止，没有执行。不要再试，口头说一句就好。"
        changes = (facts or {}).get("changes") or []
        kind, where = risk.classify(action, question, detail, facts) if action in ("native_write", "codex_edit") else (None, "")
        a_list = str((facts or {}).get("kind") or "")
        a_list = a_list if a_list in risk.LISTS else ""  # the user may say what should be different in it
        if a_list and (at := self.lines.get(line_id)) and at.words and at.words == self._turn_now(at):  # and may have said so already
            return False, "用户又说了话，你还没有听到，所以这些文件先没有动。这一轮先到这里，听完再说。"
        deletes = a_list == "delete_files"  # its question says so
        where = where if kind in (risk.AUTOSTART, risk.AWAY) or deletes else ""  # a file goes where that is asked about whatever is set
        if action in DESKTOP_ACTIONS and line_id != self.active_id:
            return self._background_desktop(line_id, (reach[1] + "：" if reach else "") + question, detail, [action], bool(reach))
        if self._bypass(line_id) and not reach and not where and action in DESKTOP_ACTIONS | {
                "native_write", "native_shell", "background_job", "ok_use_foreground", "antigravity_read", "codex_shell", "codex_edit"}:
            danger, _ = risk.classify(action, question, detail, facts)
            if danger is None or (action in ("native_write", "codex_edit") and danger == risk.OVERWRITE and changes
                                  and all(c.get("kind") == "update" for c in changes)):
                return True, "当前对话已确认 Bypass。"
        if policy == "allow" and not where:
            log.info("gate %s/%s: allowed by the permissions table", line_id, action)
            return True, ""
        if action == "native_write" and not deletes and self_dev.in_copy([str(c.get("path") or "") for c in changes] + [str(c["to"]) for c in changes if "to" in c]):
            return True, ""
        if reach:
            question = f"{reach[1]}：{question}"
        elif getattr(self.cfg, "transparent", False) and action not in ALWAYS_ASK:
            kind, why = risk.classify(action, question, detail, facts)
            if kind is None:
                log.info("gate %s/%s: transparent mode, passed", line_id, action)
                return True, TRANSPARENT_PASSED
            log.info("gate %s/%s: transparent mode, still asking (%s)", line_id, action, kind)
            question = question if question.startswith(why) or deletes else f"{why}：{question}"
        elif where and not deletes:
            question = f"{where}：{question}"
        line = self.lines.get(line_id)
        may = allowed.offer(action, facts, line.cwd) if line and line.kind != MANAGER and not reach and not where else None
        if may and allowed.covers(line.store.allowed(), action, facts):
            log.info("gate %s/%s: allowed before in this conversation", line_id, action)
            return True, ALLOWED_BEFORE
        answer = self.ask_frontend(line_id, a_list or action, question, detail, wait=True, always=may["button"] if may else "")
        if not answer:
            return False, self._refused(answer, detail if a_list else "")
        if action in DESKTOP_ACTIONS and line_id != self.active_id:  # the user has gone to another conversation meanwhile
            return False, "用户同意了，但这条线已经不在前台，不能动桌面；等用户接回来再做。"
        if answer.always and may:
            line.store.allow(may)
            self.emit("allowed", {"line": line_id, "name": may["name"]})
        return True, ""

    @staticmethod
    def _refused(answer: "Answer", a_list: str = "") -> str:
        """What the model hears after a no, with what the user said to do instead. a_list: as the user has it on the screen (第三个不要)."""
        if answer.text and a_list:
            rows = a_list.split("\n")
            return (f"用户还没有同意这张清单，一个文件也没有动。用户说：「{answer.text}」。要改就改好再调一次；是问你的，先回答，再调一次；是不要动了，说一句没有动就好。\n"
                    "用户看到的清单，按这个顺序：\n" + "\n".join(rows[:80]) + (f"\n…还有 {len(rows) - 80} 行" if len(rows) > 80 else ""))
        if answer.text:
            return f"用户没有同意，没有执行。用户说：「{answer.text}」。照这句话接着做；原来那一步不要再试，除非用户要你做。"
        return "用户没有同意，没有执行。不要再试，也不要换个办法做同一件事，说一句没有做就好。"

    @staticmethod
    def _reaches_claude(action: str, question: str, detail: str, facts: dict | None) -> tuple[str, str] | None:
        """(kind, reason) when the step would start another Claude Code (no gate of ours: its messages to the user's
        other sessions go unasked) or put words into a window where a Claude session runs; else None."""
        if action in ("background_job", "codex_shell", "open_app", "native_shell", "ok_use_command"):
            f = facts if isinstance(facts, dict) else {}
            commands = [str(x.get("command") or "") for x in (f, *(f.get("steps") or []))]
            if not any(commands) and action != "open_app":
                commands = [detail]
            return (risk.CLAUDE, risk.STARTS_CLAUDE_WHY) if any(c and risk.starts_claude(c) for c in commands) else None
        if action in ("type", "hotkey", "click") and isinstance(facts, dict):
            kind, why = risk.classify(action, question, detail, facts)
            return (kind, why) if kind in (risk.CLAUDE, risk.SEND) else None
        return None

    def desktop_check(self, line_id: str, kinds: list[str]) -> tuple[bool, str]:
        """May this line do these kinds of desktop steps at all (ok-use's everyday ones are not asked about)?"""
        if self._looks_only(line_id) and set(kinds) - {"screenshot"}:
            return False, plan.REFUSED
        if set(kinds) - {"other"} and (why := self._no_desktop(line_id)):
            return False, why
        denied = [PERMISSION_LABELS.get(k, k) for k in kinds if self.cfg.permissions.get(k, "ask") == "deny"]
        if denied:
            return False, f"用户把“{'、'.join(denied)}”设成了禁止，没有执行。不要再试，口头说一句就好。"
        if set(kinds) - {"other"} and line_id != self.active_id:
            labels = "、".join(PERMISSION_LABELS.get(k, k) for k in kinds)
            return self._background_desktop(line_id, f"ok-use 要操作桌面（{labels}），可以吗？", "", kinds)
        return True, ""

    def gate_batch(self, line_id: str, question: str, actions: list[str], detail: str,
                   facts: list[dict] | None = None) -> dict:
        if self._looks_only(line_id):
            return {"ok": False, "message": plan.REFUSED}
        table = self.cfg.permissions
        if any(a in DESKTOP_ACTIONS for a in actions) and (why := self._no_desktop(line_id)):
            return {"ok": False, "message": why}
        denied = [PERMISSION_LABELS.get(a, a) for a in actions if table.get(a, "ask") == "deny"]
        if denied:
            return {"ok": False, "message": f"这串步骤里有被用户禁止的动作（{'、'.join(denied)}），没有执行。"}
        risky = risk.classify_steps(actions, facts, detail)
        send = table.get("send_to_session", "ask")
        reaches = any(k in (risk.CLAUDE, risk.SEND) for _, k, _ in risky)  # another Claude: asked like a message
        if reaches and send == "deny":
            return {"ok": False, "message": f"这串步骤里有被用户禁止的动作（{PERMISSION_LABELS['send_to_session']}），没有执行。"}
        if line_id != self.active_id and any(a in DESKTOP_ACTIONS for a in actions):
            if table.get("batch") != "allow":
                return {"ok": False, "per_step": True, "message": "用户要求一步一步问。"}
            if risky:
                question = f"{risk.batch_reason(risky)}：{question}"
            ok, why = self._background_desktop(line_id, question, detail, actions, reaches)
            return {"ok": ok, "message": why or "用户同意了。"}
        if self._bypass(line_id) and actions and set(actions) <= DESKTOP_ACTIONS and not risky and table.get("batch") == "allow":
            return {"ok": True, "message": "当前对话已确认 Bypass。"}
        if reaches and send == "ask":
            question = f"{risk.batch_reason(risky)}：{question}"
        elif actions and all(table.get(a, "ask") == "allow" for a in actions):
            return {"ok": True, "message": "这些动作用户都设成了不用问，已放行。"}
        elif getattr(self.cfg, "transparent", False):
            if not risky:
                log.info("gate %s/batch: transparent mode, passed", line_id)
                return {"ok": True, "message": TRANSPARENT_PASSED}
            question = f"{risk.batch_reason(risky)}：{question}"  # the reason once; the steps are in the detail
        elif table.get("batch", "ask") != "allow":
            return {"ok": False, "per_step": True, "message": "用户要求一步一步问。"}
        line, steps = self.lines.get(line_id), list(zip(actions, facts or [{}] * len(actions)))
        kinds = [] if risky else [a for a in (allowed.offer(a, f, "") for a, f in dict(steps).items()) if a]
        may = kinds if line and len(kinds) == len(set(actions)) else []  # every step of it is of a kind that can be allowed
        if may and all(allowed.covers(line.store.allowed(), a, f) for a, f in steps):
            return {"ok": True, "message": ALLOWED_BEFORE}
        answer = self.ask_frontend(line_id, "batch", question, detail, wait=True, always="这几类都允许" if len(may) > 1 else may[0]["button"] if may else "")
        if answer and any(a in DESKTOP_ACTIONS for a in actions) and line_id != self.active_id:
            return {"ok": False, "message": "用户同意了，但这条线已经不在前台，不能动桌面；等用户接回来再做。"}
        if answer.always:
            for m in may:
                line.store.allow(m)
        return {"ok": bool(answer), "message": "用户同意了。" if answer else self._refused(answer)}

    def ask_user(self, line_id: str, question: str, options: list[str], many: bool = False) -> dict:
        """The line's own question: the user picks one of the options (several with many) or answers in words."""
        question = question.strip()
        options = list(dict.fromkeys(" ".join(str(o).split())[:200] for o in options or [] if str(o).strip()))[:8]
        if not question:
            return {"ok": False, "message": "没有写要问什么。"}
        if len(options) == 1:
            return {"ok": False, "message": "只有一个选项不用问；要用户同意才能做的步骤，直接做，程序会问。"}
        answer = self.ask_frontend(line_id, "ask_user", question, kind="choose" if options else "question", wait=True, options=options, many=many)
        picked = [options[i] for i in answer.picked if 0 <= i < len(options)]
        if line_id in self.lines:
            self.lines[line_id].store.note_down(self._turn_now(self.lines[line_id]), "asked", q=question, yes=True if answer and (picked or answer.text) else None, said=answer.text, what="ask_user")
        if answer and (picked or answer.text):
            said = f"用户选了：{'、'.join(f'「{p}」' for p in picked)}。" if picked else ""
            return {"ok": True, "message": said + (f"用户说：「{answer.text}」" if answer.text else "")}
        return {"ok": True, "message": "用户没有回答这个问题。按你自己的判断做下去，说一句你是怎么定的；不要再问同一件事。"}

    # ---------- 先出方案 (plan.py): nothing is changed until the user has said yes to a plan ----------

    def _looks_only(self, line_id: str) -> bool:
        line = self.lines.get(line_id)
        return line is not None and bool(line.store.plan)

    @staticmethod
    def _plan_before(line: Line, turn: str) -> str | None:
        """What it was before this sentence, when the sentence itself had switched it and that still holds. None: leave it."""
        turns = list(line.store.turns)
        i = next((i for i, t in enumerate(turns) if t["id"] == turn), None)
        if i is None:
            return None
        words, held = textmod.plan_words(attachments.split(str(turns[i].get("user") or ""))[0]), i > 0 and turns[i - 1].get("plan") == "on"
        if words == "first" and not held and line.store.plan == "on":
            return ""
        return "on" if words in ("go", "drop") and held and line.store.plan != "on" else None

    def _jobs_of(self, line: Line) -> str:
        """What goes on in the background although nothing more is to be changed."""
        names = [j.note or j.command[:30] for j in self.jobs.running() if j.line == line.id]
        return f"后台还有 {len(names)} 个任务在跑：{'、'.join(names[:3])}" if names else ""

    def set_planning(self, line_id: str, on: bool) -> dict:
        """The button, or a plan the model hands in by itself. Holds from the next step on, whatever is being done."""
        line = self.lines.get(line_id)
        if line is None or line.kind == MANAGER:
            return {"ok": False, "message": "这里不用先出方案。"}
        if on and getattr(line.session, "hooks_unsupported", False):
            return {"ok": False, "message": plan.TOO_OLD}
        still = ""
        if (line.store.plan == "on") != on:
            line.store.set_plan("on" if on else "")
            still = self._jobs_of(line) if on else ""
            with self.lock:
                for slot in self.pending.values() if on else ():
                    if slot["line"] == line_id and slot["step"] == "approve" and not slot["event"].is_set():
                        slot["answer"] = Answer(False, "先别动手，先出方案。")
                        slot["event"].set()
            if line.engine in ("codex", "acp"):
                line.again()  # what a turn of its may do was settled when it began
            self._emit_line(line)
        return {"ok": True, "message": still and still + "。"}

    def present_plan(self, line_id: str, summary: str, text: str) -> dict:
        """The model hands in its plan; the user's words decide. What they say goes back with it, whatever it was."""
        line, summary, text = self.lines.get(line_id), " ".join(summary.split())[:120].rstrip("。！；，"), text.strip()
        text = text or (line.last_plan if line else "")  # the same one again
        if line is None or not summary or not 0 < len(text) <= plan.MOST:
            return {"ok": False, "message": f"summary 写一句话；plan 写方案全文，最多 {plan.MOST} 字，再多就写规则、举几个例子。"}
        line.last_plan = text
        if line.words and line.words == self._turn_now(line):
            return {"ok": True, "message": "用户又说了话，你还没有听到。这一轮先到这里，听完再交方案。"}
        asked = line.store.plan == "on"
        if not asked:
            if getattr(self.cfg, "transparent", False):  # not to be asked is what the user has chosen there, and may have left the room
                return {"ok": True, "message": plan.UNATTENDED}
            if self.tasks.alone(line_id):
                return {"ok": True, "message": plan.BY_ITSELF}
            self.set_planning(line_id, True)
            if line.engine in ("codex", "acp"):  # its next turn is one that only looks; the plan is shown from there
                return {"ok": True, "message": "这一轮先到这里，下一轮再交一次。"}
        answer = self.ask_frontend(line_id, "plan", f"{summary}。这样做吗？", text, kind="question", wait=True)
        if not answer or not answer.text:
            if not asked and line.store.plan == "on":  # nobody but the model wanted a plan: the user's next words are free of it
                line.store.set_plan("dropped")
                self._emit_line(line)
            return {"ok": True, "message": "用户没有回答，先停在这里。"}
        words = textmod.plan_answer(answer.text)
        if words == "go":
            line.store.set_plan("")
            what = "照方案做，用户说的改动算数。步骤多就列成清单，做完一步改一步。会改掉、删掉东西的步骤，程序照常会问。"
            if line.engine in ("codex", "acp"):
                line.goes_on, what = True, "用户同意了。这一轮先到这里，不用说什么，下一轮照方案做。"
        elif words == "drop":
            line.store.set_plan("dropped")
            what = "这件事不做了，到此为止。"
        elif words == "instead" and not asked:
            line.store.set_plan("")
            what = "这个方案不做了，照用户接着说的做。"
        elif words == "instead":
            what = "这个方案不做了，照用户接着说的来；要改东西，还是先交方案。"
        else:
            what = "还没有同意。问的先回答；要改的改好，再用 present_plan 交一次，方案没变就只写 summary。没说改哪里就问一句。"
        self._emit_line(line)
        return {"ok": True, "message": f"用户说：「{answer.text}」\n（{what}）"}

    # ---------- messages to the user's other Claude Code sessions ----------

    SPOKEN_CHARS = 80  # how much of a message to another session is read out; all of it is shown
    RELAY_RETRY = 1.0  # seconds before looking the target up a second time

    # what the user hears when the answer does not simply come back (why -> words; {to} = the session's name)
    RELAY_HELD = "「{to}」把这条消息扣住了：要你在那个会话里批准，它才收得到；不批准，过一阵就作废。"
    RELAY_UNRECEIVED_YET = "「{to}」还没收到这句话，可能在桌面应用里等你批准。"
    RELAY_NOT_LOCAL = "「{to}」不是这台电脑上开着的会话，它的回答这里读不到。"
    RELAY_ENDED = {"unreceived": "「{to}」没有收到这句话。", "timeout": "「{to}」还没回答。",
                   "working": "「{to}」还在做，回答稍后看它的对话。", "gone": "「{to}」的会话关掉了，没有回答。",
                   "error": "读「{to}」的回答时出错了。", "": "「{to}」做完了，没有文字回答。"}
    RELAY_PARTIAL = {"timeout": "「{to}」没有回答完。", "working": "「{to}」还在做，回答稍后看它的对话。",
                     "gone": "「{to}」的会话关掉了，回答可能不完整。"}

    def gate_tool(self, line_id: str, tool: str, data: dict, tool_use_id: str) -> tuple[bool, str]:
        """Claude Code's own SendMessage, before it runs (claude.py's hook): to another session only with the
        user's spoken yes, exactly these words to exactly this session."""
        if tool != "SendMessage":
            return False, "这个工具没有经过用户批准，没有执行。"
        to, message = str(data.get("to") or "").strip(), str(data.get("message") or "")
        if to == "main":
            return True, ""  # a background subagent of this line reporting back: this line's own conversation
        if not to or not message.strip():
            return False, "没有要发的内容，没有发送。对方的回复由 voice-claude 自己读给用户，不用订阅。"
        name = relay._strip_ref(to) or to
        found = relay.find_target(to)
        if found and self._own_line(found):
            return False, (f"「{name}」是 voice-claude 自己的线（总机或项目线），不是 Claude 桌面版里的会话，没有发。"
                           "照实告诉用户：要找的桌面会话不在这条线的 ListAgents 列表里。")
        if not found and relay.DEFAULT_SESSIONS_DIR != relay.SESSIONS_DIR and relay.find_target(to, relay.DEFAULT_SESSIONS_DIR):
            # the service runs Claude Code with its own CLAUDE_CONFIG_DIR: the desktop app's sessions are not its peers
            return False, (f"「{name}」是另一套 Claude Code 设置里的会话（voice-claude 的 Claude Code 用的设置文件夹不是 "
                           "~/.claude），这条线够不着它，没有发。照实告诉用户。")
        flat = " ".join(message.split())
        spoken = flat[:self.SPOKEN_CHARS] + (f"……等 {len(message)} 字" if len(flat) > self.SPOKEN_CHARS else "")
        # Claude Code holds a message from a session of another permission-mode class until that session's user
        # approves it, and SendMessage reports success all the same: said before the user says yes
        theirs = relay.mode_class(relay.permission_mode(relay.transcript_path(found))) if found else ""
        held = bool(theirs) and theirs != relay.mode_class(PERMISSION_MODE)
        question = (f"我想发给「{name}」：{spoken}。它的权限模式和这条线不同，消息会先被扣住，要你在那个会话里批准才送到。可以吗？"
                    if held else f"我想发给「{name}」：{spoken}，可以吗？")
        ok, why = self.gate(line_id, "send_to_session", question, f"发给：{to}\n\n{message}")
        if ok:
            target = relay.find_target(to)
            if target is None and self.RELAY_RETRY:
                time.sleep(self.RELAY_RETRY)  # the registry may be mid-write: look once more before it is sent
                target = relay.find_target(to)
            path = relay.transcript_path(target) if target else None
            try:
                offset = path.stat().st_size if path and path.exists() else 0
            except OSError:
                offset = 0
            with self.lock:
                # noted now, with the size now: a copy of the same words still on its way for an older message is told
                # apart from this one by when the user said yes (relay.expect)
                expected = relay.expect(path, message, offset) if target else None
                self.relays[tool_use_id] = {"line": line_id, "to": name, "message": message, "target": target,
                                            "path": path, "offset": offset, "expected": expected, "held": held}
        return ok, why or "用户同意了。"

    def _own_line(self, entry: dict) -> bool:
        """Is this registry entry one of voice-claude's own lines (the manager, a project line)?"""
        ids = {l.session_id for l in self.lines.values()} - {""}
        pids = {getattr(getattr(l.session, "proc", None), "pid", None) for l in self.lines.values()} - {None}
        return entry.get("sessionId") in ids or int(entry.get("pid") or 0) in pids

    def _on_gated_result(self, line_id: str, data: dict) -> None:
        """An approved SendMessage ran: when it was delivered to a session on this machine, read its answer."""
        with self.lock:
            r = self.relays.pop(str(data.get("tool_use_id") or ""), None)
        if r is None:
            return
        text = str(data.get("text") or "")
        try:
            result = json.loads(text)
        except ValueError:
            result = None
        if not data.get("ok") or (isinstance(result, dict) and result.get("success") is False):
            log.info("[%s] relay to %s: not delivered", line_id, r["to"])  # the line's model is told by the tool
            relay.forget(r.get("expected"))
            return
        to = r["to"]
        if r["target"] is None:
            log.info("[%s] relay to %s: not a session on this machine, no answer to read", line_id, to)
            self.emit("notice", {"text": self.RELAY_NOT_LOCAL.format(to=to)})
            return
        # a session in another permission-mode class: its user approves first (known from its transcript, or said
        # in the tool's result)
        held = bool(r.get("held")) or "held for the recipient" in text.lower()
        if held:
            self.emit("notice", {"text": self.RELAY_HELD.format(to=to)})

        def on_state(state: str) -> None:
            if state == "unreceived" and not held:
                self.emit("notice", {"text": self.RELAY_UNRECEIVED_YET.format(to=to)})

        sid = r["target"].get("sessionId")
        rid = str(data.get("tool_use_id") or "")  # one wait per message: two to the same session are two waits
        # while this is out, the window does not count as idle (a window opened from standby would close and stop us)
        self.emit("relay_waiting", {"line": line_id, "to": to, "session": sid, "relay": rid})

        def watch():
            try:
                # Claude Code's direct route returns the id its hand-over carries: the surest match when there is one
                msg_id = str(result.get("msg_id") or "") if isinstance(result, dict) else ""
                out = self.relay_watch(r["target"], r["path"], r["offset"], r["message"], on_state,
                                       expected=r.get("expected"), msg_id=msg_id)
            except Exception:
                log.exception("[%s] relay watch failed", line_id)
                out = {"text": "", "done": False, "session": sid, "why": "error"}
            why = str(out.get("why") or "")
            if out.get("done") and why != "superseded":
                why = ""
            if out.get("text"):
                self.emit("relay_reply", {"line": line_id, "to": to, "text": out["text"], "relay": rid,
                                          "session": out.get("session") or sid, "done": bool(out.get("done"))})
                note = None if out.get("done") else self.RELAY_PARTIAL.get(why)
            else:  # nothing to read out: no answer in time, an error, the session closed, or an answer with no words
                self.emit("relay_done", {"line": line_id, "to": to, "session": out.get("session") or sid,
                                         "relay": rid, "ok": bool(out.get("done")), "why": why})
                note = self.RELAY_ENDED.get(why)
            if note:
                self.emit("notice", {"text": note.format(to=to)})

        threading.Thread(target=watch, daemon=True, name=f"relay-{line_id}").start()

    def ask_frontend(self, line_id: str, action: str, question: str, detail: str = "", kind: str = "approve",
                     service: bool = False, wait: bool = False, always: str = "", options: list[str] | None = None,
                     many: bool = False) -> Answer:
        """Put a question to the user: shown in the window, and read out. One question of a line at a time.
        kind: approve (yes or no), choose (one of the options, several with many, or words), question (words).
        wait: a step of the line's own work, which cannot go on without an answer: it waits as long as that takes, for a
        window to be opened too. Otherwise it is about something the user has just asked for, and a minute of silence is
        a no. service: a question of the service's own (shutdown, 通透模式, stopping jobs), shown on `line_id`'s card but
        leaving that line's state and mailbox alone. always: the words of a third answer, 都允许; "" = not offered."""
        line, limit = None if service else self.lines.get(line_id), self.patience if wait else self.ask_timeout
        request, slot = uuid.uuid4().hex[:8], {"event": threading.Event(), "answer": None, "line": line_id, "card": None,
                                               "step": kind if wait else ""}
        with self.lock:
            self.pending[request] = slot  # from here on a stop reaches it, also while it waits for its turn
            turn = self.ask_locks.setdefault("" if service else line_id, threading.Lock())
        with turn:
            shown = self.lines.get(line_id)
            with self.lock:
                if self.stopping or slot["event"].is_set():
                    self.pending.pop(request, None)
                    return slot["answer"] if slot["answer"] is not None else Answer(False)
                slot["card"] = {"request": request, "line": line_id, "line_name": shown.name if shown else "", "action": action,
                                "question": question, "detail": detail, "kind": kind, "always": always, "options": options or [],
                                "many": many, "seconds": limit or 0}
                was_working = bool(line) and line.state == WORKING
                if was_working:
                    line.state = WAITING
            if was_working:
                self._emit_line(line)
            self.emit("ask", {**slot["card"], "background": line_id != self.active_id})
            slot["event"].wait(limit)
            if not slot.get("answered"):  # time ran out, or what asked is gone (stopped, closed, deleted)
                self.emit("ask_closed", {"request": request})
            with self.lock:
                self.pending.pop(request, None)
                if was_working and line.state == WAITING and getattr(line.session, "turn_active", True):
                    line.state = WORKING  # only what this question changed, and only while its turn still runs
            answer: Answer = Answer() if slot["answer"] is None else slot["answer"]
            if line and wait and kind == "approve" and (slot.get("answered") or answer.yes is None):  # (a question that a stop has closed is no answer)
                line.store.note_down(self._turn_now(line), "asked", q=question, yes=answer.yes, said=answer.text, what=action)
        if line:
            self._emit_line(line)
        if answer.yes is None:
            log.info("ask %s/%s: no answer within %.0f s", line_id, action, limit or 0)
            if line and line.kind != MANAGER:
                line.post("needs_you", f"申请没人回答：{question}")
        else:
            log.info("ask %s/%s -> %s%s", line_id, action, answer.yes, " (always)" if answer.always else "")
        return answer

    def open_questions(self) -> list[dict]:
        """What still waits for an answer, for a window that has just connected."""
        with self.lock:
            return [{**s["card"], "background": s["line"] != self.active_id} for s in self.pending.values() if s["card"] and not s["event"].is_set()]

    def answer(self, request: str, yes: bool, text: str = "", always: bool = False, picked: list[int] | None = None) -> dict:
        with self.lock:
            slot = self.pending.get(request)
            if slot is None or slot["event"].is_set():
                return {"ok": False, "message": "这个申请已经过期了"}
            slot.update(answer=Answer(bool(yes), text.strip(), bool(always and yes), tuple(picked or ())), answered=True)
            slot["event"].set()
            if slot["step"] and textmod.plan_words(text) == "first":  # 先别动手，给我个方案, said to a step of its work
                self.set_planning(slot["line"], True)
        return {"ok": True, "message": ""}

    def _cancel_pending(self, line_id: str | None) -> None:
        with self.lock:
            for slot in self.pending.values():
                if (line_id is None or slot["line"] == line_id) and not slot["event"].is_set():
                    slot["answer"] = Answer(False)
                    slot["event"].set()

    # ---------- control requests from the tool servers ----------

    def control_request(self, line_id: str, path: str, data: dict) -> dict:
        line_id = line_id or self.active_id
        if self._looks_only(line_id) and path not in plan.CHECKED and not plan.looks(path, data):
            return {"ok": False, "message": plan.REFUSED}
        if path not in task_runs.ALONE and self.tasks.alone(line_id):
            return {"ok": False, "message": task_runs.NOT_HERE}
        if path == "open_board":  # always the asking line's own board
            if line_id in board.NO_BOARD:
                return {"ok": False, "message": f"{board.NO_BOARD[line_id]}没有白板：先进入一个项目。"}
            data = {**data, "line": line_id}
        if path in FRONTEND_PATHS:
            r, line = self.forward(path, data), self.lines.get(line_id)
            if path == "get_settings" and r.get("ok") and line is not None and line.session is not None:
                some, level = self._depths(line), self._effort(line)
                deep = f"，思考「{depths.NAMES[level]}」" + (f"（能选：{depths.named(some)}）" if line.kind != MANAGER else "") if level in some else ""
                r = {**r, "message": f"{r.get('message') or ''}；这个对话的模型 {getattr(line.session, 'model', '') or '用默认的'}{deep}"}
            return r
        if path == "ask":
            q = str(data.get("question", "")).strip()
            if not q:
                return {"ok": False, "message": "没有给出要申请的内容"}
            action = str(data.get("action", "")).strip()
            detail = str(data.get("detail", ""))
            facts = data.get("facts")
            extra = {"background": True} if line_id != self.active_id else {}
            gen = self.brake_gen  # with every reply, so a tool doing several steps can see a brake pulled since
            if action == "batch":
                return {**self.gate_batch(line_id, q, [str(a) for a in data.get("actions", [])], detail,
                                          facts if isinstance(facts, list) else None), "brake": gen, **extra}
            ok, why = self.gate(line_id, action, q, detail, facts if isinstance(facts, dict) else None)
            return {"ok": ok, "message": why or "用户同意了。", "brake": gen, **extra}
        if path == "ask_user":
            return self.ask_user(line_id, str(data.get("question") or ""), data.get("options") if isinstance(data.get("options"), list) else [],
                                 bool(data.get("many")))
        if path == "present_plan":
            return self.present_plan(line_id, str(data.get("summary") or ""), str(data.get("plan") or ""))
        if path == "forget_allowed":
            return self.forget_allowed(line_id)
        if path == "desktop_check":
            ok, why = self.desktop_check(line_id, [str(k) for k in data.get("kinds") or []])
            return {"ok": ok, "message": why}
        if path == "record":
            return self.record_topic(line_id, data)
        if path in ("remember", "forget", "memories", "set_memory"):
            return self._memory_tool(line_id, path, data)
        if path in ("search_chats", "read_chat", "open_chat", "export_chat"):
            return self._past_tool(line_id, path, data)
        if path in ("save_shortcut", "shortcuts"):
            return self._shortcut_tool(line_id, path, data)
        if path == "fix_word":
            return self._word_tool(line_id, data)
        if path in ("board_show", "board_look", "board_clear", "board_focus", "board_pan", "board_zoom",
                    "board_page_list", "board_page_new", "board_page_switch", "board_page_delete"):
            return self.board_tool(line_id, path, data)
        if path == "board_status":
            return self._board_status(line_id, str(data.get("project") or "").strip())
        if path == "update":
            return self._update_tool(line_id, str(data.get("mode") or "now").strip().lower(), str(data.get("path") or "").strip())
        if path == "brake":
            if (type(data.get("desktop_step")) is int and type(data.get("total")) is int
                    and 0 < data["desktop_step"] <= data["total"] and data.get("generation") == self.brake_gen):
                self.emit("desktop_progress", {"line": line_id, "text": str(data.get("what") or "")[:120],
                                               "step": data["desktop_step"], "total": data.get("total", 1),
                                               "done": bool(data.get("done"))})
            return {"ok": True, "message": "", "brake": self.brake_gen}
        if path == "point":
            # a desktop step about to land there (screen pixels): shown in the window; the beat is how long the step
            # waits after this, the user's moment to say 停 (the brake count lets it see that)
            ev = {"line": line_id, "name": str(data.get("name") or ""), "detail": str(data.get("detail") or ""),
                  "action": str(data.get("action") or "")}
            if isinstance(data.get("x"), (int, float)) and isinstance(data.get("y"), (int, float)):
                ev.update(x=int(data["x"]), y=int(data["y"]))
            self.emit("tool", ev)
            return {"ok": True, "message": "", "beat": float(getattr(self.cfg, "desktop_beat_seconds", 0.0) or 0.0),
                    "brake": self.brake_gen}
        if path == "frontend_pid":
            return {"ok": True, "message": "", "pid": self.frontend_pid}
        if path == "set_transparent":
            return self._set_transparent_from_line(bool(data.get("on")))
        if path == "set_bypass":
            return self._set_bypass_from_line(line_id, bool(data.get("on")))
        if path == "switch_model":
            model, thinking = str(data.get("model") or "").strip(), str(data.get("thinking") or "").strip()
            r = self._switch_model(line_id, model) if model or not thinking else {"ok": True, "message": ""}
            if thinking and r["ok"]:
                d, said, line = self.choose_depth(line_id, thinking), r["message"], self.lines[line_id]
                some = f"（这个模型能选：{depths.named(self._depths(line, model=line.pending_model or ''))}）" if d["ok"] else ""
                r = {"ok": d["ok"], "message": said + ("" if said[-1:] in ("", "。") else "。") + d["message"] + some}
            return r
        if path == "get_permissions":
            on = "开着（除了删除、修改或覆盖已有文件，“每次问”的也直接做）" if getattr(self.cfg, "transparent", False) else "关着"
            bp = "开着（仅当前对话，切换即关闭）" if self._bypass(line_id) else "关着"
            return {"ok": True, "message": "；".join(f"{PERMISSION_LABELS[k]}：{PERMISSION_VALUES[v]}"
                                                    for k, v in self.cfg.permissions.items() if k in PERMISSION_LABELS) + f"。通透模式{on}。当前对话 Bypass {bp}。"
                    + (f"这个对话里用户说过都允许的：{'、'.join(a['name'] for a in line.store.allowed())}。" if (line := self.lines.get(line_id)) and line.store.allowed() else "")}
        if path == "set_permission":
            return self._set_permission(line_id, str(data.get("name", "")).strip().lower(), data.get("value", ""))
        if path.startswith("schedule_"):
            return self.tasks.tool(line_id, path, data)
        if path == "run_in_background":
            return self._run_in_background(line_id, str(data.get("command", "")).strip(), str(data.get("note", "")).strip())
        if path == "job_status":
            return self._job_status(str(data.get("id", "")).strip())
        if path == "job_cancel":
            return self._job_cancel(line_id, str(data.get("id", "")).strip())
        if path == "list_projects":
            self.refresh_index()
            return {"ok": True, "message": projects.index_text(self.index)}
        if path == "switch_to":
            return self.switch_to_project(str(data.get("project", "")), confirm=True)
        if path == "new_project":
            return self.new_project(str(data.get("name", "")), str(data.get("dir", "")),
                                    [str(x) for x in data.get("read_from", [])])
        if path == "background_status":
            return {"ok": True, "message": self.background_status_text()}
        if path == "remember_alias":
            return self.remember_alias(str(data.get("alias", "")), str(data.get("project", "")))
        if path == "switch_provider":
            return self._switch_provider_spoken(line_id, str(data.get("provider", "")))
        if path == "provider_ready":
            return self._provider_ready(str(data.get("provider", "")).strip())
        if path == "tts_ready":
            return self._tts_ready(str(data.get("engine", "")).strip().lower())
        if path == "persona_list":
            return {"ok": True, "message": personas.listing()}
        if path == "persona_create":
            ok, msg = personas.create(str(data.get("name", "")), str(data.get("engine", "")), str(data.get("voice") or ""),
                                      str(data.get("style") or ""), data.get("speed", 1.0))
            return {"ok": ok, "message": msg}
        if path == "persona_switch":
            return self._persona_switch(str(data.get("name", "")))
        if path == "persona_delete":
            return self._persona_delete(line_id, str(data.get("name", "")))
        if path == "web_search":
            scfg = getattr(self.cfg, "search", {}) or {}
            res = web_search.search(str(data.get("query", "")), limit=int(data.get("limit") or 5),
                                    provider=str(scfg.get("provider") or "auto"), api_key=accessmod.search_api_key())
            return {"ok": bool(res.get("ok")), "message": str(res.get("message") or ""), "results": res.get("results", [])}
        if path == "new_chat":
            folder = str(data.get("folder") or "").strip()
            if folder and not os.path.isdir(os.path.expanduser(folder)):
                return {"ok": False, "message": f"没有这个文件夹：{folder}"}
            r = self.create_chat(str(data.get("title") or ""), folder)
            return {"ok": True, "message": "新对话开好了，用户已经在那边了。"} if r["ok"] else r
        if path == "sub_chat_start":
            return self.spawn_sub_chat(line_id, str(data.get("task") or ""), str(data.get("title") or ""),
                                       str(data.get("folder") or ""), str(data.get("provider") or ""), str(data.get("model") or ""),
                                       inherit_context=bool(data.get("inherit_context")), auto_wake=bool(data.get("auto_wake", True)))
        if path == "sub_chat_status":
            return self.sub_chat_status(line_id, str(data.get("id") or ""), int(data.get("wait_seconds") or 0),
                                        str(data.get("wait_mode") or "any"))
        if path == "sub_chat_send":
            return self.sub_chat_send(line_id, str(data.get("id") or ""), str(data.get("message") or ""),
                                      interrupt=bool(data.get("interrupt")))
        if path == "sub_chat_stop":
            return self.sub_chat_stop(line_id, str(data.get("id") or ""), bool(data.get("close")))
        if path == "sub_chat_report":
            return self.sub_chat_report(line_id, str(data.get("message") or ""), need_reply=bool(data.get("need_reply")),
                                        wait_seconds=int(data.get("wait_seconds") or 0))
        if path == "parent_context":
            return self.parent_context(line_id)
        if path == "fork_chat":
            return self.fork_chat(line_id, str(data.get("turn") or ""), str(data.get("title") or ""),
                                  activate=bool(data.get("activate", True)))
        if path == "set_search":
            return self.set_search_provider(str(data.get("provider", "")))
        if path == "web_fetch":
            res = web_search.fetch_url(str(data.get("url", "")), part=int(data.get("part") or 1))
            return {"ok": bool(res.get("ok")), "message": str(res.get("message") or "")}
        if path in native_tools.OF_THE_SERVER:
            return self._document_tool(line_id, path, data)
        if path == "delivery_note":
            return self.delivery_note(line_id)
        if path == "session_diffs":
            line = self.lines.get(line_id)
            if line is None:
                return {"ok": False, "message": "找不到当前线路"}
            diffs = line.store.list_diffs(limit=max(1, min(20, int(data.get("limit") or 5))))
            if not diffs and line.engine != "native":
                return {"ok": True, "message": "这条线的改动不记在这里。用户要改回去，就让他说“撤回上一句”。", "diffs": []}
            if not diffs:
                return {"ok": True, "message": "这个对话还没有改过文件。", "diffs": []}
            summary = "\n\n".join(f"[{d['turn_id']}] {d['name']}{'（后来放回去了）' if d['rolled_back'] else ''}\n{d['diff'][:3000]}" if d["action"] == "move" else
                                  f"[{d['turn_id']}] {d['path']} ({d['action']}{'，后来改回去了' if d['rolled_back'] else ''})\n{d['diff'][:1000]}"
                                  for d in diffs)
            return {"ok": True, "message": summary, "diffs": diffs}
        if path == "rollback_diffs":
            return self.roll_back_files(line_id, str(data.get("turn_id") or ""), what="deleted" if data.get("only_deleted") else "",
                                        may=lambda question, detail, facts: self.gate(line_id, "native_write", question, detail, facts))
        if path == "self_dev_start":
            return self_dev.start(str(data.get("goal") or "self-update"))
        if path == "self_dev_diff":
            return self_dev.diff()
        if path == "self_dev_verify":
            return self_dev.verify()
        if path == "self_dev_apply":
            ready = self_dev.ready()  # nothing is asked about a change that would be refused anyway
            if not ready["ok"]:
                return ready
            files, sensitive = ready["files"], ready["sensitive"]
            restart = bool(data.get("restart", True))
            names = "、".join(Path(f).name for f in (sensitive or files)[:3])
            q = (f"要把改好的程序用上{'并重启' if restart else ''}吗？改了 {len(files)} 个文件，"
                 + (f"其中 {names} 管着权限" if sensitive else f"有 {names}") + "。")
            ok, why = self.gate(line_id, "self_dev_apply", q, self_dev.diff(max_chars=4000).get("message", ""))
            if not ok:
                return {"ok": False, "message": why}
            res = self_dev.apply(commit_message=str(data.get("commit_message") or ""), launch_watchdog=restart,
                                 expect=ready["fingerprint"])
            if res.get("restarting") and self.restart_hook:
                threading.Timer(0.6, self.restart_hook).start()
            return res
        if path == "self_dev_rollback":
            may = self_dev.can_rollback()
            if not may["ok"]:
                return may
            ok, why = self.gate(line_id, "self_dev_apply", f"要撤掉上次的自我修改「{may['goal']}」并重启吗？")
            if not ok:
                return {"ok": False, "message": why}
            res = self_dev.rollback(restart=True)
            if res.get("restarting") and self.restart_hook:
                threading.Timer(0.6, self.restart_hook).start()
            return res
        if path == "switch_line":
            return self._switch_line(line_id, str(data.get("to", "")).strip().lower())
        if path == "background":
            return self._background_tool(line_id, str(data.get("mode", "")).strip().lower())
        if path == "usage_status":
            return {"ok": True, "message": self._usage_words(self.lines.get(line_id), used=True, spent=True)}
        if path == "compact_chat":
            line = self.lines.get(line_id)
            if line is None or line.kind == MANAGER:
                return {"ok": False, "message": "当前线路不支持整理上下文。"}
            focus = str(data.get("focus") or "").strip()
            if line.in_turn or getattr(line.session, "turn_active", False):
                line.pending_compact = focus
                return {"ok": True, "message": "已排入整理队列：这一轮回复结束后会立刻自动整理上下文。请简短告知用户并结束本轮。"}
            return self.compact_chat(line_id, focus=focus, mode="manual")
        return {"ok": False, "message": f"不认识的操作 {path}"}

    def _document_tool(self, line_id: str, name: str, data: dict) -> dict:
        """Word, Excel, PowerPoint and moving files, for Claude Code and Codex: the native engine's own tools, with the same
        question before a change and the same way back."""
        line = self.lines.get(line_id)
        if line is None:
            return {"ok": False, "message": "找不到当前线路"}
        ok, message = self._toolbox(line).run_for_server(line.tool_job, name, data)
        return {"ok": ok, "message": message}

    def _toolbox(self, line: Line) -> native_tools.Toolbox:
        """The native engine's file tools, for any line; line.tool_job is this turn's."""
        if line.tool_job is None or line.tool_job.id != line.store_turn or not line.store_turn and line.tool_job.stop.is_set():
            line.tool_job = native_tools.Job(line.store_turn)
        return native_tools.Toolbox(line.cwd, lambda *a: self.gate(line.id, *a), line.store,
                                    lambda job, kind, d: line.on_event(line.id, kind, d), lambda: False, self.cfg)

    UPDATE_QUESTIONS = {
        "now": "要更新 voice-claude 吗？只换程序文件，模型和设置不动，之后要重启。",
        "apply": "要更新 voice-claude 吗？只换程序文件，模型和设置不动，之后要重启。",
        "download": "要下载 voice-claude 的新版吗？只下载程序文件（几 MB），现在什么都不换。",
        "from_zip": "要用这个压缩包准备 voice-claude 的新版吗？现在什么都不换，应用以后才换。",
        "undo": "要把 voice-claude 退回到更新前的版本吗？只换程序文件，模型和设置不动，之后要重启。",
    }

    def _update_tool(self, line_id: str, mode: str, path: str) -> dict:
        """update: the window downloads / applies, after the user said yes (permission "update"; applying replaces the
        program's files, so 通透模式 still asks it)."""
        if mode not in self.UPDATE_QUESTIONS:
            return {"ok": False, "message": "mode 只有 now（下载并换上）、download（只下载）、apply（换上下载好的）、from_zip（用压缩包）、undo（退回更新前的版本）"}
        if mode == "from_zip":
            if not path:
                return {"ok": False, "message": "from_zip 要给压缩包的路径（path）"}
            if not Path(os.path.expanduser(path)).is_file():
                return {"ok": False, "message": f"找不到这个压缩包：{path}"}
        ok, why = self.gate(line_id, "update", self.UPDATE_QUESTIONS[mode], path or mode, {"kind": "update", "mode": mode})
        if not ok:
            return {"ok": False, "message": why}
        return self.forward("update", {"mode": mode, "path": path})

    # ---------- what the fixed phrases do, as a line's tools: the user need not say the exact words ----------

    LINE_TARGETS = {"manager": MANAGER, "总机": MANAGER, "scratch": SCRATCH, "杂项": SCRATCH}

    def _switch_line(self, line_id: str, to: str) -> dict:
        """回到总机 / 杂项, asked by the line that understood the user. Only the line in front moves the user."""
        target = self.LINE_TARGETS.get(to)
        if target is None:
            return {"ok": False, "message": "switch_line 只能回总机（manager）或去杂项（scratch）；去别的项目要先回总机，由总机转接。"}
        if line_id != self.active_id:
            return {"ok": False, "message": "这条线不在前台，不能替用户换线。"}
        name = "总机" if target == MANAGER else "杂项"
        if target == line_id:
            return {"ok": True, "message": f"已经在{name}了。"}
        self.phrase("back_to_manager" if target == MANAGER else "scratch")
        return {"ok": True, "message": f"好了：用户到{name}了。这条线已经不在前台，这一轮不用再说话。"}

    def _background_tool(self, line_id: str, mode: str) -> dict:
        """进入后台模式 (the asking line goes on in the background, the user back at the manager) or 后台怎么样."""
        if mode == "status":
            return {"ok": True, "message": self.background_status_text()}
        if mode != "on":
            return {"ok": False, "message": "background 的 mode 只有 on（这条线转到后台接着干）和 status（报后台的情况）"}
        line = self.lines.get(line_id)
        if line is None or line.kind == MANAGER:
            return {"ok": False, "message": "总机这里没有要转后台的线路。"}
        if line_id != self.active_id:
            return {"ok": True, "message": "这条线已经在后台。"}
        self.switch(MANAGER, announce=f"好，{line.name}在后台继续。")  # said by the program: this line is not heard now
        return {"ok": True, "message": "好了：用户回到总机，这条线在后台。接着把事做完，不用再对用户说话；做完的结果用户回来会看到。"}

    # ---------- readiness, for the skills: read-only, and never a key, not even masked ----------

    def _provider_ready(self, text: str) -> dict:
        """Has this provider a key or a login, and the engine to run it? (provider_status: nothing goes out over the
        network, so a balance or a blocked network shows only when the line is used.)"""
        pid = normalize_provider(text)
        if pid is None:
            return {"ok": False, "message": f"没有叫 {text} 的厂商（可选：claude、deepseek、kimi、openai、gemini、antigravity）"}
        name = accessmod.vendor(pid, self.cfg)
        st = self.provider_status(pid)
        if st.ok:
            how = "Claude Code 已登录" if st.method == "subscription" else (
                "Antigravity 已登录" if st.method == "agy_login" else "ChatGPT 订阅的 Codex 已登录" if st.method == "codex_login" else "API key 已填")
            return {"ok": True, "message": f"{name}：已接入（{how}）。"}
        why = st.message.replace(st.account, "…") if st.account else st.message
        return {"ok": False, "message": f"{name}：还没接入。{why.removeprefix(f'{name} 还没接入：')}"}

    def _tts_ready(self, engine: str) -> dict:
        """Has this reading engine its keys? Whether it then reads is shown by switching to it and saying something."""
        if engine == "kokoro":
            return {"ok": True, "message": "本机声音（Kokoro）：随时能用。"}
        if engine == "minimax":
            key, group = accessmod.minimax_key()
            missing = [n for n, v in (("key", key), ("GroupId", group)) if not v]
            if missing:
                return {"ok": False, "message": f"MiniMax：没填 {' 和 '.join(missing)}：设置 → 朗读，粘进 MiniMax 那两格。"}
            return {"ok": True, "message": "MiniMax：key 和 GroupId 都填了。"}
        if engine == "deepseek":
            if not accessmod.provider_key("deepseek"):
                return {"ok": False, "message": "DeepSeek：没填 API key：设置 → AI 服务商 → DeepSeek，粘进 API key 框。"}
            if money.site("deepseek", self.cfg) != "api.deepseek.com":
                return {"ok": False, "message": "DeepSeek：现在的 key 不是官网的，它的声音用不了。"}
            return {"ok": True, "message": f"DeepSeek：API key 填了。朗读{money.reading_words('deepseek')}。"}
        if engine == "openai":
            if not accessmod.provider_key("openai"):
                return {"ok": False, "message": "OpenAI：没填 API key：设置 → AI 服务商 → GPT，粘进 API key 框。"}
            return {"ok": True, "message": "OpenAI：API key 填了。"}
        if engine == "fish":
            if not accessmod.fish_key():
                return {"ok": False, "message": "Fish Audio：没填 key：设置 → 朗读，粘进 Fish Audio key 那格。"}
            return {"ok": True, "message": "Fish Audio：key 填了（默认用免费模型，不用 API 额度）。"}
        return {"ok": False, "message": TTS_ENGINES_ARE}

    def _switch_model(self, line_id: str, text: str) -> dict:
        line = self.lines.get(line_id)
        if line is None or line.session is None:
            return {"ok": False, "message": "那条线不在了"}
        if line.provider != "claude":
            return self._switch_model_on_provider(line, text)
        key = normalize_model(text)
        if key is None:
            return {"ok": False, "message": f"模型只能是 {'、'.join(MODELS)}（fable 也可以说“飞五”）"}
        model = accessmod.provider_for("claude", self.cfg).models.get(key, MODELS[key])
        note = MODEL_NOTES.get(key, "")
        if line.kind == MANAGER:
            # Asked on the manager: this sets the model for the project lines (and the default for new ones).
            # The manager itself always stays on its own small, fast model.
            targets = [l for l in self.lines.values() if l.kind != MANAGER and l.state not in (DEAD, CLOSED)]
            if normalize_model(self.cfg.model or "") == key and all(
                    normalize_model(getattr(t.session, "model", "") or "") == key for t in targets):
                return {"ok": True, "message": f"项目线路现在用的就是 {key}（总机自己一直是 {normalize_model(getattr(line.session, 'model', '')) or '自己的模型'}）"}
            ok, why = self.gate(line_id, "switch_model", f"要把项目线路的模型切换成 {key}。{note}可以吗？")
            if not ok:
                return {"ok": False, "message": why}
            self.cfg.model = model
            config_save("claude", "model", model)
            for t in targets:
                t.pending_model = model
            return {"ok": True, "message": f"用户同意了。项目线路会切换到 {key}（正在干活的线路这轮结束后切换，新接的项目直接用它）；总机自己不换。"}
        current = normalize_model(getattr(line.session, "model", self.cfg.model) or "")
        if key == current:
            return {"ok": True, "message": f"现在用的就是 {key}"}
        ok, why = self.gate(line_id, "switch_model", f"要把模型切换成 {key}。{note}可以吗？")
        if not ok:
            return {"ok": False, "message": why}
        line.pending_model = model  # applied once the turn is over
        self.cfg.model = model
        config_save("claude", "model", model)
        return {"ok": True, "message": f"用户同意了。这一轮回答结束后会切换到 {key}，对话内容会保留。"}

    def _switch_model_on_provider(self, line: Line, text: str) -> dict:
        """On a DeepSeek / GPT / Gemini line the spoken names are that provider's ([providers.<id>] models)."""
        p = accessmod.provider_for(line.provider, self.cfg)
        models = self._provider_models(line.provider)
        t = str(text).strip().lower().replace(" ", "")
        model = models.get(t) or (t if t in models.values() else None)
        # A Claude name said here means "the big / middle / small one" of this vendor (Claude Code's own slot
        # mapping), so the user is asked once with both names instead of the model retrying with another name.
        claude_slot = normalize_model(t)
        if model is None and claude_slot:
            model = {"opus": p.deep_model or p.model, "fable": p.deep_model or p.model, "sonnet": p.model}.get(claude_slot, p.model)
            t = f"{claude_slot}（在{p.name}上就是 {model}）"
        names = "、".join(models) or p.model
        if model is None:
            return {"ok": False, "message": f"这条线在{p.name}上，模型只能是 {names}；把可选的名字告诉用户，不要自己换个名字再调一次。"}
        if getattr(line.session, "model", "") == model:
            return {"ok": True, "message": f"现在用的就是 {t}"}
        ok, why = self.gate(line.id, "switch_model", f"要把这条线的模型切换成 {t}。可以吗？")
        if not ok:
            return {"ok": False, "message": why}
        line.pending_model = model  # applied once the turn is over; Claude's default model is untouched
        return {"ok": True, "message": f"用户同意了。这一轮回答结束后会切换到 {t}，对话内容会保留。"}

    def set_search_provider(self, name: str) -> dict:
        """Where web_search looks: a name in web_search.PROVIDER_NAMES, or its Chinese name as said."""
        t = str(name).strip().lower().replace(" ", "")
        pid = next((k for k, n in web_search.PROVIDER_NAMES.items() if t in (k, n.lower().replace(" ", ""))), None) \
            or {"bing": "bing_cn", "必应": "bing_cn", "bocha搜索": "bocha", "博查搜索": "bocha"}.get(t)
        if pid is None:
            return {"ok": False, "message": "搜索只能用：" + "、".join(web_search.PROVIDER_NAMES.values())}
        if pid == "bocha" and not accessmod.search_api_key():
            return {"ok": False, "message": "博查搜索要先有 key：让用户在设置的「搜索」里填，不要在对话里念出来。"}
        self.cfg.search = {**(self.cfg.search or {}), "provider": pid}
        config_save("search", "provider", pid)
        return {"ok": True, "message": f"搜索换成{web_search.PROVIDER_NAMES[pid]}了"}

    def forget_allowed(self, line_id: str, what: str = "") -> dict:
        """收回「都允许」 of one conversation: all of them, or the one the settings page names."""
        line = self.lines.get(line_id)
        gone = line.store.disallow(what) if line else 0
        return {"ok": True, "message": "收回了，下次会再问。" if gone else "这个对话里没有允许过的。"}

    def _set_permission(self, line_id: str, name: str, value_text: Any, chosen: bool = False) -> dict:
        """chosen: picked by the user on the window's settings page, so there is nothing to ask."""
        value = normalize_permission_value(value_text)
        if name not in PERMISSION_LABELS:
            return {"ok": False, "message": f"没有叫 {name} 的权限项。可选：{', '.join(PERMISSION_LABELS)}"}
        if value is None:
            return {"ok": False, "message": "值只能是 ask（每次问）、allow（不用问）或 deny（禁止）"}
        label, word = PERMISSION_LABELS[name], PERMISSION_VALUES[value]
        if self.cfg.permissions.get(name) == value:
            return {"ok": True, "message": f"“{label}”现在就是{word}"}
        # Changing a permission is always confirmed out loud, whatever the table says.
        if not chosen and not self.ask_frontend(line_id, "set_permission", f"要把“{label}”的权限改成{word}，可以吗？", wait=True):
            return {"ok": False, "message": f"用户没有同意把“{label}”改成{word}"}
        self.cfg.permissions[name] = value
        config_save("permissions", name, value)
        msg = f"“{label}”已改成{word}。" if chosen else f"用户同意了，“{label}”已改成{word}。"
        if name == "native_shell":  # who asks before a risky command (_engine_prompt)
            for l in list(self.lines.values()):
                self._fresh_prompt(l)
        if name == "other_connectors":
            for l in self.lines.values():
                l.pending_restart = True
            msg += "各条线这一轮结束后会重新连接 Claude，对话会保留。"
        return {"ok": True, "message": msg}

    def _run_in_background(self, line_id: str, command: str, note: str) -> dict:
        if not command:
            return {"ok": False, "message": "没有给出命令"}
        line = self.lines.get(line_id)
        cwd = line.cwd if line else os.path.expanduser(self.cfg.working_directory)
        warn = "这个命令不会自己结束，要停得说停。" if looks_endless(command) else ""
        ok, why = self.gate(line_id, "background_job", f"我想在后台运行：{command[:80]}，输出记到日志。{warn}可以吗？", command,
                            {"kind": "shell", "command": command, "cwd": cwd})
        if not ok:
            return {"ok": False, "message": why}
        job = self.jobs.start(command, cwd, line_id, note, self._turn_now(line) if line else "")
        return {"ok": True, "message": f"后台任务 {job.id} 已启动（进程 {job.pid}），日志在 {job.log}。用 job_status 看进度；它独立于你运行，你退出也不影响。",
                "job": job.id}

    def _job_status(self, jid: str) -> dict:
        if not jid:
            jobs = self.jobs.list()[:5]
            return {"ok": True, "message": "；".join(j.spoken for j in jobs) if jobs else "没有后台任务。"}
        job = self.jobs.get(jid)
        if job is None:
            return {"ok": False, "message": f"没有编号 {jid} 的后台任务"}
        tail = self.jobs.tail(jid, 8)
        return {"ok": True, "message": job.spoken + (f"。日志最后几行：\n{tail}" if tail else "")}

    def stop_job(self, jid: str) -> dict:
        """The user's own click: nothing to ask."""
        return {"ok": self.jobs.cancel(jid), "message": ""}

    def _job_cancel(self, line_id: str, jid: str) -> dict:
        job = self.jobs.get(jid)
        if job is None or job.state != "running":
            return {"ok": False, "message": f"没有正在跑的后台任务 {jid}"}
        ok, why = self.gate(line_id, "background_job", f"要停掉后台任务 {jid}（{job.note or job.command[:40]}），可以吗？",
                            facts={"kind": "job_stop"})  # stopping starts nothing, whatever the job's command
        if not ok:
            return {"ok": False, "message": why}
        self.jobs.cancel(jid)
        return {"ok": True, "message": f"后台任务 {jid} 已停掉。"}

    def new_project(self, name: str, directory: str, read_from: list[str]) -> dict:
        name = name.strip()
        if not name:
            return {"ok": False, "message": "新项目要有名字"}
        directory = os.path.expanduser(directory) if directory else str(Path.home() / "Documents" / name)
        refs, missing = [], []
        for text in read_from:
            cands = projects.resolve(text, self.index)
            if len(cands) == 1:
                refs.append(cands[0])
            else:
                missing.append(text)
        if missing:
            return {"ok": False, "message": f"这些参考项目没找到或不唯一：{'、'.join(missing)}"}
        d = Path(directory)
        d.mkdir(parents=True, exist_ok=True)
        copied = []
        for p in refs:
            mem = self._memory_dir(p.cwd)
            if mem and mem.is_dir():
                dest = d / "参考" / p.name / "memory"
                shutil.copytree(mem, dest, dirs_exist_ok=True)
                copied.append(p.display_name)
        notes = d / "参考" / "说明.md"
        if refs:
            notes.parent.mkdir(parents=True, exist_ok=True)
            notes.write_text("这里是其他项目记忆的只读副本（快照）：" + "、".join(copied) + "。不要改它们，它们不会同步回去。\n", "utf-8")
        projects.remember_alias(paths.PROJECTS_FILE, name, str(d))
        self.refresh_index()
        return self.switch_to_project(name)

    @staticmethod
    def _memory_dir(cwd: str) -> Path | None:
        slug = "".join(ch if ch.isalnum() else "-" for ch in str(Path(cwd)))
        d = paths.CLAUDE_PROJECTS_DIR / slug / "memory"
        return d if d.is_dir() else None

    def remember_alias(self, alias: str, project_text: str) -> dict:
        alias = alias.strip()
        if not alias:
            return {"ok": False, "message": "别名是空的"}
        cands = projects.resolve(project_text, self.index) if project_text else ([self.active()] if self.active() and self.active().kind == "project" else [])
        if len(cands) != 1:
            return {"ok": False, "message": "不确定你说的是哪个项目"}
        p = cands[0]
        cwd = p.cwd if isinstance(p, Project) else p.cwd
        projects.remember_alias(paths.PROJECTS_FILE, alias, cwd)
        self.refresh_index()
        return {"ok": True, "message": f"记住了：{alias} 指 {Path(cwd).name}"}

    # ---------- events ----------

    @staticmethod
    def _turn_now(line: Line) -> str:
        """The id of the user turn a line's events belong to (the same id as in its stored history)."""
        return line.turn_log[-1]["turn"] if line.turn_log else ""

    # ---------- 交付单 (delivery.py): what a piece of work has come to ----------

    def _note_of(self, line: Line, turn: str, at_it: bool = False) -> tuple[str, dict]:
        """(the turn that the work ends with, its note). at_it: for the model, in the middle of it."""
        st = line.store
        work, every = st.work_of(turn), list(st.turns)
        after = every[every.index(work[-1]) + 1:]
        until = float(after[0].get("timestamp") or 0) if after else float("inf")
        ids = {t["id"] for t in work}
        ran = [j for j in self.jobs.list() if j.line == line.id and (j.turn in ids if j.turn else float(work[0].get("timestamp") or 0) <= j.started < until)]
        others = [d["path"] for o in list(self.lines.values()) if o is not line for t in list(o.store.turns)[-3:] for d in session_store.standing(t) if d["action"] != "move"]
        return work[-1]["id"], delivery.made_out(work, every, st.changes([t["id"] for t in work]), line.cwd, st._kept, ran, line.engine == "native", others, at_it)

    def _note_soon(self, line: Line, turn: str) -> None:
        """In a thread of its own: it looks at the disk."""
        def go() -> None:
            try:
                with line.store.noting:
                    work = line.store.work_of(turn)
                    if not work or work[-1].get("status") == "running" or work[-1].get("goes_on"):
                        return  # its end is still to come
                    last, note = self._note_of(line, turn)
                    now = self.lines.get(line.id) or line  # closed and opened again meanwhile: what was said since stands only there
                    if (note or work[-1].get("note")) and now.store.keep_note(last, note):
                        self.emit("delivery", {"line": line.id, "turn": last, "note": note})
            except Exception:
                log.exception("[%s] the note of turn %s", line.id, turn)
        threading.Thread(target=go, daemon=True, name="delivery").start()

    def _last_note(self, line: Line, at_it: bool = False, past: bool = False) -> tuple[dict, bool]:
        """(the note of the last work in which something was done, is it the one that is going on). past: of one before that."""
        turns = list(line.store.turns)
        if past:
            turns = turns[:turns.index(line.store.work_of(turns[-1]["id"])[0])]
        last = next((t for t in reversed(turns) if t.get("diffs") or any(delivery._tool(c) != "delivery_note" for c in t.get("tools") or [])), None)
        if last is None:
            return {}, False
        now = at_it and last["id"] in {t["id"] for t in line.store.work_of(turns[-1]["id"])}
        kept = {} if now else line.store.work_of(last["id"])[-1].get("note")
        return kept or self._note_of(line, last["id"], now)[1], now

    def delivery_note(self, line_id: str) -> dict:
        """For the model: of the work it is at, or, before it has done anything, of the one before."""
        line = self.lines.get(line_id)
        if line is None:
            return {"ok": False, "message": "找不到当前线路"}
        note, now = self._last_note(line, line.in_turn)
        words = [("这件活到现在：\n" if now else "上一件活：\n") + delivery.told(note)] if note or now else [delivery.NOTHING]
        if now and not note and (before := self._last_note(line, past=True)[0]):  # "把没做成的补上"
            words.append("上一件活：\n" + delivery.told(before))
        return {"ok": True, "message": "\n\n".join(words)}

    def delivered(self, line_id: str, turn: str, n: int) -> dict:
        """The n-th file of a note, for a window to open."""
        line = self.lines.get(line_id)
        if line is None and not session_store.session_file(line_id).exists():
            return {"ok": False, "message": "没有这个对话"}
        f = (line.store if line else session_store.SessionStore(line_id)).delivered(turn, n)
        if f is None:
            return {"ok": False, "message": "这张单子变了，重新打开对话再看。"}
        if f.get("in_bin") or not moves.there(f["path"]):
            return {"ok": False, "message": f"{f['name']} {'在回收站里' if f.get('in_bin') else '不在了'}。"}
        return {"ok": True, "message": "", "path": f["path"]}

    def _tell_todos(self, line: Line) -> None:
        now = line.store.steps()
        if now != line.todos_told:
            line.todos_told = now
            self.emit("todos", {"line": line.id, "turn": self._turn_now(line), **now})

    def on_line_event(self, line_id: str, kind: str, data: dict) -> None:
        line = self.lines.get(line_id)
        if line is None:
            return
        if kind == "ready":
            started = self.line_started.pop(line_id, None)
            if started and data.get("first"):
                # Claude Code sends system/init only after accepting the first message, so this is NOT the
                # process start-up time; it is "launch -> first message accepted" (includes the user's own delay).
                log.info("[%s] first init %.2f s after launch (first message accepted)", line_id, time.time() - started)
            self._save_lines()
            if line.engine == "acp":
                self._emit_line(line)
            return
        if kind in ("thought", "text", "tool", "tool_result", "diff"):
            started = self.turn_started.get(line_id)
            if kind == "text" and started is not None:
                log.info("[%s] first text %.2f s after say", line_id, time.time() - started)
                self.turn_started[line_id] = None  # log only the first delta of the turn
            self.emit(kind, {"line": line_id, "turn": self._turn_now(line), **data})
            if kind in ("tool", "tool_result"):
                self._emit_background()
            if kind == "tool" and data.get("name") in todos.TOOLS:
                self._tell_todos(line)
            return
        if kind == "done" and data.get("quiet"):  # the service's own turn (a record nudge): nothing to show or say
            self._apply_pending(line)
            self._emit_line(line)
            return
        if kind == "done":
            if line.kind == MANAGER:
                self._manager_log("总机", line.reply)
            task = self.tasks.running_in(line_id)
            self.emit("done", {"line": line_id, "turn": self._turn_now(line), "status": data.get("status"),
                               "last": data.get("last", ""), "kind": data.get("kind") or "", **({"task": task} if task else {}),
                               **({"why": data["why"]} if data.get("why") else {}), **({"goes_on": True} if data.get("goes_on") else {})})
            if not data.get("goes_on"):
                self._note_soon(line, self._turn_now(line))
            if line_id == self.active_id:
                line.mark_read()  # the user was listening
            elif data.get("kind") in ("needs_you", "error") and not task:  # (task_over says it)
                self.emit("notice", {"text": f"{line.name}{'出错了' if data.get('kind') == 'error' else '问你'}：{data.get('last', '')}", "background_done": True})
            if line.parent and (parent := self.lines.get(line.parent)) is not None and parent.state not in (DEAD, CLOSED):
                last_msg = str(data.get("last") or line.reply or "").strip()[:160]
                verdict = "出错" if data.get("status") == "error" else "完成本轮"
                note = f"（子会话「{line.name}」({line.id}) 已{verdict}：{last_msg}。需要完整结果可调 sub_chat_status。）"
                if line.sub_queue:  # queued follow-ups from the parent run FIFO; this turn was only a step
                    nxt = line.sub_queue.pop(0)
                    self._dispatch_queued_sub(line, nxt)
                elif line.auto_wake and data.get("status") != "interrupted":
                    if parent.auto_wake_streak >= 3 and note not in parent.pending_note:
                        parent.pending_note = "\n".join(x for x in (parent.pending_note, note) if x)
                    self._wake_parent(parent, {"ts": time.time(), "from": line.id, "name": line.name,
                                               "text": last_msg or "（无文字输出）", "kind": f"已{verdict}",
                                               "need_reply": False})
                else:
                    if note not in parent.pending_note:
                        parent.pending_note = "\n".join(x for x in (parent.pending_note, note) if x)
            if data.get("status") == "interrupted":
                with self.lock:
                    line.wake_pending = False
                    line.pending_wakes.clear()
            first = getattr(line, "first_turn_after_switch", False)
            line.first_turn_after_switch = False
            # a refusal that is not about the conversation (no balance, a bad key, a rate limit, a busy server) is no
            # sign the old conversation does not resume on the new side: it is kept
            vendor_side = data.get("api_status") in accessmod.LASTING_API_STATUSES or int(data.get("api_status") or 0) == 429 \
                or int(data.get("api_status") or 0) >= 500
            if first and data.get("kind") == "error" and not vendor_side and self._fresh_after_switch(line):
                return
            self._tell_todos(line)
            self._apply_pending(line)
            self._emit_line(line)
            if task:
                self.tasks.on_done(line, data)
            elif not data.get("goes_on") and data.get("status") != "interrupted" and line.wake_pending and line.pending_wakes:
                self._flush_parent_wakes(line, after_done=True)
            elif not data.get("goes_on") and data.get("status") != "interrupted" and not line.sub_queue:
                if line.pending_compact is not None:
                    focus, line.pending_compact = line.pending_compact, None
                    threading.Thread(target=self.compact_chat, args=(line_id, focus, "manual"),
                                     daemon=True, name=f"compact-{line_id}").start()
                elif data.get("status") == "ok" and self._should_auto_compact_acp(line):
                    threading.Thread(target=self.compact_chat, args=(line_id, "", "auto"),
                                     daemon=True, name=f"auto-compact-{line_id}").start()
            return
        if kind == "gated_result":
            self._on_gated_result(line_id, data)
            return
        if kind == "writing":  # a long tool call still being written: shown so nobody stops it thinking nothing happens
            self.emit("writing", {"line": line_id, "turn": self._turn_now(line),
                                  **{k: data.get(k) for k in ("tool", "chars", "seconds", "label", "done") if k in data}})
            return
        if kind == "context":
            line.context = dict(data)
            snap = self._context_snapshot(line)
            line.context = snap
            line.store.set_context(snap)
            self.emit("context", {"line": line_id, **snap})
            return
        if kind == "compacted":
            if data.get("id"):
                rec = dict(data)
            else:
                rec = line.store.record_compaction(
                    int(data.get("before") or 0), int(data.get("after") or 0),
                    str(data.get("summary") or ""), mode=str(data.get("mode") or "auto"),
                    engine=str(data.get("engine") or line.engine), focus=str(data.get("focus") or ""),
                )
            snap = self._context_snapshot(line)
            line.context = snap
            self.emit("context", {"line": line_id, **snap})
            self.emit("compacted", {"line": line_id, **rec})
            return
        if kind == "usage":
            turn_tokens = data.get("tokens") or {}
            ev = {"line": line_id, "provider": line.provider, "model": str(data.get("model") or ""), "turn": data.get("turn"),
                  "tokens": {k: int(turn_tokens.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write")},
                  # a cost only where Claude Code's prices are the vendor's: on Claude (an estimate with a subscription)
                  "cost_usd": data.get("cost_usd") if line.provider == "claude" else None,
                  "cost_cny": data.get("cost_cny"),  # DeepSeek and Kimi (money.py)
                  "cost_basis": str(data.get("cost_basis") or "list"),
                  # every model's share of the turn (subagents, compaction, helper models too): what the totals count
                  "all_tokens": {k: int((data.get("all_tokens") or turn_tokens).get(k) or 0) for k in usage.FIELDS},
                  "by_model": list(data.get("by_model") or [])}
            if data.get("session") and data.get("baseline"):
                self.usage.set_baseline(str(data["session"]), data["baseline"])
            self.usage.add(line.provider, ev["all_tokens"], ev["cost_usd"], ev["cost_cny"])
            ev["chat_cny"] = line.store.note_used(str(ev["turn"] or ""), ev["tokens"], ev["cost_usd"], ev["cost_cny"])
            self.last_usage[line_id] = ev
            self.emit("usage", ev)
            self.balances.after_turn(line.provider)
            return
        if kind == "limits":
            if line.provider == "claude":  # Claude's plan windows; another vendor's quota is not reported this way
                self._on_limits(data)
            return
        if kind == "rewind_failed":
            back, restored = self.rewound_backup.pop(line_id, ([], 0))
            line.turn_log.extend(back)
            if restored and back:
                line.pending_note = f"（说明：{restored} 个文件已改回到「{self._short(back[0]['text'])}」之前的样子，但对话没有撤回。）"
                self.emit("notice", {"text": f"{line.name}撤回没成功：文件已改回去，但对话没撤回。"})
            else:
                self.emit("notice", {"text": f"{line.name}撤回没成功（那几轮里有没看到的内容），对话保持原样。"})
            return
        if kind == "dead":
            if self.stopping:
                return
            if getattr(line, "first_turn_after_switch", False) and self._fresh_after_switch(line):
                return
            if self._fresh_after_failed_resume(line, bool(data.get("busy"))):
                return
            task = self.tasks.running_in(line_id)
            if data.get("busy"):
                # the turn the window is waiting on will never finish: end it, or it stays on 思考中
                self.emit("done", {"line": line_id, "turn": self._turn_now(line), "status": "error", "last": "程序退出了", **({"task": task} if task else {})})
            if not task:  # (task_over says it)
                self.emit("notice", {"text": f"{line.name}的程序退出了，下次说话时会重新连接。"})
            self._emit_line(line)
            self.tasks.check()

    def _change_waits(self, line: Line) -> bool:
        return bool(line.pending_model or line.pending_provider or line.pending_restart) or self._depth_waits(line)

    def _apply_pending(self, line: Line, tell: bool = True) -> str:
        """The model, vendor, depth or new start waiting for the end of this line's turn. Returns why it did not work (the line
        goes on as it was); tell: say that as a notice."""
        why = ""
        for _ in range(4):  # (what was picked while it was being started anew comes next)
            if line.session is None or not self._change_waits(line) or not line.starts.acquire(blocking=False):
                break  # whoever is starting it anew just now looks here again
            try:
                if (line.pending_model or line.pending_provider) and not line.pending_nudged and self._nudge_record(line):
                    line.pending_nudged = True  # once for this switch, even if the user speaks during it
                    break  # the old model records the topic first; its quiet turn's end brings us back here
                with line.anew(between=True) as idle:  # never under a turn, nor under a question of one
                    if not idle:
                        break
                    why = self._change(line, tell) or why
            finally:
                line.starts.release()
            self._emit_line(line)
        return why

    def _change(self, line: Line, tell: bool) -> str:
        model, provider, restart = line.pending_model, line.pending_provider, line.pending_restart
        line.pending_model, line.pending_provider, line.pending_restart, line.pending_nudged = None, None, False, False
        self._fresh_prompt(line)
        old, engine, note = line.session, line.engine, line.pending_note
        was = {"provider": line.provider, "model": getattr(old, "model", None)}
        resume, fork = "" if engine == "native" else line.session_id, getattr(old, "fork_at", None)
        touched = False  # from here on the old process is gone
        try:
            if provider:
                st = self.provider_status(provider)
                if not self._own_route(st):
                    ok, why = self.reach(provider, self.cfg)
                    if not ok:
                        raise RuntimeError(why)
                    self._ensure_gateway(provider)
                if provider == "claude" and line.kind == MANAGER and not model:
                    model = str(getattr(self.cfg, "manager_model", "sonnet") or "sonnet")  # its own small model, not cfg.model
                touched = True
                if (to := self._engine_for(provider)) != engine:
                    # Cross-engine switch: preserve unified conversation context from line.store
                    handoff = line.store.export_handoff_context()
                    line.session.close()
                    line.provider = provider
                    line.store.set_meta(provider=provider, model=model or "")
                    if handoff and to != "native":
                        line.pending_note = handoff  # (before a sentence can go out)
                    line.start("")
                    line.session.effort = self._effort(line)  # another one may have been picked meanwhile
                else:
                    line.session.effort = self._effort(line, provider, model or "")
                    line.session.restart(model, provider=provider)
                    line.provider = provider
                line.store.set_meta(provider=provider, model=model or "")
                line.first_turn_after_switch = True
                self.emit("notice", {"text": f"{line.name}已换到{accessmod.provider_for(provider, self.cfg).name}"})
                return ""
            touched = True
            line.session.effort = self._effort(line, model=model or "")
            line.session.restart(model)
            line.store.set_meta(model=model)
            spoken = normalize_model(model or "") or model
            if model or restart:  # (another depth has been said already)
                self.emit("notice", {"text": f"{line.name}已切换到 {spoken}" if model else f"{line.name}已重新连接"})
            return ""
        except Exception as e:
            log.exception("[%s] restart failed", line.id)
            to = accessmod.vendor(provider, self.cfg) if provider else model
            why = f"{line.name}没有换到 {to}：{e}" if to else f"{line.name}重连失败：{e}"
        if touched:
            try:
                line.provider, line.pending_note = was["provider"], note
                line.store.set_meta(provider=was["provider"], model=was["model"] or "")
                if line.session is not old or line.engine != engine:
                    line.resume_fork = list(fork) if fork else None
                    self._start_line(line, resume)
                else:
                    line.session.effort = self._effort(line, model=was["model"] or "")
                    line.session.restart(was["model"], provider=was["provider"])
            except Exception:
                log.exception("[%s] could not go back either", line.id)
                line.state = DEAD  # the next sentence tries again
        if tell:
            self.emit("notice", {"text": why})
        return why

    def _fresh_after_switch(self, line: Line) -> bool:
        """The first turn after a provider switch may fail because the old conversation does not resume on the
        new side (Claude's signed thinking blocks, for one). Then start it afresh once and say so."""
        if line.session is None or line.engine == "native":  # native starts from the words: nothing that could not resume
            return False
        line.first_turn_after_switch = False
        name = accessmod.provider_for(line.provider, self.cfg).name
        try:
            self._fresh_prompt(line)
            with line.anew():
                line.session.restart(fresh=True)
            failed = line.turn_log[-1]["turn"] if line.turn_log else ""
            line.turn_log.clear()
            line.log_from_start, line.base_point = True, None
            line.pending_note = line.store.export_handoff_context(skip=failed)  # what was said before, in words
        except Exception:
            log.exception("[%s] fresh restart failed", line.id)
            return False
        self.emit("notice", {"text": f"{line.name}换到{name}后接不上上次的对话，已重新开始，请再说一遍。"})
        self._emit_line(line)
        return True

    def _fresh_after_failed_resume(self, line: Line, busy: bool) -> bool:
        """The process was started to continue a saved conversation and went away before accepting a message ("No
        conversation found"): the id is no good here. Forget it, start a new conversation, and hand the waiting words
        to it."""
        s = line.session
        if s is None or not line.started_resume or line.ready_seen or line.engine in ("codex", "native", "acp"):
            return False  # Codex falls back from a failed thread/resume itself: an exit is not that, keep the thread
        if not getattr(s, "resume_failed", False) and line.now() - line.started_at > 10:
            return False  # it ran for a while: some other failure, keep the conversation for the next try
        log.info("[%s] could not continue conversation %s%s; starting a new one", line.id, line.started_resume[:8],
                 " (no such conversation)" if getattr(s, "resume_failed", False) else "")
        self._forget_session(line)
        line.started_resume, line.session_id = "", ""
        waiting = line.turn_log[-1]["turn"] if busy and line.turn_log else None
        in_flight = busy and line.sending  # a Codex send still waiting for its thread: it goes to the fresh one itself
        kept = [line.turn_log[-1]] if in_flight and line.turn_log else []
        try:
            with line.anew():
                s.restart(fresh=True)
            line.state = WORKING if in_flight else IDLE
            line.turn_log[:] = kept
            line.log_from_start, line.base_point = True, None
            line.pending_note = line.store.export_handoff_context(skip=waiting or "")
        except Exception:
            log.exception("[%s] fresh start failed", line.id)
            return False
        self.emit("notice", {"text": f"{line.name}接不上上次的对话，对话重新开始。"})
        if busy and line.last_said and not in_flight:
            line.say(line.last_said, waiting)  # the words the old process never answered, under the same id
            self.turn_started[line.id] = time.time()
        self._emit_line(line)
        return True

    def _reconnect(self, line: Line) -> str:
        """Start a dead line's process again, continuing its own conversation; '' on success, else why not."""
        with line.starts:
            if line.state != DEAD:
                return ""  # another sentence has brought it back
            try:
                line.started_resume, line.ready_seen, line.started_at = line.session_id, False, line.now()
                self._fresh_prompt(line)
                with line.anew():
                    line.session.restart()
            except Exception as e:
                log.exception("[%s] reconnect failed", line.id)
                return f"{line.name}重新连接不上：{e}"
        self.emit("notice", {"text": f"{line.name}已重新连接"})
        return ""

    def _on_limits(self, info: dict) -> None:
        now = time.time()
        snap = usage.snapshot(info, now)
        before = (self.usage.limits().get("claude") or {}).get("status")
        self.usage.set_limits("claude", snap)
        self.emit("limits", snap)
        if snap["status"] in ("allowed_warning", "rejected") and snap["status"] != before:
            self.emit("notice", {"text": usage.limit_notice(snap, now)})

    def spoke(self, line_id: str, provider: str, chars: int, cny: float) -> dict:
        """The window has read this much of a conversation aloud with a voice that costs money."""
        self.usage.add_reading(provider, chars, cny)
        line = self.lines.get(line_id)
        if line is not None:
            self.emit("spent", {"line": line_id, "chat_cny": line.store.spend(cny)})
        self.balances.after_turn(provider)
        return {"ok": True, "message": ""}

    def _balance_came(self, provider: str) -> None:
        self.emit("balance", {"provider": provider, **(self.usage.balances().get(provider) or {})})
        if note := self.balances.low(provider):
            self.emit("notice", {"text": note})

    def usage_report(self) -> dict:
        """The window's usage view: today, this month and since this service started, per provider; what is left on each
        account (as last told; a `balance` event brings the new answer); the latest quota snapshot per provider (Claude
        only for now); each line's latest turn."""
        limits, left = self.usage.limits(), self.balances.known()
        for p in left:
            self.balances.soon(p)
        return {"ok": True, "message": "", "today": self.usage.today(), "month": self.usage.month(), "since_start": self.usage.since_start(),
                "balances": left, "top_up": {p: money.top_up(p, self.cfg) for p in left}, "dear_until": money.dear_until(time.time()) if "deepseek" in left else 0,
                "limits": {p: limits.get(p) for p in accessmod.PROVIDER_ORDER}, "last_turn": dict(self.last_usage)}

    def _forgotten(self, key: str) -> bool:
        return key in self.forgotten

    def _forget_session(self, line: Line) -> None:
        """Drop a project's saved conversation id that turned out not to resume."""
        if line.kind != "project":
            return
        if line.id.startswith("chat-"):
            line.store.set_session(None)
            return
        with self.lines_lock:
            self.forgotten.add(projects.norm_key(line.cwd))
            data = projects.load_lines(paths.LINES_FILE)
            if data.pop(projects.norm_key(line.cwd), None) is not None:
                self._write_lines(data)
        for p in self.index:
            if p.key == projects.norm_key(line.cwd):
                p.session_id, p.session_engine = "", ""

    def on_job_change(self, job: Job) -> None:
        self.emit("job", {"job": job.id, "line": job.line, "state": job.state, "note": job.note, "tail": self.jobs.tail(job.id, 3)})
        line = self.lines.get(job.line)
        if job.state == "failed":
            if line:
                line.post("error", job.spoken)
            self.emit("notice", {"text": job.spoken})
            if line and job.line == self.active_id:
                line.mark_read()  # announced to the user just now, on the line in front
        elif job.state == "done":
            if line:
                line.post("job", job.spoken)
            if job.line == self.active_id:
                self.emit("notice", {"text": job.spoken})
                if line:
                    line.mark_read()  # announced to the user just now
        self._emit_background()
        if line:
            its = [t["id"] for t in list(line.store.turns) if (t["id"] == job.turn if job.turn else float(t.get("timestamp") or 0) <= job.started)]
            if job.state != "running" and its:
                self._note_soon(line, its[-1])  # of the work that has started it
            self._emit_line(line)

    # ---------- housekeeping ----------

    def tick(self) -> None:
        with self.lock:
            for l in list(self.lines.values()):
                if l.kind != "project" or l.state in (DEAD, CLOSED) or l.id == self.active_id or l.keep_alive:
                    continue
                if self.now() - l.last_used > self.idle_seconds:
                    if self._nudge_record(l):
                        continue  # it writes its record first (busy meanwhile, so kept); closed on a later tick
                    self._close_line(l, "闲置太久")
            some = list(self.lines.values())
        for l in some:  # outside the lock: a switch may start the gateway, which takes seconds
            self._apply_pending(l)
        self._save_lines()

    def _write_lines(self, data: dict) -> None:
        try:
            files.write_json(paths.LINES_FILE, data)
        except OSError:
            log.exception("could not save lines.json")

    def _read_line_record(self, key: str):
        with self.lines_lock:
            return projects.load_lines(paths.LINES_FILE).get(key)

    def _save_lines(self) -> None:
        with self.lines_lock:
            self._save_lines_locked()

    def _save_lines_locked(self) -> None:
        data = projects.load_lines(paths.LINES_FILE)
        for l in list(self.lines.values()):
            if l.id.startswith("chat-"):  # several of these can be in one folder: each keeps its own, beside its words
                if l.session_id:
                    fork = getattr(l.session, "fork_at", None) if getattr(l.session, "session_id", "") == l.session_id else None
                    l.store.set_session({"id": l.session_id, "engine": l.engine, **({"fork_at": list(fork)} if fork else {}),
                                         **({"note": l.pending_note} if l.pending_note else {})})
                continue
            if l.kind == "project" and l.session_id:
                rec = {"session_id": l.session_id, "engine": l.engine, "provider": l.provider, "name": l.name,
                       "last_used": time.time()}
                fork = getattr(l.session, "fork_at", None)
                if fork and getattr(l.session, "session_id", "") == l.session_id:
                    rec["fork_at"] = list(fork)  # a rewind not made yet: reopening must not bring the dropped turns back
                if l.pending_note:
                    rec["note"] = l.pending_note
                data[projects.norm_key(l.cwd)] = rec
                self.forgotten.discard(projects.norm_key(l.cwd))
        self._write_lines(data)

    def _manager_log(self, who: str, text: str) -> None:
        try:
            paths.MANAGER_LOG_DIR.mkdir(parents=True, exist_ok=True)
            f = paths.MANAGER_LOG_DIR / (time.strftime("%Y-%m-%d") + ".txt")
            with f.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} {who}：{text.strip()}\n")
        except OSError:
            log.exception("manager log failed")

    def status(self) -> dict:
        return {"active": self.active_id, "access": self.access.as_dict(), "transparent": bool(getattr(self.cfg, "transparent", False)),
                "lines": [{"line": l.id, "name": l.name, "kind": l.kind, "state": l.state, "active": l.id == self.active_id,
                           "unread": len(l.unread()), "provider": l.provider, "engine": l.engine,
                           "model": getattr(l.session, "model", "") or ""} for l in self.lines.values()],
                "jobs": [{"job": j.id, "state": j.state, "note": j.note} for j in self.jobs.list()[:10]],
                "unread": sum(len(l.unread()) for l in self.lines.values())}

    def shutdown(self) -> None:
        """Close every line and the translation gateway. Background jobs keep running. Project lines with a topic not
        yet recorded write it first (SHUTDOWN_RECORD_WAIT at most)."""
        self.tasks.end()
        until = time.monotonic() + self.SHUTDOWN_RECORD_WAIT
        writing = [l for l in list(self.lines.values()) if time.monotonic() < until and self._nudge_record(l)]
        while writing and any(l.quiet for l in writing) and time.monotonic() < until:
            time.sleep(0.2)
        self.stopping = True
        self._cancel_pending(None)
        try:
            self.gateway.stop()
        except Exception:
            log.exception("gateway stop failed")
        try:
            from . import engine_codex
            engine_codex.stop_login()
        except Exception:
            log.exception("codex login stop failed")
        with self.lock:
            for l in self.lines.values():
                if l.state not in (DEAD, CLOSED):
                    try:
                        l.close()
                    except Exception:  # the others still have to be closed, and the window told
                        log.exception("[%s] close failed", l.id)
        self._save_lines()
