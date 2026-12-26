"""A persistent `claude -p` process speaking stream-json on stdin/stdout. One instance = one line."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from . import access, network, own_skills, paths, plan, session_store, skills, testing, wipes
from .config import ROOT, Config
from .line import GONE, Unsent

log = logging.getLogger(__name__)
_NOBODY = re.compile(r"unable to connect|connection (?:error|refused|reset|closed)|fetch failed|ECONN|ENOTFOUND|ETIMEDOUT|timed out|timeout", re.I)  # no answer at all

# Speed bumps against the worst mistake (deleting data). Prefix patterns only; the auto-mode
# permission checker is the real guard.
DENY = [
    "Bash(rm *)", "Bash(rmdir *)", "Bash(del *)", "Bash(rd *)", "Bash(Remove-Item *)",
    "Bash(git clean *)", "Bash(git reset --hard *)", "Bash(git reset --hard)",
    "Bash(git push --force *)", "Bash(git push -f *)", "Bash(git branch -D *)",
    "PowerShell(Remove-Item *)", "PowerShell(rm *)", "PowerShell(del *)", "PowerShell(rd *)",
    "PowerShell(rmdir *)", "PowerShell(ri *)",
    # Opening programs / windows must go through the desktop tools, which ask the user out loud first.
    "Bash(start *)", "Bash(cmd /c start*)", "Bash(cmd //c start*)", "Bash(explorer*)", "Bash(notepad*)",
    "PowerShell(Start-Process *)", "PowerShell(start *)", "PowerShell(saps *)", "PowerShell(Invoke-Item *)",
    "PowerShell(ii *)", "PowerShell(explorer*)", "PowerShell(notepad*)",
    # A second Claude Code has none of our gates (its SendMessage reaches the user's other sessions unasked).
    "Bash(claude)", "Bash(claude *)", "Bash(claude.exe*)", "Bash(npx @anthropic-ai/claude-code*)",
    "Bash(cmd /c claude*)", "Bash(cmd //c claude*)",
    "PowerShell(claude)", "PowerShell(claude *)", "PowerShell(claude.exe*)", "PowerShell(npx @anthropic-ai/claude-code*)",
    "EnterPlanMode",  # its own plan mode: only ours has a card, and holds the shell too (plan.py)
]

# Claude Code's own tools that reach outside this line with no permission prompt of their own (SendMessage puts text
# into the user's other Claude Code sessions, which then act on it): every call is put to the user out loud first, by
# an in-process PreToolUse hook (the SDK's initialize + hook_callback over stream-json, no hook script that could fail
# open). No answer, an error or an unknown callback = deny. A CLI that will not take the hook gets them switched off.
GATED_TOOLS = ("SendMessage",)
HOOK_ID = "vc_tool_gate"
LOOK_ID = "vc_looks_only"  # before every tool: 先出方案 (plan.py) lets only looking through, and a command that wipes a drive never goes (wipes.py)
# Peer messages from other sessions must not start turns in a line nobody is listening to.
LINE_SETTINGS = {"crossSessionInbound": "refuse"}

SETTINGS_SERVER = "voiceclaude"  # settings + background jobs (mcp_server.py)
PERMISSION_MODE = "auto"  # every line's: a prompting mode, which decides how other sessions take its messages (relay.py)
DESKTOP_SERVER = "desktop"  # desktop control (desktop.py)
MANAGER_SERVER = "manager"  # the manager line's tools (manager_server.py)


def find_claude(command: str) -> str:
    from . import access
    found = access.find_claude_binary(command)
    if found:
        return found
    raise FileNotFoundError("没装 Claude Code：装官方 Claude Code 并登录，或" + paths.engine_hint() + "。")


def server_spec(script: str) -> dict:
    """An MCP server entry for one of our tool scripts (env is filled in per line by ClaudeSession)."""
    return {"command": sys.executable, "args": ["-X", "utf8", str(ROOT / "voiceclaude" / script)], "env": {}}


def _own_skills_rule() -> list[str]:
    """What the user has added lies outside the project: reading it needs no question. (//c/… is Claude Code's way to write a path on drive C.)"""
    at = paths.OWN_SKILLS_DIR.as_posix()
    return [f"Read(//{at[0].lower()}{at[2:]}/**)"] if re.fullmatch(r"[A-Za-z]:/[^(),*?!\[\]{}]+", at) and own_skills.in_use() else []


def _block_text(content: Any) -> str:
    """The words of a tool result's content (a string, or a list of blocks)."""
    if isinstance(content, list):
        return "".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
    return content if isinstance(content, str) else ""


def desktop_script(cfg: Config) -> str:
    """The desktop tools a line gets: ok-use where it is chosen and installed, else voice-claude's own."""
    from . import ok_use_mcp
    return "ok_use_mcp.py" if getattr(cfg, "desktop_backend", "ok-use") == "ok-use" and ok_use_mcp.is_installed() else "desktop.py"


class ClaudeSession:
    """Events: ('ready', dict) ('text', str) ('tool', {name, input}) ('done', {status, message}) ('exit', code).

    Keyword arguments describe the line this process serves; by default it is a single line in
    cfg.working_directory with our two tool servers and the model/effort from cfg."""

    def __init__(self, cfg: Config, system_prompt: str, on_event: Callable[[str, Any], None], *,
                 cwd: str | None = None, line_id: str = "app", resume: str = "", model: str | None = None,
                 effort: str | None = None, servers: dict[str, dict] | None = None,
                 allowed: list[str] | None = None, extra_env: dict[str, str] | None = None, provider: str = ""):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.on_event = on_event
        self.cwd = os.path.expanduser(cwd or cfg.working_directory)
        self.line_id = line_id
        self.resume = resume or cfg.resume
        # Who answers (claude / deepseek / kimi / openai): this process is Claude Code, and the provider decides
        # the endpoint, the key and the model names it is given (access.env_overrides). GPT through a ChatGPT plan
        # runs on Codex instead (engine_codex.py).
        self.provider = provider or str(getattr(cfg, "provider", "") or "claude")
        self.model = model or self._default_model()
        self.effort = cfg.effort if effort is None else effort
        self.started_with: str | None = None  # the effort this process was told: another one takes a new start
        self.servers = servers
        self.allowed = allowed
        self.extra_env = dict(extra_env or {})
        self.proc: subprocess.Popen | None = None
        self._leaving: subprocess.Popen | None = None  # the one being closed: it may still end what it is at
        self._reader: threading.Thread | None = None
        self._up: tuple[Any, threading.Thread | None, dict | None] | None = None  # the process, its reader, where the answer to its initialize request comes
        self._going = threading.Lock()  # a message goes to it, or is stopped: who comes first
        self.still_goes: Callable[[], None] = lambda: None  # raises when the message on its way is not to go out any more
        self.starts = threading.RLock()  # whoever starts its process anew holds it (the line's)
        self.port = 0  # the control endpoint, handed to the MCP tool servers
        self.session_id = ""
        self.turn_active = False
        self.interrupted = False
        self.access_method = ""  # how this process reaches its provider (access.detect_for): login / api_key / key
        self.api_status = 0  # this turn's vendor refusal, once the user has been told (0: none)
        self.api_retry_said = False  # this turn's "正在重试" said
        self.lost = self._nobody()  # of this turn
        self.turn_done = threading.Event()
        self.turn_done.set()
        self.write_lock = threading.Lock()
        self.fork_at: tuple[str, str | None] | None = None  # rewinding: (last entry to keep, the one dropped prompt or None)
        self.fork_rejected = False
        self._rewind_outcome: dict | None = None  # a rewind waiting to hear whether the truncated resume came up
        self._outcome_lock = threading.Lock()
        self._err_threads: dict[int, threading.Thread] = {}  # per process: its stderr reader, joined before deciding
        self.control_waits: dict[str, dict] = {}  # our control requests waiting for their control_response
        # total_cost_usd and modelUsage are running totals (since Claude Code 2.1.277 they also carry the spend restored
        # with a resumed session): a turn is the change. None = not known (a resumed session we never saw a total of).
        self._cost_seen: float | None = 0.0
        self._models_seen: dict[str, dict] | None = {}
        self._baseline_sid = ""  # the session those totals belong to
        self.baseline_lookup: Callable[[str], dict | None] | None = None  # last saved totals of a session (the ledger)
        # (tool, tool_input, tool_use_id) -> (allow, reason): the spoken gate for GATED_TOOLS; None = always deny
        self.tool_gate: Callable[[str, dict, str], tuple[bool, str]] | None = None
        self.looks_only: Callable[[], bool] = lambda: False  # 先出方案 is on
        self.hooks_unsupported = False  # the CLI refused the hook: GATED_TOOLS are disallowed instead
        self._gated: dict[str, str] = {}  # tool_use_id -> tool: allowed by the gate, its result not seen yet
        self._calls: dict[str, tuple[str, float]] = {}  # tool_use_id -> (tool, when): shown, its result not seen yet
        self._thinking = False  # it is telling what it thinks
        self._writing: dict | None = None  # the tool call being written right now (its arguments still streaming)

    # ---------- arguments ----------

    def _default_model(self) -> str:
        return self.cfg.model if self.provider == "claude" else access.provider_for(self.provider, self.cfg).model

    def default_servers(self) -> dict[str, dict]:
        servers = {SETTINGS_SERVER: server_spec("mcp_server.py")}
        if self.cfg.desktop_enabled:
            servers[DESKTOP_SERVER] = server_spec(desktop_script(self.cfg))
        return servers

    def _mcp_config(self) -> str:
        """Write the MCP server description Claude Code needs (a JSON file is safer than quoting JSON in argv)."""
        servers = {}
        for name, spec in (self.servers if self.servers is not None else self.default_servers()).items():
            spec = {**spec, "env": {**spec.get("env", {}), "VOICECLAUDE_PORT": str(self.port),
                                    "VOICECLAUDE_LINE": self.line_id, **self.extra_env}}
            servers[name] = spec
        d = paths.LINES_DIR / self.line_id
        d.mkdir(parents=True, exist_ok=True)
        path = d / "mcp-config.json"
        path.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=False, indent=2), "utf-8")
        return str(path)

    def _settings_file(self) -> str:
        d = paths.LINES_DIR / self.line_id
        d.mkdir(parents=True, exist_ok=True)
        path = d / "settings.json"
        path.write_text(json.dumps(LINE_SETTINGS, indent=2), "utf-8")
        return str(path)

    def build_args(self) -> list[str]:
        # Our MCP servers gate their actions through the user's spoken approval, so they are allow-listed
        # (otherwise auto mode's checker could reject them before the user ever hears the request).
        servers = self.servers if self.servers is not None else self.default_servers()
        allowed = self.allowed if self.allowed is not None else [f"mcp__{n}" for n in servers] + _own_skills_rule()
        exe = find_claude(self.cfg.command)
        args = [exe, "-p",
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--include-partial-messages",
                "--permission-mode", PERMISSION_MODE, "--model", self.model,
                "--append-system-prompt", " ".join(self.system_prompt.split()),
                "--mcp-config", self._mcp_config(), "--allowedTools", ",".join(allowed),
                "--disallowedTools", ",".join(DENY + (list(GATED_TOOLS) if self.hooks_unsupported else [])),
                "--settings", self._settings_file()]
        if access.plugins_supported(exe) and (skills.SKILLS_ROOT / ".claude-plugin" / "plugin.json").is_file():
            args += ["--plugin-dir", str(skills.SKILLS_ROOT)]  # the bundled skills, straight from the repository
        if self.effort:
            args += ["--effort", self.effort]
        if self.provider == "claude" and access.provider_for("claude", self.cfg).thinking and access.thinking_shown(exe):
            args += access.SHOW_THINKING
        if self.resume:
            args += ["--resume", self.resume]
            if self.fork_at:
                # rewinding: load the conversation up to the end of the kept turn, as a new session (the SDK's flags).
                # --resume-drops-turn checks that everything dropped belongs to ONE turn: only given for one turn.
                at, drops = self.fork_at
                args += ["--fork-session", f"--resume-session-at={at}"] + ([f"--resume-drops-turn={drops}"] if drops else [])
        args.append("--replay-user-messages")  # our prompts come back with their uuid: the rewind points
        if self.cfg.permissions.get("other_connectors") == "deny":
            # Only our own MCP servers and no Claude-in-Chrome: the account's other connectors act without asking.
            args += ["--strict-mcp-config", "--no-chrome"]
        return args

    # ---------- process ----------

    def build_env(self) -> dict[str, str]:
        # Never the variables a host Claude Code session plants in its children (access.without_host_session). The
        # control port and line id reach our MCP servers through mcp-config.json only: the model's own shell does not
        # get them handed over.
        env = {k: v for k, v in access.without_host_session(dict(os.environ)).items()
               if k not in ("VOICECLAUDE_PORT", "VOICECLAUDE_LINE")}
        env.update(self.extra_env)
        # Our tool set is small (two or three servers, ~20 tools). Claude Code's default "tool search" defers MCP tool
        # definitions and costs an extra model round trip (2-3 s) before the first tool use of a turn; loading them
        # upfront is faster (official docs: under ~10-20 tools, load everything). The user's own setting wins.
        env.setdefault("ENABLE_TOOL_SEARCH", "false")
        env.setdefault("CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT", "0")  # our tools may be waiting for the user (default: 30 min)
        env.setdefault("CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "0")  # and stay in the foreground (default: 2 min)
        env.setdefault("CLAUDE_CODE_ENABLE_TASKS", "0")  # its list of steps in one piece (TodoWrite: todos.py), on every model
        env.setdefault("CLAUDE_CODE_ENABLE_TODO_TOOLS", "1")
        env.setdefault("CLAUDE_CODE_DISABLE_CRON", "1")  # its own timers end with its process: schedule_create is ours
        env["CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING"] = "true"  # so a rewind can put edited files back
        # Access method / provider: key, endpoint and model slots go in through the environment; a subscription
        # must not be shadowed by a stray key.
        st = access.detect_for(self.provider, self.cfg.command, cfg=self.cfg)
        self.access_method = st.method
        for k, v in access.env_overrides(st, self.cfg).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return env

    def start(self):
        if testing.under_test_runner():
            raise RuntimeError(testing.REFUSAL)
        self.started_with = self.effort
        args = self.build_args()
        log.info("[%s] starting claude in %s: %s", self.line_id, self.cwd, " ".join(args[:12]))
        env = self.build_env()
        proc = subprocess.Popen(
            args, cwd=self.cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        slot = None if self.hooks_unsupported else {"id": "init_" + uuid.uuid4().hex[:10], "event": threading.Event(), "response": None}
        self._reader = reader = threading.Thread(target=self._read, args=(proc,), daemon=True, name=f"claude-out-{self.line_id}")
        self.proc, self._up = proc, (proc, reader, slot)  # (it may go at once, and its reader start another one, before this is through)
        self.turn_active = False
        self.resume_failed = False
        self._seed_baseline()
        self.turn_done.set()
        err = threading.Thread(target=self._read_err, args=(proc,), daemon=True, name=f"claude-err-{self.line_id}")
        self._err_threads = {id(proc): err}
        err.start()
        reader.start()
        if slot is not None:
            self._initialize(proc, slot)

    # ---------- the gate for Claude Code's own outward tools ----------

    HOOK_TIMEOUT = 86_400  # seconds Claude Code waits for a hook's answer: the question waits for the user
    GATE_DEADLINE = HOOK_TIMEOUT - 30  # we answer "no" by then ourselves
    INIT_TIMEOUT = 60.0

    def _initialize(self, proc: Any, slot: dict) -> None:
        """Before the first message: register the PreToolUse hook for GATED_TOOLS (answered in _answer_control)."""
        self.control_waits[slot["id"]] = slot
        self._write({"type": "control_request", "request_id": slot["id"], "request": {
            "subtype": "initialize",
            "hooks": {"PreToolUse": [{"matcher": "|".join(GATED_TOOLS), "hookCallbackIds": [HOOK_ID],
                                      "timeout": self.HOOK_TIMEOUT}, {"hookCallbackIds": [LOOK_ID], "timeout": 60}]}}}, proc)

    def _await_init(self) -> tuple[Any, threading.Thread | None]:
        """The process for a message, and its reader. The first one waits for the hook to be in place there. Refused or no answer: start again with the
        gated tools switched off, so they can never run unasked. Raises as _still does."""
        proc, reader, slot = self._up or (self.proc, None, None)
        deadline = time.monotonic() + self.INIT_TIMEOUT
        while slot is not None and not slot["event"].wait(0.1) and time.monotonic() < deadline:
            self._still(proc, reader)
        self._still(proc, reader)
        if slot is None:
            return proc, reader
        r = slot["response"] or {}
        body = r.get("response") if isinstance(r.get("response"), dict) else {}
        if r.get("subtype") == "success" and body.get("hooks_applied", True) is not False:
            return proc, reader
        log.warning("[%s] Claude Code did not take the tool gate (%s); %s switched off for this line", self.line_id,
                    r.get("error") or ("no answer" if not r else "hooks not applied"), ", ".join(GATED_TOOLS))
        self.hooks_unsupported = True
        with self.starts:
            self._still(proc, reader)  # (the brake may have started another one)
            self.close()
            self.start()
            return (self._up or (self.proc, None))[:2]

    def _still(self, proc: Any, reader: threading.Thread | None) -> None:
        """Raises when the message on its way is not to go to this process any more."""
        self.still_goes()
        if proc is None or self.proc is not proc or proc.poll() is not None:
            raise Unsent(GONE, reader)

    def _answer_control(self, d: dict, asker: Any = None) -> None:
        """A control request from Claude Code. hook_callback for a gated tool: the spoken gate decides; anything
        else is refused. Runs on its own thread (the question waits for the user). asker: the process that asks."""
        rid = d.get("request_id")
        req = d.get("request") if isinstance(d.get("request"), dict) else {}
        if req.get("subtype") != "hook_callback":
            self._write({"type": "control_response", "response": {"subtype": "error", "request_id": rid,
                                                                   "error": "not supported"}})
            return
        inp = req.get("input") if isinstance(req.get("input"), dict) else {}
        tool = str(inp.get("tool_name") or "")
        tool_input = inp.get("tool_input") if isinstance(inp.get("tool_input"), dict) else {}
        tool_use_id = str(req.get("tool_use_id") or inp.get("tool_use_id") or "")
        allow, why = False, "没有经过用户同意，没有执行。"
        if req.get("callback_id") == LOOK_ID:
            held = self.looks_only() and not plan.looks(tool, tool_input)
            command = {"command": str(tool_input.get("command") or ""), "cwd": str(inp.get("cwd") or self.cwd)}
            no = wipes.judge(**command) if tool in wipes.SHELLS and not held else None
            asks = tool in wipes.SHELLS and not held and no is None and wipes.empties_bin(command["command"])
            if not held and not asks and no is None:  # no word on it: whatever decides otherwise does
                self._write({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {}}})
                return
            why = no.told if no else wipes.ASKS if asks else plan.REFUSED
            if no and self.tool_gate is not None:
                try:
                    self.tool_gate(tool, command, tool_use_id)  # it notes it down
                except Exception:  # (without an answer from here Claude Code would go on)
                    log.exception("[%s] could not note down what was not done", self.line_id)
        elif req.get("callback_id") == HOOK_ID and tool in GATED_TOOLS and self.tool_gate is not None:
            out: dict = {}

            def ask():
                try:
                    out["v"] = self.tool_gate(tool, tool_input, tool_use_id)
                except Exception:
                    log.exception("[%s] tool gate failed", self.line_id)
                    out["v"] = (False, "批准出了错，没有执行。")

            t = threading.Thread(target=ask, daemon=True, name=f"claude-gate-{self.line_id}")
            t.start()
            t.join(self.GATE_DEADLINE)
            allow, why = out.get("v") or (False, "等用户批准等得太久，没有执行。")
        if self.proc is not asker:
            log.info("[%s] gate %s: the process that asked is gone", self.line_id, tool or req.get("callback_id"))
            return  # nothing for the next one
        if allow:
            self._gated[tool_use_id] = tool
        log.info("[%s] gate %s: %s", self.line_id, tool or req.get("callback_id"), "allow" if allow else "deny")
        self._write({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": {
            "hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow" if allow else "deny",
                                   "permissionDecisionReason": why or ("用户同意了。" if allow else "用户没有同意。")}}}})

    def _gated_results(self, d: dict) -> None:
        """The outcome of a gated tool the user allowed (a subagent's too): ('gated_result', {tool, tool_use_id, ok,
        text})."""
        content = (d.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in self._gated:
                tool = self._gated.pop(b["tool_use_id"])
                self.on_event("gated_result", {"tool": tool, "tool_use_id": b["tool_use_id"],
                                               "ok": not b.get("is_error"), "text": _block_text(b.get("content"))})

    def restart(self, model: str | None = None, provider: str | None = None, fresh: bool = False):
        """Reconnect, optionally on another model and/or provider, continuing the same conversation (Claude Code
        --resume); fresh=True starts a new conversation instead (when the old one cannot be resumed elsewhere)."""
        self.close()
        if provider:
            self.provider = provider
            self.model = model or self._default_model()
        elif model:
            self.model = model
        if fresh:
            self.session_id, self.resume, self.fork_at = "", "", None
        elif self.session_id:
            self.resume = self.session_id
        self.start()

    REWIND_SETTLE = 1.5  # seconds a truncated resume must stay up (Claude Code refuses one within half a second)
    REWIND_TIMEOUT = 20.0

    def rewind_to(self, keep: dict, drop: dict, single: bool = True) -> None:
        """Continue this conversation only up to the end of the turn `keep` (Claude Code's truncating resume, as a
        forked session); the turn `drop` and everything after it are gone. `single`: exactly one turn is dropped, so
        --resume-drops-turn can guard it. Returns once the resumed process is up; if Claude Code refuses or it exits,
        the line goes back to the conversation as it was and this raises."""
        at, prompt = keep.get("last"), drop.get("prompt")
        if not (at and self.session_id) or (single and not prompt):
            raise RuntimeError("找不到撤回的位置（这几轮的记录不全）")
        old, before = self.session_id, self.fork_at
        if before is not None:
            single = False  # the first rewind's fork is not made yet: the base session still holds the turns it dropped
        self.close()
        self.fork_at, self.fork_rejected, self.resume = (at, prompt if single else None), False, old
        outcome = {"event": threading.Event(), "ok": None, "why": ""}
        self._rewind_outcome = outcome
        started = time.monotonic()
        try:
            self.start()
            threading.Thread(target=self._await_loaded, args=(outcome, started), daemon=True,
                             name=f"claude-rewind-{self.line_id}").start()
            outcome["event"].wait(self.REWIND_TIMEOUT + self.REWIND_SETTLE + 1)
        finally:
            self._rewind_outcome = None
        if outcome["ok"] is not True:
            log.warning("[%s] rewind refused: %s; back to conversation %s as it was", self.line_id, outcome["why"], old[:8])
            self.close()
            # back to where the line was: the conversation as it was, or the earlier rewind still waiting to be made
            self.fork_at, self.fork_rejected, self.resume, self.session_id = before, False, old, old
            self.start()
            raise RuntimeError(outcome["why"] or "续接没有起来")

    def _await_loaded(self, outcome: dict, started: float) -> None:
        """The truncated resume is up when the process answers a harmless control request (mcp_status) and is still
        running REWIND_SETTLE seconds after it started; its exit or refusal is reported by _read instead."""
        rid = "up_" + uuid.uuid4().hex[:10]
        slot = {"event": threading.Event(), "response": None}
        self.control_waits[rid] = slot
        self._write({"type": "control_request", "request_id": rid, "request": {"subtype": "mcp_status"}})
        slot["event"].wait(self.REWIND_TIMEOUT)
        self.control_waits.pop(rid, None)
        rest = self.REWIND_SETTLE - (time.monotonic() - started)
        if rest > 0:
            time.sleep(rest)
        with self._outcome_lock:
            if outcome["ok"] is None:
                alive = self.proc is not None and self.proc.poll() is None
                outcome["ok"], outcome["why"] = (True, "") if alive else (False, "续接的进程没有起来")
                outcome["event"].set()

    def rewind_files(self, user_message_id: str, dry_run: bool = False, timeout: float = 30.0) -> dict:
        """Put the files back the way they were at that user message (Claude Code's file checkpointing restores EVERY
        file it tracks in the session, not only the dropped turns' ones; a file made later is deleted). dry_run: only
        report. Returns ok, error, files (Claude Code's filesChanged; None when it does not say) and skipped (links
        left alone for safety)."""
        if self.proc is None or not user_message_id:
            return {"ok": False, "error": "Claude 不在运行" if self.proc is None else "不知道从哪一句开始改回", "files": None, "skipped": 0}
        rid = "rw_" + uuid.uuid4().hex[:10]
        slot = {"event": threading.Event(), "response": None}
        self.control_waits[rid] = slot
        request = {"subtype": "rewind_files", "user_message_id": user_message_id}
        if dry_run:
            request["dry_run"] = True
        self._write({"type": "control_request", "request_id": rid, "request": request})
        if not slot["event"].wait(timeout):
            self.control_waits.pop(rid, None)
            return {"ok": False, "error": "Claude 没有回应", "files": None, "skipped": 0}
        resp = slot["response"] or {}
        if resp.get("subtype") == "error":
            return {"ok": False, "error": str(resp.get("error") or "出错了"), "files": None, "skipped": 0}
        r = resp.get("response") if isinstance(resp.get("response"), dict) else {}
        files = r.get("filesChanged")
        ok = r.get("canRewind", True) is not False and not r.get("error")
        return {"ok": ok, "error": str(r.get("error") or ("改不回去" if not ok else "")),
                "files": [str(f) for f in files] if isinstance(files, list) else None, "skipped": int(r.get("skippedLinks") or 0)}

    def send(self, text: str):
        """Returns once the process has it. Raises when it does not get there; Unsent when that process went away, or another took its place."""
        proc, reader = self._await_init()
        if self.hooks_unsupported and self.looks_only():
            raise RuntimeError(plan.TOO_OLD)
        if not self.turn_done.wait(timeout=3):  # (the line has waited for its end: line.py)
            log.warning("[%s] the turn before is still running; sending anyway", self.line_id)
        with self._going:
            self._still(proc, reader)
            self.interrupted = False
            self.api_status, self.api_retry_said = 0, False
            self.lost = self._nobody()
            self.turn_done.clear()
            self.turn_active = True
            if self._write({"type": "user", "message": {"role": "user", "content": text}}, proc) is False:
                self.turn_active = False
                self.turn_done.set()
                raise Unsent(GONE, reader)

    def interrupt(self):
        with self._going:
            if self.turn_active:
                self.interrupted = True
                self.lost.over.set()
                self._write({"type": "control_request", "request_id": str(uuid.uuid4()),
                             "request": {"subtype": "interrupt"}})

    def close(self):
        self._writing_done()  # a call half written goes with the process
        self.lost.over.set()
        proc, self.proc = self.proc, None  # the reader sees proc is not self.proc and stays quiet about its end
        if proc and proc.poll() is None:
            self._leaving = proc
            try:
                proc.stdin.close()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
            if self._reader is not threading.current_thread() and self._reader is not None and self._reader.is_alive():
                self._reader.join(1)  # its last lines
            self._leaving = None

    def kill(self):
        """The emergency brake: the whole process tree (claude, its tool servers, any command it is running)."""
        self._writing_done()
        self.lost.over.set()
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        self.turn_active = False
        self.turn_done.set()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _write(self, obj: dict, to: Any = None) -> bool:
        """to: this process and no other. False: it did not get there."""
        with self.write_lock:
            proc = self.proc
            if proc is None or to not in (None, proc):  # it has just exited (a refused rewind's check, say): nothing to write to
                log.debug("[%s] no claude process to write to", self.line_id)
                return False
            try:
                proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                return True
            except (OSError, ValueError, AttributeError):
                log.warning("[%s] claude stdin closed", self.line_id, exc_info=True)
                return False

    def _read_err(self, proc):
        for line in proc.stderr:
            text, own = line.rstrip(), proc is self.proc  # (one that was closed says nothing about the next)
            if own and "No conversation found" in text:
                self.resume_failed = True  # the id given to --resume is not a Claude Code conversation here
            if own and "Resume rejected by --resume-drops-turn" in text:
                self.fork_rejected = True  # the rewound range holds something we did not see: resume plainly
            if "unrecognized_model" in text:
                # Claude Code noting that the model name is not one of its own: expected on a DeepSeek / GPT line
                log.debug("[%s] claude stderr (expected on a non-Claude provider): %s", self.line_id, text)
                continue
            log.info("[%s] claude stderr: %s", self.line_id, text)

    def _read(self, proc):
        for line in proc.stdout:
            line = line.strip()
            if not line or proc is not self.proc and proc is not self._leaving:  # it was closed, and what it still says is not the next one's
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                log.debug("non-json from claude: %s", line[:200])
                continue
            try:
                self._handle(d)
            except Exception:
                log.exception("bad claude event: %s", line[:300])
        code = proc.wait()
        err = self._err_threads.get(id(proc))
        if err is not None:
            err.join(2)  # its last lines (a refusal, "No conversation found") must be read before deciding anything
        if proc is not self.proc:
            return  # closed on purpose (restart / quit / kill)
        self.turn_active = False
        self.turn_done.set()
        out = self._rewind_outcome
        if out is not None:
            with self._outcome_lock:
                if out["ok"] is None:  # a rewind is waiting: this truncated resume did not come up
                    out["ok"] = False
                    out["why"] = ("Claude Code 不接受这次撤回（那几轮里有没看到的内容）" if self.fork_rejected
                                  else f"续接的进程退出了（{code}）")
                    self.proc = None
                    out["event"].set()
                    return
        if self.fork_at and self.fork_rejected:
            # the SDK's advice: drop the fork target and resume plainly rather than retrying the same request (the switchboard does)
            log.warning("[%s] the rewind was refused by Claude Code; continuing the conversation as it was", self.line_id)
            self.fork_at, self.fork_rejected = None, False
            self.on_event("rewind_failed", {})
        self.on_event("exit", code)

    WRITING_AFTER = 3.0  # seconds a tool call's arguments have been streaming before the window is told
    WRITING_EVERY = 2.0  # then at most this often

    def _watch_writing(self, ev: dict) -> None:
        """('writing', {tool, chars, seconds, done}) while a tool call's arguments are still being written (a long
        type_text takes the model a minute, with nothing to show or say): so the user can see work is going on and
        does not stop it half way. Only once it has gone on WRITING_AFTER seconds; done=True when the call is complete
        or the turn ends."""
        kind = ev.get("type")
        if kind == "content_block_start" and (ev.get("content_block") or {}).get("type") == "tool_use":
            self._writing_done()
            self._writing = {"index": ev.get("index"), "tool": str(ev["content_block"].get("name") or ""),
                             "started": time.monotonic(), "chars": 0, "told": 0.0}
        elif kind == "content_block_delta" and self._writing and (ev.get("delta") or {}).get("type") == "input_json_delta":
            w, now = self._writing, time.monotonic()
            w["chars"] += len(str(ev["delta"].get("partial_json") or ""))
            if now - w["started"] >= self.WRITING_AFTER and now - w["told"] >= self.WRITING_EVERY:
                w["told"] = now
                self.on_event("writing", {"tool": w["tool"], "chars": w["chars"], "seconds": round(now - w["started"]),
                                          "done": False})
        elif kind == "content_block_stop" and self._writing and ev.get("index") == self._writing["index"]:
            self._writing_done()

    def _writing_done(self) -> None:
        w, self._writing = self._writing, None
        if w and w["told"]:
            self.on_event("writing", {"tool": w["tool"], "chars": w["chars"],
                                      "seconds": round(time.monotonic() - w["started"]), "done": True})

    USAGE_FIELDS = ("input", "output", "cache_read", "cache_write", "web_search", "cost")
    _MODEL_USAGE_KEYS = {"input": "inputTokens", "output": "outputTokens", "cache_read": "cacheReadInputTokens",
                         "cache_write": "cacheCreationInputTokens", "web_search": "webSearchRequests", "cost": "costUSD"}

    def _seed_baseline(self) -> None:
        """The totals a new process starts from. A new conversation: zero. The same session resumed again: what this
        object last saw. Another resumed session: its last saved totals (the ledger), else not known. A rewind (a
        truncating resume) restores only part of the spend: not known either."""
        if not self.resume:
            self._cost_seen, self._models_seen = 0.0, {}
        elif self.fork_at:
            self._models_seen, self._cost_seen = None, None
        elif self.resume != self._baseline_sid:
            saved = self.baseline_lookup(self.resume) if self.baseline_lookup else None
            if isinstance(saved, dict) and isinstance(saved.get("models"), dict):
                self._models_seen, self._cost_seen = dict(saved["models"]), saved.get("cost")
            else:
                self._models_seen, self._cost_seen = None, None
        self._baseline_sid = self.resume or ""

    def _report_usage(self, d: dict) -> None:
        """'tokens': this turn's main loop (result.usage, for the line under the reply). 'all_tokens' and the cost: the
        change in modelUsage per model since the last result, which also counts subagents, compaction and helper models
        (the SDK docs: prefer modelUsage for accounting). When the totals before are not known (a resumed session never
        seen) or went down, the turn counts only its own tokens and no cost, and the totals restart from here."""
        u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
        tokens = {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                  "cache_read": int(u.get("cache_read_input_tokens") or 0),
                  "cache_write": int(u.get("cache_creation_input_tokens") or 0)}
        now = {}
        for name, mu in (d.get("modelUsage") or {}).items():
            if isinstance(mu, dict):
                now[name] = {k: (float(mu.get(src) or 0) if k == "cost" else int(mu.get(src) or 0))
                             for k, src in self._MODEL_USAGE_KEYS.items()}
                now[name]["canonical"] = str(mu.get("canonicalModel") or name)
                now[name]["basis"] = str(mu.get("costBasis") or "list")
        total = d.get("total_cost_usd")
        deltas, known = {}, self._models_seen is not None
        if now and known:
            for name, cur in now.items():
                before = self._models_seen.get(name) or {}
                delta = {k: cur[k] - (before.get(k) or 0) for k in self.USAGE_FIELDS}
                if any(v < -1e-9 for v in delta.values()):
                    known = False  # the totals went down (a truncated rewind, another process): start over from here
                    break
                deltas[name] = delta
        if now and known:
            all_tokens = {k: sum(int(x[k]) for x in deltas.values()) for k in self.USAGE_FIELDS if k != "cost"}
            cost = round(sum(x["cost"] for x in deltas.values()), 6)
        elif not now and self._cost_seen is not None and isinstance(total, (int, float)) and total >= self._cost_seen:
            all_tokens, cost = dict(tokens), round(float(total) - self._cost_seen, 6)  # an engine without modelUsage
        else:
            all_tokens, cost = dict(tokens), None
        lead = max(deltas or now or {"": {}}, key=lambda n: (deltas.get(n) or now.get(n) or {}).get("output", 0))
        model = now[lead]["canonical"] if lead in now else self.model
        basis = now[lead]["basis"] if lead in now else "list"
        by_model = [{"model": now[n]["canonical"], **{k: v for k, v in x.items()}} for n, x in deltas.items()]
        if now:
            self._models_seen = {n: {k: cur[k] for k in self.USAGE_FIELDS} for n, cur in now.items()}
        if isinstance(total, (int, float)):
            self._cost_seen = float(total)
        if any(tokens.values()) or any(all_tokens.values()) or cost:
            self.on_event("usage", {"model": model, "tokens": tokens, "all_tokens": all_tokens, "cost_usd": cost,
                                    "cost_basis": basis, "by_model": by_model, "session": self.session_id,
                                    "baseline": {"models": self._models_seen, "cost": self._cost_seen}})

    def _handle(self, d: dict):
        t = d.get("type")
        if t == "control_request":
            if self._leaving is not None:
                return  # nobody is asked for one that is going
            threading.Thread(target=self._answer_control, args=(d, self.proc), daemon=True,
                             name=f"claude-control-{self.line_id}").start()
            return
        if t == "user" and self._gated:
            self._gated_results(d)
        if d.get("parent_tool_use_id"):
            self.on_event("beat", {})  # subagent chatter: only that somebody is at it
            return
        if t == "system" and d.get("subtype") == "init":
            if self.fork_at and d.get("session_id") and d.get("session_id") != self.resume:
                self.fork_at = None  # the forked session exists now; later restarts resume it plainly
            self.session_id = d.get("session_id") or self.session_id
            self._baseline_sid = self.session_id  # the totals from here on are this session's (a fork's new id too)
            self.on_event("ready", d)
        elif t == "system" and d.get("subtype") == "api_retry":
            self._on_api_retry(d)
        elif t == "conversation_reset":
            self._cost_seen, self._models_seen = 0.0, {}  # the running totals start again
        elif t == "rate_limit_event":
            info = d.get("rate_limit_info")
            if isinstance(info, dict):
                self.on_event("limits", info)
        elif t == "control_response":
            r = d.get("response") or {}
            slot = self.control_waits.pop(str(r.get("request_id", "")), None)
            if slot is not None:
                slot["response"] = r
                slot["event"].set()
        elif t == "user":
            # replayed prompts (--replay-user-messages) and tool results: the rewind points of the current turn
            u = d.get("uuid")
            content = (d.get("message") or {}).get("content")
            tool_result = isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
            if u:
                self.on_event("mark", {"last": u} if tool_result else {"prompt": u, "last": u})
            for b in content if tool_result else []:
                if isinstance(b, dict) and b.get("tool_use_id") in self._calls:
                    name, t0 = self._calls.pop(b["tool_use_id"])
                    self.on_event("tool_result", {"id": b["tool_use_id"], "name": name, "ok": not b.get("is_error"),
                                                  "output": session_store.both_ends(_block_text(b.get("content")), session_store.MAX_TOOL_OUTPUT_CHARS),
                                                  "duration_ms": int((time.monotonic() - t0) * 1000)})
        elif t == "stream_event":
            ev = d.get("event", {})
            delta = (ev.get("delta") or {}) if ev.get("type") == "content_block_delta" else {}
            if delta.get("type") == "text_delta":
                self.on_event("text", delta["text"])
            elif delta.get("type") == "thinking_delta":
                self._thinking = True
                self.on_event("thought", {"text": str(delta.get("thinking") or ""), "done": False})
            else:
                if self._thinking and ev.get("type") == "content_block_stop":
                    self._thinking = False
                    self.on_event("thought", {"text": "", "done": True})
                self._watch_writing(ev)
        elif t == "assistant":
            if d.get("uuid"):
                self.on_event("mark", {"last": d["uuid"]})
            for block in d.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    self._calls[str(block.get("id") or "")] = (str(block.get("name") or ""), time.monotonic())
                    self.on_event("tool", {"name": block.get("name", ""), "input": block.get("input", {}), "id": block.get("id") or ""})
        elif t == "result":
            self._writing_done()
            self._report_usage(d)
            message = d.get("result") if isinstance(d.get("result"), str) else ""
            if d.get("is_error") and not message and isinstance(d.get("errors"), list):
                message = "；".join(str(x) for x in d["errors"])
            if d.get("is_error") and not self.api_status and (d.get("api_error_status") or d.get("terminal_reason") == "api_error"):
                # the vendor refused (402 balance, say): Claude Code's whole answer is "API Error: 402 ...", never streamed
                proc = self.proc
                self._api_error(int(d.get("api_error_status") or 0), "", message or "", retrying=False)
                if proc is not self.proc:  # it took seconds, and it was replaced meanwhile: this is not the next one's end
                    return
            self.lost.over.set()
            self.lost = self._nobody()  # (it may begin a turn by itself)
            status = "interrupted" if self.interrupted else ("error" if d.get("is_error") else "ok")
            asked, self.turn_active = self.turn_active, False
            self.turn_done.set()  # before the event: what follows a turn (a record nudge) is sent from inside it
            self.on_event("done", {"status": "error" if self.api_status else status, "message": message or "",
                                   "subtype": d.get("subtype"), "api_status": self.api_status, **({} if asked else {"unasked": True})})

    def _nobody(self) -> network.Lost:
        """What tells the user when nobody answers."""
        return network.Lost(lambda event: self.on_event("api_error", event))

    def _api_error(self, status: int, kind: str, raw: str, retrying: bool) -> None:
        if not retrying and not status and _NOBODY.search(raw):
            url, windows = access.address(self.provider, self.cfg)
            if self.lost.ends(url or access.CLAUDE_URL, access.vendor(self.provider, self.cfg), raw, windows):
                self.api_status = -1
            return
        text = access.api_error_line(self.provider, status, kind, raw, self.access_method, retrying, cfg=self.cfg)
        if not retrying:
            self.api_status = status or -1
        log.info("[%s] vendor refused the request (%s %s): %s", self.line_id, status, kind, text)
        self.on_event("api_error", {"status": status, "kind": kind, "text": text, "final": not retrying})

    def _on_api_retry(self, d: dict) -> None:
        """Claude Code is about to try a refused request again. A lasting refusal (a bad key, no balance) is told at
        once and the turn stopped: ten retries over three minutes would only be silence. A passing one (rate limit, a
        busy server) is told once, and the retries go on. A Claude login gets one retry first (its token may have just
        been refreshed)."""
        if self.api_status:
            return
        try:
            status = int(d.get("error_status") or 0)
        except (TypeError, ValueError):
            status = 0
        kind = str(d.get("error") or "")
        lasting = status in access.LASTING_API_STATUSES or kind in ("authentication_failed", "billing_error")
        if lasting and (self.provider != "claude" or self.access_method == "api_key" or int(d.get("attempt") or 0) >= 2):
            self._api_error(status, kind, "", retrying=False)
            self.interrupt()
        elif not status and kind in ("", "unknown"):  # (Claude Code has no number and no word for it when nobody answered)
            url, windows = access.address(self.provider, self.cfg)
            self.lost.again(url or access.CLAUDE_URL, access.vendor(self.provider, self.cfg), windows)
        elif not lasting and not self.api_retry_said:
            self.api_retry_said = True
            self._api_error(status, kind, "", retrying=True)
