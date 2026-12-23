"""The native engine: DeepSeek, Kimi and GPT (API key) answered straight from Python, with no Claude Code and no
translation layer. Standard library only (HTTP + server-sent events).

A turn is a loop: the model answers or asks for tools, the tools run here (files, commands, web) or on voice-claude's
own tool servers and ok-use (mcp_client.py, the same ones Claude Code lines use), and the results go back until it
answers. Changing a file, a risky command and anything ok-use calls high-risk goes through voice-claude's one spoken
gate (`ask`). Every turn, tool call and file change is kept in the line's SessionStore, which is also what the engine
starts from after a restart or a switch of models.

Same surface as ClaudeSession and CodexSession: start / send / interrupt / close / kill / restart / rewind.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import platform
import queue
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable

from . import access, files, mcp_client, native_files, ok_use_mcp, risk, session_store, testing, web_search
from .config import Config

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 60
MAX_CONTEXT_CHARS = 300_000  # all three vendors take 1M tokens or near it; shorter answers faster and costs less
KEEP_AFTER_COMPACT = 0.6  # trimmed to this share, so the vendor's prompt cache is broken rarely and not on every turn
MAX_TOOL_RESULT_CHARS = 30_000
IMAGE_CHARS = 4_000  # what a picture counts for in those limits
RETRY_STATUS = {0, 408, 409, 429, 500, 502, 503, 504, 529}
RETRY_WAITS = (1.0, 3.0, 8.0)

# Native OpenAI-compatible Chat Completions endpoints (China-friendly direct routes for DeepSeek & Kimi)
OPENAI_COMPAT_URLS = {
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "kimi": "https://api.moonshot.cn/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
}


def native_chat_url(pid: str, cfg: Config | None = None) -> str:
    """Resolve the OpenAI-compatible `/chat/completions` URL for a provider."""
    over = dict((getattr(cfg, "providers", None) or {}).get(pid, {})) if cfg is not None else {}
    if over.get("chat_url"):
        return str(over["chat_url"]).strip()
    if over.get("openai_base_url"):
        return str(over["openai_base_url"]).rstrip("/") + "/chat/completions"
    if over.get("base_url"):
        # If user configured an Anthropic-style base_url (e.g. https://api.moonshot.ai/anthropic), convert cleanly
        b = str(over["base_url"]).rstrip("/")
        if b.endswith("/anthropic"):
            return b[:-len("/anthropic")] + "/v1/chat/completions"
        if b.endswith("/chat/completions"):
            return b
        return b + "/chat/completions"
    return OPENAI_COMPAT_URLS.get(pid, "https://api.deepseek.com/v1/chat/completions")


def chat_model(model: str) -> str:
    """The model id as the vendor's own API takes it: "kimi-k3[1m]" is Claude Code's spelling of kimi-k3."""
    return re.sub(r"\[[^\]]*\]$", "", model or "").strip()


def sees_images(provider: str, model: str, cfg: Config | None = None) -> bool:
    """Can this model look at pictures? ([providers.<id>] vision = true / false overrides)"""
    over = (getattr(cfg, "providers", None) or {}).get(provider, {}) if cfg is not None else {}
    if "vision" in over:
        return bool(over["vision"])
    m = chat_model(model).lower()
    if provider == "deepseek":
        return m.startswith("deepseek-flash")
    if provider == "kimi":
        return m.startswith(("kimi-k3", "kimi-k2.6"))
    return provider == "openai"


def request_options(provider: str, model: str, effort: str, thinking: bool, cfg: Config | None = None) -> dict[str, Any]:
    """Thinking on / off and how hard, in the vendor's own fields."""
    m, effort = chat_model(model).lower(), (effort or "").lower()
    level = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "high", "max": "max"}.get(effort, "")
    out: dict[str, Any] = {}
    if provider == "deepseek":
        if not thinking:
            out["thinking"] = {"type": "disabled"}
        elif level:
            out["reasoning_effort"] = level
    elif provider == "kimi":
        if m.startswith("kimi-k3"):  # always thinks; without the field it thinks as hard as it can
            out["reasoning_effort"] = level or "low"
        elif m.startswith("kimi-k2.6") and not thinking:
            out["thinking"] = {"type": "disabled"}
    over = (getattr(cfg, "providers", None) or {}).get(provider, {}) if cfg is not None else {}
    if isinstance(over.get("extra_body"), dict):
        out.update(over["extra_body"])
    return out


# ---------- the built-in tools ----------

def _tool(name: str, description: str, required: tuple = (), **props: tuple[str, str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": t, "description": d} for k, (t, d) in props.items()}, "required": list(required)}}}


def _builtin_tool_schemas() -> list[dict[str, Any]]:
    path = ("string", "文件路径：绝对路径，或相对于工作目录")
    return [
        _tool("read_file", "读一个文件。文本带行号返回；图片（png、jpg、gif、webp、bmp）直接给你看。行号和后面的冒号不是文件内容。", ("path",),
              path=path, start_line=("integer", "从第几行开始，默认 1"), end_line=("integer", "到第几行，默认读到够长为止")),
        _tool("edit_file", "改已有文件里的一段：把 old_text 换成 new_text，别处一个字不动。改已有文件优先用它。会先自动问用户，你不用先问；"
              "用户不同意就不要再试。", ("path", "old_text", "new_text"),
              path=path, old_text=("string", "要换掉的原文，和文件里一字不差，并且只出现一次（多带几行上下文）"),
              new_text=("string", "换成的内容"), replace_all=("boolean", "把每一处都换掉，默认只换唯一的一处")),
        _tool("write_file", "新建一个文件，或把整个文件重写。重写已有文件会先自动问用户。只改一部分用 edit_file。", ("path", "content"),
              path=path, content=("string", "文件的完整内容")),
        _tool("list_dir", "列出一个文件夹里的文件和子文件夹。", path=("string", "文件夹路径，默认工作目录")),
        _tool("search_files", "在文件夹里（含子文件夹）找：给 pattern 就按内容找，返回 文件:行号: 内容；只给 glob 就按文件名找。",
              pattern=("string", "要找的文字或正则表达式，不分大小写"), glob=("string", "只看这样的文件名，例如 *.py"),
              path=("string", "从哪个文件夹找起，默认工作目录")),
        _tool("run_shell", "在工作目录里运行一条命令，等它结束，返回退出码和输出。这台电脑是 Windows，默认用 PowerShell 5.1（没有 && 和 ||，"
              "用 ; 隔开）；要用 cmd 的写法就给 shell=\"cmd\"。删除、覆盖、结束程序、改系统、往外发东西的命令会先自动问用户，被拒绝就不要换个写法再试。"
              "看文件和改文件用上面的工具，不要用命令。要跑超过两分钟的用 run_in_background。", ("command",),
              command=("string", "命令"), shell=("string", "powershell（默认）或 cmd"), timeout=("integer", "最多等多少秒，默认 120，最多 600")),
        _tool("web_search", "上网搜索（国内直连），返回标题、网址和摘要。", ("query",), query=("string", "搜什么"), limit=("integer", "几条，1 到 10，默认 5")),
        _tool("web_fetch", "读一个网页的正文。", ("url",), url=("string", "http:// 或 https:// 开头的网址")),
    ]


RECORD_TOOL = "mcp__voiceclaude__record"
NO_EYES = ("这个模型看不了图，图没有给你，不要编图里的样子。告诉用户你看不了图，要看得换一个能看图的模型；"
           "这个对话里之前看过图、写在回答里的，可以照着说，说明是之前看到的。")
OWN_WEB_TOOLS = {"web_search", "web_fetch"}  # voice-claude's tool server has these too: the built-in ones are used


# ---------- one streamed answer ----------

class NativeApiError(RuntimeError):
    """status 0: no answer at all (no network, a timeout, a dropped connection)."""

    def __init__(self, status: int, message: str, kind: str = ""):
        super().__init__(message)
        self.status = status
        self.raw = message
        self.kind = kind


def _error_text(raw: str) -> tuple[str, str]:
    """The vendor's own sentence and its type (or code) out of an error body."""
    try:
        d = json.loads(raw)
    except ValueError:
        return raw, ""
    e = d.get("error", d) if isinstance(d, dict) else d
    return (str(e.get("message") or raw), str(e.get("type") or e.get("code") or "")) if isinstance(e, dict) else (str(e), "")


def _read_stream(req: urllib.request.Request, timeout: float, lines: queue.Queue, held: dict) -> None:
    """In its own thread, so a stop never waits for the network: the answer's lines, then None or the exception."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            held["resp"] = resp
            for raw in resp:
                lines.put(raw)
                if held.get("stop"):
                    return
        lines.put(None)
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")[:2000]
        except Exception:
            body = ""
        said, kind = _error_text(body)
        lines.put(NativeApiError(e.code, said or str(e), kind))
    except Exception as e:
        lines.put(NativeApiError(0, str(getattr(e, "reason", "") or e) or type(e).__name__))


def _hang_up(held: dict) -> None:
    held["stop"] = True
    try:
        held["resp"].fp.raw._sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass  # not connected yet, or done: the thread ends by itself


def _usage(u: dict) -> dict[str, int]:
    """Tokens as usage.py counts them: `input` is what was not read from the vendor's cache."""
    details = u.get("prompt_tokens_details") or {}
    read = int(details.get("cached_tokens") or u.get("prompt_cache_hit_tokens") or u.get("cached_tokens") or 0)
    write = int(details.get("cache_write_tokens") or 0)
    return {"input": max(0, int(u.get("prompt_tokens") or 0) - read - write), "output": int(u.get("completion_tokens") or 0),
            "cache_read": read, "cache_write": write}


def _stream_openai_compat(url: str, api_key: str, payload: dict[str, Any], on_delta: Callable[[str], None],
                          stop_event: threading.Event, timeout: float = 180.0) -> dict[str, Any]:
    """One streamed Chat Completions call: {content, reasoning, tool_calls, usage, finish}."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    body = json.dumps({**payload, "stream": True, "stream_options": {"include_usage": True}}, ensure_ascii=False).encode("utf-8", "replace")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "text/event-stream",
        "User-Agent": "voice-claude/2"})
    lines: queue.Queue = queue.Queue()
    held: dict = {}
    threading.Thread(target=_read_stream, args=(req, timeout, lines, held), daemon=True, name="native-http").start()
    return parse_stream(lines, on_delta, stop_event, lambda: _hang_up(held))


def parse_stream(lines: queue.Queue, on_delta: Callable[[str], None], stop_event: threading.Event,
                 hang_up: Callable[[], None] = lambda: None) -> dict[str, Any]:
    text: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, int] = {}
    finish, ended = "", False
    while not ended:
        if stop_event.is_set():
            hang_up()
            break
        try:
            raw = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if raw is None:
            break
        if isinstance(raw, Exception):
            raise raw
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue  # a blank line, or the ": keep-alive" DeepSeek sends while it is busy
        data = line[5:].strip()
        if data == "[DONE]":
            ended = True
            continue
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if isinstance(chunk.get("error"), dict):  # refused in the middle of the stream
            raise NativeApiError(int(chunk["error"].get("status") or 500), *_error_text(data))
        if isinstance(chunk.get("usage"), dict):
            usage = _usage(chunk["usage"])
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            if delta.get("reasoning_content"):
                reasoning.append(delta["reasoning_content"])
            if delta.get("content"):
                text.append(delta["content"])
                on_delta(delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(int(tc.get("index") or 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                slot["id"] = str(tc.get("id") or "") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += str(fn.get("name") or "")
                slot["function"]["arguments"] += str(fn.get("arguments") or "")
    if not finish and not ended and not stop_event.is_set():
        raise NativeApiError(0, "回答到一半连接断了")
    return {"content": "".join(text), "reasoning": "".join(reasoning), "tool_calls": [calls[k] for k in sorted(calls)],
            "usage": usage, "finish": finish}


# ---------- a line's session ----------

class _Turn:
    """One message of the user's (or the service's own, `quiet`) and everything done for it."""

    def __init__(self, turn_id: str, quiet: bool):
        self.id, self.quiet = turn_id, quiet
        self.stop = threading.Event()
        self.dead = False  # the session was closed or restarted under it: nothing it still says counts
        self.approved: set[str] = set()  # files the user already said yes to in this turn, or that it made itself
        self.text = ""
        self.retry_said = False


class NativeSession:
    """Events: ready, mark, text, tool, tool_result, diff, usage, api_error, done (as line.py takes them)."""

    def __init__(self, cfg: Config, system_prompt: str, on_event: Callable[[str, Any], None], *,
                 cwd: str | None = None, line_id: str = "app", resume: str = "", model: str | None = None,
                 effort: str | None = None, provider: str = "deepseek",
                 ask: Callable[[str, str, str, dict | None], tuple[bool, str]] | None = None,
                 desktop_check: Callable[[list[str]], tuple[bool, str]] | None = None,
                 servers: dict[str, dict] | None = None,
                 store: session_store.SessionStore | None = None,
                 llm_call: Callable[..., dict[str, Any]] | None = None):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.on_event = on_event
        self.cwd = os.path.abspath(os.path.expanduser(cwd or cfg.working_directory))
        self.line_id = line_id
        self.provider = provider or "deepseek"
        self.model = model or access.provider_for(self.provider, cfg).model
        self.effort = cfg.effort if effort is None else effort
        self._gate = ask or (lambda action, question, detail="", facts=None: (False, "现在问不到用户，没有执行。"))
        self._asking_s = 0.0  # spent waiting for answers, all together: no part of what a tool took
        self.desktop_check = desktop_check or (lambda kinds: (True, ""))
        self.servers = servers or {}  # name -> how to start it, as for Claude Code (claude.server_spec)
        self.store = store or session_store.SessionStore(line_id)
        self.llm_call = llm_call or _stream_openai_compat
        self.port = 0  # the control endpoint, handed to the tool servers
        self.session_id = resume or f"native-{line_id}"
        self.messages: list[dict[str, Any]] = []
        self.clients: dict[str, mcp_client.McpClient] = {}
        self._server_tools: dict[str, list[dict[str, Any]]] = {}
        self._tools_lock = threading.Lock()
        self._alive = False
        self._turn: _Turn | None = None
        self.interrupted = False
        self.turn_done = threading.Event()
        self.turn_done.set()

    def ask(self, action: str, question: str, detail: str = "", facts: dict | None = None) -> tuple[bool, str]:
        t0 = time.monotonic()
        try:
            return self._gate(action, question, detail, facts)
        finally:
            self._asking_s += time.monotonic() - t0

    @property
    def alive(self) -> bool:
        return self._alive

    @property
    def turn_active(self) -> bool:
        return not self.turn_done.is_set()

    # ---------- life ----------

    def start(self) -> None:
        self._alive = True
        self.messages = list(self.store.export_chat_messages())
        self._start_servers()
        self.on_event("ready", {"session_id": self.session_id, "engine": "native", "provider": self.provider})

    def send(self, text: str, turn_id: str = "", quiet: bool = False, note: str = "") -> None:
        """quiet: a turn of the service's own (the record nudge); it is no part of the conversation kept for the user.
        note: for the model alone, before the user's words."""
        if not self._alive:
            raise RuntimeError("正在重新连接，请稍后再说一遍")
        if not self.turn_done.wait(timeout=3):  # (the line has waited for the last one: line.py)
            raise RuntimeError("上一句还没有停下来，请稍后再说一遍")
        turn = _Turn(turn_id or "t" + uuid.uuid4().hex[:10], quiet)
        self.interrupted = False
        self._turn = turn
        self.turn_done.clear()
        threading.Thread(target=self._run_turn, args=(turn, text, note), daemon=True, name=f"native-{self.line_id}").start()

    def interrupt(self) -> None:
        turn = self._turn
        if turn is not None and self.turn_active:
            self.interrupted = True
            turn.stop.set()

    def _abandon_turn(self) -> None:
        """The session goes away under a running turn: what it said so far is kept, what it still says is not."""
        turn = self._turn
        if turn is None or not self.turn_active:
            return
        turn.dead = True
        turn.stop.set()
        if not turn.quiet:
            self.store.finish_turn(turn.id, turn.text, status="interrupted")
        self.turn_done.set()

    def close(self) -> None:
        self._alive = False
        self._abandon_turn()
        clients, self.clients, self._server_tools = list(self.clients.values()), {}, {}
        for c in clients:
            threading.Thread(target=c.close, daemon=True, name=f"close-{c.name}").start()
        self.store.flush()

    kill = close

    def restart(self, model: str | None = None, provider: str | None = None, fresh: bool = False) -> None:
        """Go on (on another model or vendor) with the same conversation; fresh = with a new one."""
        same_vendor = not provider or provider == self.provider
        kept = self.messages if self._alive and same_vendor and not fresh else None
        self._abandon_turn()
        if provider:
            self.provider = provider
            self.model = model or access.provider_for(provider, self.cfg).model
        elif model:
            self.model = model
        if fresh:
            self.store.start_over()
        self._alive = True
        # another vendor gets the words only: tool-call ids and thinking are not portable
        self.messages = _consistent(list(kept)) if kept is not None else list(self.store.export_chat_messages())
        if not sees_images(self.provider, self.model, self.cfg):
            _drop_images(self.messages, keep=0)
        if not self.clients:
            self._start_servers()
        self.on_event("ready", {"session_id": self.session_id, "engine": "native", "provider": self.provider})

    def rewind_to(self, keep: dict | None, drop: dict, single: bool = True) -> None:
        """Back to just before the turn `drop`: it and everything after it leave the conversation."""
        tid = str(drop.get("native_turn") or drop.get("turn") or "")
        if not self.store.truncate_before(tid):
            raise RuntimeError("找不到那一句")
        self.messages = list(self.store.export_chat_messages())

    def rewind_files(self, turns: list[str] | str, dry_run: bool = False) -> dict[str, Any]:
        """Put back what these turns changed: {ok, error, files, changed, skipped}."""
        r = self.store.rollback([turns] if isinstance(turns, str) else list(turns), dry_run=dry_run)
        return {"ok": r["ok"], "error": "" if r["ok"] else r["message"], "files": r["restored"] + r["deleted"],
                "deleted": r["deleted"], "changed": r["changed"], "skipped": len(r["skipped"]), "message": r["message"]}

    # ---------- the tool servers ----------

    def _start_servers(self) -> None:
        if testing.under_test_runner():
            return
        for name, spec in self.servers.items():
            script = str((spec.get("args") or [""])[-1])
            if script.endswith("ok_use_mcp.py"):
                self.clients[name] = ok_use_mcp.OkUseBridge(ask_fn=self.ask,
                                                            check_fn=lambda kinds: self.desktop_check(kinds))
            else:
                self.clients[name] = mcp_client.McpClient(
                    [spec["command"], *spec.get("args", [])], name=name,
                    env={**spec.get("env", {}), "VOICECLAUDE_PORT": str(self.port), "VOICECLAUDE_LINE": self.line_id})
        if self.clients:  # so the first sentence does not wait for them
            threading.Thread(target=self._load_tools, daemon=True, name=f"native-tools-{self.line_id}").start()

    def _load_tools(self) -> list[dict[str, Any]]:
        """Every tool the model is given, always in the same order (the vendor's prompt cache starts with them)."""
        with self._tools_lock:
            todo = [(n, c) for n, c in self.clients.items() if n not in self._server_tools]

            def load(name: str, client: mcp_client.McpClient) -> None:
                try:
                    tools = client.list_tools()
                except Exception as e:
                    log.warning("[%s] no tools from %s: %s", self.line_id, name, e)
                    return
                if tools:
                    self._server_tools[name] = tools
            threads = [threading.Thread(target=load, args=x, daemon=True) for x in todo]
            for t in threads:
                t.start()
            for t in threads:
                t.join(40)
            tools = _builtin_tool_schemas()
            for name in self.clients:
                for t in self._server_tools.get(name, []):
                    if t.get("name") and t["name"] not in OWN_WEB_TOOLS:
                        tools.append({"type": "function", "function": {
                            "name": f"mcp__{name}__{t['name']}", "description": str(t.get("description") or ""),
                            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}}}})
            return tools

    # ---------- the conversation ----------

    def _system(self) -> str:
        """The line's prompt, and what Claude Code would tell the model by itself: where it is, and the project's rules."""
        about = [f"工作目录：{self.cwd}", f"系统：{platform.system()} {platform.release()}", f"今天：{date.today().isoformat()}"]
        out = self.system_prompt + "\n\n" + "\n".join(about)
        for name in ("CLAUDE.md", "AGENTS.md"):
            f = Path(self.cwd) / name
            try:
                if f.is_file():
                    out += f"\n\n这个项目的说明（{name}）：\n" + native_files.read_text(f).text[:12_000]
                    break
            except (OSError, native_files.NotText):
                continue
        return out

    def _emit(self, turn: _Turn, kind: str, data: Any) -> None:
        if not turn.dead:
            self.on_event(kind, data)

    def _say(self, turn: _Turn, text: str) -> None:
        turn.text += text
        self._emit(turn, "text", text)

    def _run_turn(self, turn: _Turn, user_text: str, note: str = "") -> None:
        status, message, refusal, api_status = "ok", "", "", 0
        tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        messages = self.messages  # this turn's own list: a restart gives the session a new one
        try:
            if not turn.quiet:
                self.store.begin_turn(user_text, provider=self.provider, model=self.model, turn_id=turn.id)
                self._emit(turn, "mark", {"native_turn": turn.id})
            messages.append({"role": "user", "content": f"{note}\n{user_text}" if note else user_text})
            self._converse(turn, messages, tokens)
            if turn.stop.is_set():
                status = "interrupted"
        except NativeApiError as e:
            status, api_status = "error", e.status
            message = refusal = self._api_words(e)
            log.warning("[%s] %s refused: %s %s", self.line_id, self.provider, e.status, e.raw[:300])
            self._emit(turn, "api_error", {"status": e.status, "kind": "api_error", "text": message, "final": True})
        except Exception as e:
            log.exception("[%s] native turn failed", self.line_id)
            status, message = "error", str(e) or type(e).__name__
        finally:
            _consistent(messages)
            if any(tokens.values()):
                self._emit(turn, "usage", {"model": self.model, "tokens": tokens, "all_tokens": tokens, "cost_usd": None,
                                           "cost_basis": "api", "session": self.session_id})
            if not turn.dead:
                try:
                    if not turn.quiet:
                        self.store.finish_turn(turn.id, turn.text or refusal, status=status, why=message)
                except Exception:  # whatever went wrong there, the window is waiting for the end of the turn
                    log.exception("[%s] could not note the end of the turn", self.line_id)
                self.turn_done.set()
                done = {"status": status, "message": message or turn.text, "turn_id": turn.id}
                self.on_event("done", {**done, "api_status": api_status} if api_status else done)

    def _api_words(self, e: NativeApiError) -> str:
        v = access.vendor(self.provider, self.cfg)
        if e.status == -1:
            return e.raw
        if e.status == 0:
            return f"连不上 {v}：{e.raw[:80]}。"
        return access.api_error_line(self.provider, e.status, e.kind, e.raw, method=f"{self.provider}_key", cfg=self.cfg)

    def _converse(self, turn: _Turn, messages: list[dict], tokens: dict[str, int]) -> None:
        key = access.provider_key(self.provider)
        if not key and self.llm_call is _stream_openai_compat:
            raise NativeApiError(-1, f"{access.vendor(self.provider, self.cfg)} 还没填 API key：设置 → AI 服务商。")
        tools = self._load_tools()
        system = {"role": "system", "content": self._system()}
        empty, noted = 0, False
        for _ in range(MAX_TOOL_ROUNDS):
            if turn.stop.is_set():
                return
            compact(messages)
            res = self._answer(turn, key, system, messages, tools)
            for k in tokens:
                tokens[k] += int((res.get("usage") or {}).get(k) or 0)
            content, calls = str(res.get("content") or ""), res.get("tool_calls") or []
            if turn.stop.is_set():
                messages.append({"role": "assistant", "content": (content + "\n" if content else "") + "（被用户打断了）"})
                return
            if not calls:
                # nothing more to say after a note for the record, nor in a turn of the service's own
                settled = bool(content) or turn.quiet or noted and bool(turn.text.strip())
                if not settled and empty < 1:  # it thought and then said nothing: once more
                    empty += 1
                    continue
                note = {"length": "（太长了，后面的没有说完。）", "content_filter": f"（{access.vendor(self.provider, self.cfg)} 不肯回答这个。）"}.get(
                    str(res.get("finish") or ""), "" if settled else "没有答出内容，换个说法再问一次。")
                if note:
                    self._say(turn, note)
                if content + note:
                    messages.append({"role": "assistant", "content": content + note, **_thought(res)})
                return
            noted = all(tc["function"]["name"] == RECORD_TOOL for tc in calls)
            for tc in calls:
                tc["id"] = str(tc.get("id") or "call_" + uuid.uuid4().hex[:12])
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                    tc["args"] = args if isinstance(args, dict) else None
                except ValueError:
                    tc["args"] = None
            messages.append({"role": "assistant", "content": content, **_thought(res), "tool_calls": [
                {"id": tc["id"], "type": "function", "function": {"name": tc["function"]["name"], "arguments":
                 json.dumps(tc["args"] or {}, ensure_ascii=False)}} for tc in calls]})
            pictures: list[str] = []
            for tc in calls:
                if turn.stop.is_set():
                    break  # _consistent says for the rest that they did not run
                pictures += self._call(turn, messages, tc["id"], tc["function"]["name"], tc["args"])
            if pictures:  # vendors that take pictures only from the user
                messages.append({"role": "user", "content": [{"type": "text", "text": "（上面的工具返回的图）"}] + [
                    {"type": "image_url", "image_url": {"url": u}} for u in pictures]})
        self._say(turn, ("\n" if turn.text else "") + f"这件事已经连着做了 {MAX_TOOL_ROUNDS} 步，先停在这里。说“继续”就接着做。")

    def _answer(self, turn: _Turn, key: str, system: dict, messages: list[dict], tools: list[dict]) -> dict[str, Any]:
        """One answer of the model, tried again when the vendor is busy and nothing was said yet."""
        url = native_chat_url(self.provider, self.cfg)
        thinking = access.provider_for(self.provider, self.cfg).thinking
        shortened, attempt = False, 0
        while True:
            payload: dict[str, Any] = {"model": chat_model(self.model), "messages": [system, *messages],
                                       **request_options(self.provider, self.model, self.effort, thinking, self.cfg)}
            if tools:
                payload["tools"] = tools
            said = False

            def on_delta(chunk: str) -> None:
                nonlocal said
                if not said and turn.text and not turn.text.endswith("\n"):
                    self._say(turn, "\n")  # this round's words after the last one's, not glued to them
                said = True
                self._say(turn, chunk)
            try:
                res = self.llm_call(url, key, payload, on_delta, turn.stop)
                if res.get("finish") == "insufficient_system_resource" and not said:
                    raise NativeApiError(503, "服务器忙")
                return res
            except NativeApiError as e:
                if turn.stop.is_set():
                    return {}
                if e.status in (400, 413) and not shortened and re.search(r"context|too (?:long|large)|maximum|token", e.raw, re.I):
                    shortened = True
                    if compact(messages, limit=_size_all(messages) // 2):
                        continue
                if said or e.status not in RETRY_STATUS or attempt >= len(RETRY_WAITS) or access.out_of_credit(e.status, e.kind, e.raw):
                    raise
                if attempt and not turn.retry_said and e.status:
                    turn.retry_said = True
                    self._emit(turn, "api_error", {"status": e.status, "kind": "", "final": False, "text": access.api_error_line(
                        self.provider, e.status, e.kind, e.raw, method=f"{self.provider}_key", retrying=True, cfg=self.cfg)})
                turn.stop.wait(RETRY_WAITS[attempt])
                attempt += 1

    # ---------- tools ----------

    def _call(self, turn: _Turn, messages: list[dict], call_id: str, name: str, args: dict | None) -> list[str]:
        """Run one tool call and put its result into the conversation; pictures the caller still has to hand over."""
        shown = args or {}
        self._emit(turn, "tool", {"id": call_id, "name": name, "input": shown})
        if not turn.quiet:
            self.store.record_tool_call(turn.id, tool_id=call_id, name=name, arguments=shown, at=len(turn.text))
        t0, asked, pictures = time.monotonic(), self._asking_s, []
        if args is None:
            ok, out = False, "参数不是完整的 JSON，没有执行。"
        else:
            try:
                ok, out, pictures = self._execute(turn, name, args)
            except mcp_client.Stopped:
                ok, out = False, "（被用户打断了）"
            except (TypeError, ValueError, OSError, mcp_client.McpError) as e:
                ok, out = False, f"没有做成：{e}"
            except Exception as e:
                log.exception("[%s] tool %s", self.line_id, name)
                ok, out = False, f"没有做成：{e}"
        out = access.redact(out)
        if len(out) > MAX_TOOL_RESULT_CHARS:
            out = out[:MAX_TOOL_RESULT_CHARS] + f"\n…（太长，后面 {len(out) - MAX_TOOL_RESULT_CHARS} 字没有显示）"
        ms = max(0, int((time.monotonic() - t0 - (self._asking_s - asked)) * 1000))
        if not turn.quiet:
            self.store.record_tool_call(turn.id, tool_id=call_id, name=name, arguments=shown, output=out, ok=ok, duration_ms=ms)
        self._emit(turn, "tool_result", {"id": call_id, "name": name, "input": shown, "output": out[:8000], "ok": ok, "duration_ms": ms})
        if pictures and not sees_images(self.provider, self.model, self.cfg):
            out, pictures = (out + "\n" if out else "") + f"（{NO_EYES}能用控件名字或文字办的就用文字办。）", []
        if pictures and self.provider == "deepseek":  # takes pictures in the tool's own result
            messages.append({"role": "tool", "tool_call_id": call_id, "content": [{"type": "text", "text": out or "图："}] + [
                {"type": "image_url", "image_url": {"url": u}} for u in pictures]})
            return []
        messages.append({"role": "tool", "tool_call_id": call_id, "content": out or "（没有输出）"})
        return pictures

    def _execute(self, turn: _Turn, name: str, args: dict[str, Any]) -> tuple[bool, str, list[str]]:
        own = {"read_file": self._read_file, "write_file": self._write_file, "edit_file": self._edit_file, "list_dir": self._list_dir,
               "search_files": self._search_files, "run_shell": self._run_shell, "web_search": self._web_search, "web_fetch": self._web_fetch}
        if name in own:
            r = own[name](turn, args)
            return r if len(r) == 3 else (*r, [])
        m = re.fullmatch(r"mcp__(\w+?)__(.+)", name)
        client = self.clients.get(m.group(1)) if m else None
        if client is None:
            return False, f"没有叫 {name} 的工具。", []
        res = client.call_tool(m.group(2), args, stop=turn.stop)
        texts, pictures = [], []
        for c in res.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "image" and c.get("data"):
                pictures.append(f"data:{c.get('mimeType') or 'image/png'};base64,{c['data']}")
            elif isinstance(c, dict) and c.get("text"):
                texts.append(str(c["text"]))
        return not res.get("isError"), "\n".join(texts), pictures

    def _path(self, raw: Any) -> Path:
        text = str(raw or "").strip().strip('"')
        if not text:
            raise ValueError("要给 path")
        p = Path(os.path.expandvars(os.path.expanduser(text)))
        return (p if p.is_absolute() else Path(self.cwd) / p).resolve()

    def _read_file(self, turn: _Turn, args: dict) -> tuple:
        p = self._path(args.get("path"))
        why = native_files.refuse_read(p)
        if why:
            return False, why
        if p.is_dir():
            return self._list_dir(turn, {"path": str(p)})
        if not p.is_file():
            return False, f"没有这个文件：{p}"
        if p.suffix.lower() in native_files.IMAGE_TYPES:
            if not sees_images(self.provider, self.model, self.cfg):
                return False, f"没有打开 {p.name}：{NO_EYES}"
            return True, f"图片 {p}", [native_files.load_image(p)]
        try:
            text = native_files.read_text(p).text
        except native_files.NotText as e:
            return False, f"{p.name} 读不成文字：{e}（{p.stat().st_size} 字节）。要看里面的东西，用能打开它的程序或脚本转出来。"
        lines = text.splitlines()
        if not lines:
            return True, f"{p} 是空的。"
        start = max(1, int(args.get("start_line") or 1))
        if start > len(lines):
            return False, f"{p.name} 只有 {len(lines)} 行。"
        end, out, size = min(len(lines), int(args.get("end_line") or len(lines))), [], 0
        for i in range(start, end + 1):
            line = lines[i - 1]
            out.append(f"{i}: {line if len(line) <= 2000 else line[:2000] + '…（这一行太长，没有显示完）'}")
            size += len(out[-1]) + 1
            if size > MAX_TOOL_RESULT_CHARS - 1500:
                end = i
                break
        more = f"\n（到第 {end} 行，共 {len(lines)} 行；接着读用 start_line={end + 1}）" if end < len(lines) else ""
        return True, f"{p}（共 {len(lines)} 行）\n" + "\n".join(out) + more

    def _approve(self, turn: _Turn, p: Path, question: str, detail: str, kind: str) -> str:
        """The spoken yes to change this file: once per file and turn. "" = go ahead."""
        key = os.path.normcase(str(p))
        if key in turn.approved:
            return ""
        ok, why = self.ask("native_write", question, f"{p}\n{detail}"[:3000], {"kind": "file_change", "changes": [{"path": str(p), "kind": kind}]})
        if not ok:
            return why or "用户没有同意，没有改。"
        if turn.stop.is_set():
            return "（被用户打断了，没有改）"
        turn.approved.add(key)
        return ""

    def _changed(self, turn: _Turn, p: Path, before: bytes | None, after: bytes, existed: bool) -> str:
        """Keep what it was, write it, and show the difference."""
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = self.store.record_file_diff(turn.id, str(p), before, after, existed=existed)
        try:
            files.overwrite(p, after, before)
        except OSError:
            self.store.forget_file_diff(turn.id, rec["id"])
            raise
        turn.approved.add(os.path.normcase(str(p)))
        return self._noted(turn, p, rec)

    def _noted(self, turn: _Turn, p: Path, rec: dict[str, Any]) -> str:
        self._emit(turn, "diff", {"id": rec["id"], "turn_id": turn.id, "path": str(p), "action": rec["action"],
                                  "diff": rec["diff"]})
        return rec["diff"]

    def _edit_file(self, turn: _Turn, args: dict) -> tuple:
        p = self._path(args.get("path"))
        if not p.is_file():
            return False, f"没有这个文件：{p}"
        why = native_files.refuse_write(p)
        if why:
            return False, why

        def edited() -> tuple[bytes, bytes]:
            old = native_files.read_text(p)
            return old.raw, old.encode(native_files.replaced(old, str(args.get("old_text") or ""), str(args.get("new_text") or ""),
                                                             every=bool(args.get("replace_all"))))
        try:
            before, after = edited()
            if before == after:
                return True, "改前改后一样，没有动。"
            why = self._approve(turn, p, f"要修改 {p.name}，可以吗？", self._diff(p, before, after), "update")
            if why:
                return False, why
            if p.read_bytes() != before:  # changed while the question was up
                before, after = edited()
        except native_files.NotText as e:
            return False, f"{p.name} 改不了：{e}。"
        return True, f"改好了 {p}。\n{self._changed(turn, p, before, after, True)[:4000]}"

    @staticmethod
    def _diff(p: Path, before: bytes | None, after: bytes) -> str:
        return session_store.make_unified_diff(str(p), session_store._as_text(before), session_store._as_text(after), max_lines=60)

    def _write_file(self, turn: _Turn, args: dict) -> tuple:
        p, content = self._path(args.get("path")), args.get("content")
        if not isinstance(content, str):
            return False, "要给 content（文件的完整内容）。"
        if p.is_dir():
            return False, f"{p} 是文件夹。"
        why = native_files.refuse_write(p)
        if why:
            return False, why
        existed, before = session_store.snapshot(p)
        if not existed:
            if native_files.outside(p, self.cwd):
                why = self._approve(turn, p, f"要在 {p.parent} 里新建 {p.name}，可以吗？", content[:1500], "update")
                if why:
                    return False, why
            after = native_files.new_file_bytes(p, content)
            self._changed(turn, p, None, after, p.exists())
            return True, f"新建了 {p}（{len(content)} 字）。"
        try:
            old = native_files.read_text(p)
        except native_files.NotText:
            old = None
        try:
            after = native_files.rewritten_bytes(old, content) if old else content.encode("utf-8")
        except native_files.NotText as e:
            return False, f"{p.name} 改不了：{e}。"
        if after == before:
            return True, "内容和原来一样，没有动。"
        why = self._approve(turn, p, f"要把 {p.name} 整个重写，可以吗？", self._diff(p, before, after), "update")
        if why:
            return False, why
        diff = self._changed(turn, p, session_store.snapshot(p)[1], after, True)
        return True, f"重写了 {p}（{len(content)} 字）。\n{diff[:4000]}"

    def _list_dir(self, turn: _Turn, args: dict) -> tuple:
        p = self._path(args.get("path") or ".")
        if not p.is_dir():
            return False, f"没有这个文件夹：{p}"
        rows = []
        for e in sorted(os.scandir(p), key=lambda e: (not e.is_dir(), e.name.lower())):
            try:
                rows.append(f"{e.name}/" if e.is_dir() else f"{e.name}  {e.stat().st_size} 字节")
            except OSError:
                rows.append(e.name)
        more = f"\n（还有 {len(rows) - 300} 个没有列出，用 search_files 的 glob 找）" if len(rows) > 300 else ""
        return True, f"{p}\n" + ("\n".join(rows[:300]) or "（空的）") + more

    SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".idea", "dist", "build"}

    def _search_files(self, turn: _Turn, args: dict) -> tuple:
        root, pattern, glob = self._path(args.get("path") or "."), str(args.get("pattern") or ""), str(args.get("glob") or "").strip()
        if not pattern and not glob:
            return False, "pattern 和 glob 至少给一个。"
        try:
            rx = re.compile(pattern, re.I)
        except re.error:
            rx = re.compile(re.escape(pattern), re.I)
        hits, deadline, cut = [], time.monotonic() + 20, ""
        walk = os.walk(root) if root.is_dir() else [(str(root.parent), [], [root.name])]
        for folder, dirs, files in walk:
            dirs[:] = sorted(d for d in dirs if d not in self.SKIP_DIRS)
            for fn in sorted(files):
                if turn.stop.is_set() or time.monotonic() > deadline or len(hits) >= 200:
                    cut = "\n…（太多了，没有列完；范围缩小一点再找）" if len(hits) >= 200 else "\n…（找了 20 秒还没找完，范围缩小一点再找）"
                    break
                f = Path(folder) / fn
                rel = os.path.relpath(f, root) if root.is_dir() else fn
                if glob and not (fnmatch.fnmatch(fn, glob) or fnmatch.fnmatch(rel.replace("\\", "/"), glob)):
                    continue
                if not pattern:
                    hits.append(rel)
                    continue
                try:
                    if f.stat().st_size > 2 * 1024 * 1024 or native_files.secret_file(f):
                        continue
                    text = native_files.read_text(f).text
                except (OSError, native_files.NotText):
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if rx.search(line[:4000]):
                        hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                        if len(hits) >= 200:
                            break
            if cut:
                break
        return True, ("\n".join(hits) or "没有找到。") + cut

    def _run_shell(self, turn: _Turn, args: dict) -> tuple:
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return False, "要给 command。"
        why = native_files.refuse_command(cmd, self.cwd)
        if why:
            return False, why
        found = risk.dangers(cmd, cwd=self.cwd)
        if found:
            ok, why = self.ask("native_shell", f"要运行：{risk.quoted(cmd, found)}（{'、'.join(w for _, w, _ in found)}），可以吗？", cmd,
                               {"kind": "shell", "command": cmd, "cwd": self.cwd})
            if not ok:
                return False, why or "用户没有同意，没有运行。"
        timeout = max(5, min(600, int(args.get("timeout") or 120)))
        held = native_files.held_now(cmd, self.cwd, 3 * session_store.MAX_SNAPSHOT_BYTES)
        code, out, ended = native_files.run_command(cmd, self.cwd, timeout, turn.stop, str(args.get("shell") or ""))
        for p, before in held:  # what it did to the files it names is shown and can be taken back, like an edit
            there, now = session_store.snapshot(p)
            if now != before and (now is not None or not there):
                self._noted(turn, p, self.store.record_file_diff(turn.id, str(p), before, now, existed=True))
        if ended == "stopped":
            return False, "（被用户打断，命令已经停掉）\n" + out
        if ended == "timeout":
            return False, f"等了 {timeout} 秒还没结束，已经停掉。要跑很久的用 run_in_background。\n{out}"
        return code == 0, (f"退出码 {code}\n" if code else "") + (out or "（没有输出）")

    def _web_search(self, turn: _Turn, args: dict) -> tuple:
        res = web_search.search(str(args.get("query") or ""), limit=int(args.get("limit") or 5),
                                provider=str((getattr(self.cfg, "search", {}) or {}).get("provider") or "auto"), api_key=access.search_api_key())
        return bool(res.get("ok")), str(res.get("message") or "")

    def _web_fetch(self, turn: _Turn, args: dict) -> tuple:
        res = web_search.fetch_url(str(args.get("url") or ""))
        return bool(res.get("ok")), str(res.get("message") or "")


# ---------- keeping the conversation in shape ----------

def _thought(res: dict) -> dict[str, str]:
    """The thinking goes back with its message: DeepSeek and Kimi want it there while tools are in use."""
    return {"reasoning_content": res["reasoning"]} if res.get("reasoning") else {}


def _consistent(messages: list[dict]) -> list[dict]:
    """Every tool call has a result (a turn that was stopped left some without): the vendors refuse it otherwise."""
    i = 0
    while i < len(messages):
        calls = messages[i].get("tool_calls") or []
        i += 1
        if not calls:
            continue
        have = set()
        while i < len(messages) and messages[i].get("role") == "tool":
            have.add(messages[i].get("tool_call_id"))
            i += 1
        for tc in calls:
            if tc["id"] not in have:
                messages.insert(i, {"role": "tool", "tool_call_id": tc["id"], "content": "（被用户打断了，没有执行）"})
                i += 1
    return messages


def _size(m: dict) -> int:
    c = m.get("content")
    n = sum(IMAGE_CHARS if part.get("type") == "image_url" else len(str(part.get("text") or "")) for part in c) if isinstance(c, list) \
        else len(c or "")
    return n + len(m.get("reasoning_content") or "") + sum(len(tc["function"]["arguments"]) + 40 for tc in m.get("tool_calls") or [])


def _size_all(messages: list[dict]) -> int:
    return sum(_size(m) for m in messages)


def _drop_images(messages: list[dict], keep: int) -> None:
    """Pictures out of the conversation, all but the last `keep`; what was seen in them is in the answers after them."""
    left = keep
    for m in reversed(messages):
        if isinstance(m.get("content"), list):
            n = sum(1 for part in m["content"] if part.get("type") == "image_url")
            if n and left <= 0:
                m["content"] = "".join(str(part.get("text") or "") for part in m["content"]) + "（图已省略；当时看到了图，看到的写在后面的回答里）"
            left -= n


def compact(messages: list[dict], limit: int = MAX_CONTEXT_CHARS) -> bool:
    """Too long: earlier turns are cut to what was said, then left out, the oldest first; the turn being answered keeps
    everything but the bulk of its older tool results. Changes the list in place; True when it did."""
    if _size_all(messages) <= limit:
        return False
    target = int(limit * KEEP_AFTER_COMPACT)
    _drop_images(messages, keep=2)
    starts = [i for i, m in enumerate(messages) if m.get("role") == "user" and not isinstance(m.get("content"), list)]
    current = messages[starts[-1]:] if starts else list(messages)
    turns = [messages[a:b] for a, b in zip(starts, starts[1:])]
    lead = messages[:starts[0]] if starts else []
    size = _size_all(messages)
    for k, t in enumerate(turns):
        if size <= target:
            break
        said = [m for m in t if m.get("role") == "assistant" and m.get("content")]
        short = [t[0], {"role": "assistant", "content": said[-1]["content"] if said else "（做完了）"}]
        size -= _size_all(t) - _size_all(short)
        turns[k] = short
    while size > target and turns:
        size -= _size_all(turns.pop(0))
    if size > target:
        results = [m for m in current if m.get("role") == "tool" and isinstance(m.get("content"), str)]
        for m in results[:-4]:
            if size <= target:
                break
            if len(m["content"]) > 600:
                size -= len(m["content"]) - 500
                m["content"] = m["content"][:460] + "\n…（早先的结果，已省略；要用就再看一次）"
    if lead and lead[0].get("role") != "user":
        lead = []
    messages[:] = lead + [m for t in turns for m in t] + current
    return True


def quick_probe(pid: str, cfg: Config, timeout: float = 30.0) -> dict[str, Any]:
    """Does this vendor answer with the saved key? One tiny question."""
    if testing.under_test_runner():
        return {"ok": False, "message": testing.REFUSAL, "seconds": 0.0}
    v, key, p = access.vendor(pid, cfg), access.provider_key(pid), access.provider_for(pid, cfg)
    if not key:
        return {"ok": False, "message": f"{v} 还没填 API key。", "seconds": 0.0}
    t0, stop = time.time(), threading.Event()
    options = {"thinking": {"type": "disabled"}} if pid == "deepseek" else request_options(pid, p.model, "low", False, cfg)
    try:
        res = _stream_openai_compat(native_chat_url(pid, cfg), key, {
            "model": chat_model(p.model), "messages": [{"role": "user", "content": "只回答一个字：好"}], **options}, lambda s: None, stop, timeout)
    except NativeApiError as e:
        words = f"连不上 {v}：{e.raw[:80]}。" if e.status == 0 else access.api_error_line(pid, e.status, e.kind, e.raw, method=f"{pid}_key", cfg=cfg)
        return {"ok": False, "message": words, "seconds": time.time() - t0}
    except Exception as e:
        return {"ok": False, "message": f"连不上 {v}：{e}。", "seconds": time.time() - t0}
    secs = time.time() - t0
    if res.get("content") or res.get("reasoning"):
        return {"ok": True, "message": f"接通了，{v} 用 {secs:.1f} 秒回答。", "seconds": secs}
    return {"ok": False, "message": f"{v} 什么都没有回。", "seconds": secs}
