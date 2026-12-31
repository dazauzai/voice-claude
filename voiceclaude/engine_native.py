"""The native engine: DeepSeek, Kimi and GPT (API key) answered straight from Python, with no Claude Code and no
translation layer. Standard library only (HTTP + server-sent events).

A turn is a loop: the model answers or asks for tools, the tools run here (files, commands, web: native_tools.py) or on
voice-claude's own tool servers and ok-use (mcp_client.py, the same ones Claude Code lines use), and the results go back
until it answers. Changing a file, a risky command and anything ok-use calls high-risk goes through voice-claude's one
spoken gate (`ask`). Every turn, tool call and file change is kept for the user in the line's SessionStore; what the model
was given is native_context.py's, and the engine goes on from there after a restart. Asking the vendor is native_api.py's.

Same surface as ClaudeSession and CodexSession: start / send / interrupt / close / kill / restart / rewind.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import access, depths, mcp_client, money, native_api, native_calls, native_context, native_files, native_tools, ok_use_mcp, plan, risk, session_store, testing, todos
from . import text as textmod
from .config import Config
from .native_tools import NO_EYES

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 60
RETRY_WAITS = (1.0, 3.0, 8.0, 15.0, 30.0, 60.0)
RECORD_TOOL = "mcp__voiceclaude__record"
NOTES = {RECORD_TOOL, "todo_write"}  # after these alone it has nothing more to say
QUIET = "q"  # how the id of a turn of the service's own begins: it is not in the user's record
SUM_TOOL = "summarize"  # not a tool of the model's: how the page shows that a long conversation was summed up
SUM_UP = """（这不是用户说的。对话太长，放不下了：这之前的内容马上会换成你现在写的摘要，之后你只看得到这份摘要和最近几步。\
不要调用工具，直接写，用中文，写到没看过前面的人也能接着做：
一、用户要什么：全部要求、中途改的主意、说过不许做的事。
二、做完了什么：每个文件的完整路径和改动，跑过的命令和要紧的结果。路径、数字、名字、报错照抄，不要概括。
三、定下来的事：用户同意了什么、拒绝了什么，为什么这样做。
四、试过不行的办法。
五、现在做到哪一步，下一步做什么。
没有的跳过，不知道的不要编。用户的原话会另外附上，不用抄。）"""
SUMMED = "（对话太长，前面的换成了这份摘要。文件和命令的输出都还在电脑上，要用就再看一遍。）"
GARBLED = "（你把工具调用写成了文字，没有执行。用工具调用的方式再做一次。）"
MEANWHILE = "（用户在你做事的时候说了下面这句。前面没做完的接着做完，除非他要你停下或者改了主意。）"
UNDONE = "（清单里还有没做的：{}。{}能做就接着做；不用做了，或者要等用户决定，就把清单改对，不用再说一遍。）"
HALT = "用户刚才要是叫你停下，就停着，清单不用动，也不用再说话。要不然，"
LIST_WAITS = "没有执行：先看用户对上一张清单说了什么。"
# Asked in Chinese, DeepSeek still thinks in English. This, as the last words of the prompt, holds (tried 2026-12-25: 95 of 95 thoughts, 1 of 16 without it; no slower).
# Not while it does not think: it can take it for something to say.
THINK_IN_CHINESE = "\n\n思考过程从头到尾都用中文写，用工具前后也一样，用户会点开看。"
STUCK = "（先停下来，别再用工具了。用一两句话告诉用户：做到哪一步，卡在哪里，要他做什么。）"


class _Turn(native_tools.Job):
    """One message of the user's (or the service's own, `quiet`) and everything done for it."""

    def __init__(self, turn_id: str, quiet: bool, ctx: native_context.Context):
        super().__init__(turn_id)
        self.quiet = quiet
        self.ctx = ctx  # its own: a restart gives the session a new one
        self.dead = False  # the session was closed or restarted under it: nothing it still says counts
        self.text = ""
        self.retry_said = False
        self.repeats = native_calls.Repeats()
        self.stuck = False
        self.goes_on = False  # it ended in the middle of the work, for the user's next words
        self.takes_up = False  # and this is the one after such a turn
        self.used = dict.fromkeys(("input", "output", "cache_read", "cache_write"), 0)  # tokens not told yet (_tell_used)
        self.cny: float | None = None  # what they cost; None where the price is not known
        self.telling = threading.Lock()


class _Aloud:
    """One answer on its way to the user: its words after the last one's, not glued to them; what it thinks; and that a long
    call is still being written (a file: nothing else can be seen meanwhile)."""
    WRITING_AFTER, WRITING_EVERY = 3.0, 2.0  # seconds

    def __init__(self, session: "NativeSession", turn: _Turn):
        self._session, self._turn = session, turn
        self._begun = self._thinking = False
        self._blank = ""  # an empty line before a call is no words
        self._since = self._told = 0.0
        self._last: dict[str, Any] = {}

    def __call__(self, chunk: str) -> None:
        if not self._begun:
            self._blank += chunk
            if not self._blank.strip():
                return
            chunk = self._blank
            if self._turn.text and not self._turn.text.endswith("\n"):
                self._session._say(self._turn, "\n")
        self._begun = True
        self._session._say(self._turn, chunk)

    def thought(self, piece: str) -> None:
        if piece or self._thinking:
            self._thinking = bool(piece)
            self._session._emit(self._turn, "thought", {"text": piece, "done": not piece, "at": len(self._turn.text)})

    def writing(self, name: str, chars: int) -> None:
        now = time.monotonic()
        self._since = self._since or now
        self._last = {"tool": name, "chars": chars, "seconds": round(now - self._since)}
        if now - self._since >= self.WRITING_AFTER and now - self._told >= self.WRITING_EVERY:
            self._told = now
            self._session._emit(self._turn, "writing", {**self._last, "done": False})

    def over(self) -> None:
        self.thought("")
        if self._told:
            self._session._emit(self._turn, "writing", {**self._last, "done": True})


class NativeSession:
    """Events: ready, mark, thought, text, writing, tool, tool_result, diff, usage, api_error, done (as line.py takes them)."""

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
        self.effort = depths.configured("native", self.provider, cfg) if effort is None else effort  # holds from the next request on
        self._gate = ask or (lambda action, question, detail="", facts=None: (False, "现在问不到用户，没有执行。"))
        self._asking_s = 0.0  # spent waiting for answers, all together: no part of what a tool took
        self.desktop_check = desktop_check or (lambda kinds: (True, ""))
        self.servers = servers or {}  # name -> how to start it, as for Claude Code (claude.server_spec)
        self.store = store or session_store.SessionStore(line_id)
        self.llm_call = llm_call or native_api.stream
        self.toolbox = native_tools.Toolbox(self.cwd, self.ask, self.store, self._emit, self._eyes, cfg)
        self.port = 0  # the control endpoint, handed to the tool servers
        self.session_id = resume or f"native-{line_id}"
        self.context = native_context.Context()
        self._told: datetime | None = None  # when the model last heard what time it is
        self.clients: dict[str, mcp_client.McpClient] = {}
        self._server_tools: dict[str, list[dict[str, Any]]] = {}
        self._tools_lock = threading.Lock()
        self._alive = False
        self._turn: _Turn | None = None
        self.interrupted = False
        self.words_for = ""  # the turn during which the user has said more: it ends after the step it is at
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

    @property
    def messages(self) -> list[dict[str, Any]]:
        return self.context.messages

    def _eyes(self) -> bool:
        return native_api.sees_images(self.provider, self.model, self.cfg)

    def _context_window(self) -> int:
        return native_context.context_window(self.provider, self.model, self.cfg)

    def _auto_limit(self) -> int:
        return native_context.auto_compact_limit(self.provider, self.model, self.cfg, window=self._context_window())

    def _emit_context(self, used: int | None = None, *, estimated: bool = True, source: str = "estimate") -> dict[str, Any]:
        u = self.context.size() if used is None else max(0, int(used))
        lim = self._context_window()
        auto_at = self._auto_limit()
        auto_on = self.store.auto_compact is not False
        payload = native_context.context_payload(
            u, lim, estimated=estimated, warn_at=int(auto_at * 0.85),
            auto_at=auto_at if auto_on else int(lim * 0.95), auto_on=auto_on,
            compacted=len(self.store.compactions()), source=source, engine="native",
        )
        self.store.set_context(payload)
        self.on_event("context", payload)
        return payload

    # ---------- life ----------

    def _load(self) -> native_context.Context:
        """The conversation as the model knew it, and what was said since on another engine."""
        ctx = native_context.Context.load(self.store.context_file, self.provider)
        if ctx is None:
            return self._from_words()
        there = {t["id"] for t in self.store.turns}
        gone = {t for t in (ctx.summed, *ctx.turns) if t and t not in there and not t.startswith(QUIET)}
        if gone and self.store.earlier_count:
            gone -= {t["id"] for t in self.store.earlier()}
        if ctx.summed in gone:
            return self._from_words()
        ctx.cut(gone)  # taken back while another engine had the line
        known = {*ctx.turns, ctx.summed}
        last = next((t["id"] for t in reversed(self.store.turns) if t["id"] in known), "")
        for turn, m in self.store.in_words(after=last):
            ctx.add(turn, m)
        return ctx

    def _from_words(self) -> native_context.Context:
        """What was said, out of the record, without the tools' details: another vendor's calls and thinking are its own."""
        ctx = native_context.Context(self.store.context_file, self.provider, self.store.in_words(max_turns=60, max_chars=80_000))
        ctx.save()
        return ctx

    def start(self) -> None:
        self._alive = True
        self.context = self._load()
        if not self._eyes():
            self.context.blind()
        self._start_servers()
        self.on_event("ready", {"session_id": self.session_id, "engine": "native", "provider": self.provider})
        self._emit_context(estimated=True, source="load")

    def send(self, text: str, turn_id: str = "", quiet: bool = False, note: str = "") -> None:
        """quiet: a turn of the service's own (the record nudge); it is no part of the conversation kept for the user.
        note: for the model alone, before the user's words."""
        if not self._alive:
            raise RuntimeError("正在重新连接，请稍后再说一遍")
        if not self.turn_done.wait(timeout=3):  # (the line has waited for the last one: line.py)
            raise RuntimeError("上一句还没有停下来，请稍后再说一遍")
        turn = _Turn(turn_id or (QUIET if quiet else "t") + uuid.uuid4().hex[:10], quiet, self.context)
        turn.takes_up = not quiet and self.store.unfinished()
        if turn.takes_up and self._turn is not None:
            turn.approved = self._turn.approved  # the same work: a yes for one of its files still counts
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
        self._tell_used(turn)
        turn.dead = True
        turn.stop.set()
        turn.ctx.close()
        if not turn.quiet:
            self.store.finish_turn(turn.id, turn.text, status="interrupted")
        self.turn_done.set()

    def close(self) -> None:
        self._alive = False
        self.context.blind(keep=2)  # it can look again, and the file stays small
        self._abandon_turn()
        clients, self.clients, self._server_tools = list(self.clients.values()), {}, {}
        for c in clients:
            threading.Thread(target=c.close, daemon=True, name=f"close-{c.name}").start()
        self.store.flush()

    kill = close

    def restart(self, model: str | None = None, provider: str | None = None, fresh: bool = False) -> None:
        """Go on (on another model or vendor) with the same conversation; fresh = with a new one."""
        kept = self.context if (not provider or provider == self.provider) and not fresh else None
        self._abandon_turn()
        if provider:
            self.provider = provider
            self.model = model or access.provider_for(provider, self.cfg).model
        elif model:
            self.model = model
        if fresh:
            self.store.start_over()
        self._alive = True
        self.context.close()
        self.context = kept.again() if kept is not None else self._from_words()
        if not self._eyes():
            self.context.blind()
        if not self.clients:
            self._start_servers()
        self.on_event("ready", {"session_id": self.session_id, "engine": "native", "provider": self.provider})
        self._emit_context(estimated=True, source="restart")

    def rewind_to(self, keep: dict | None, drop: dict, single: bool = True) -> None:
        """Back to just before the turn `drop`: it and everything after it leave the conversation."""
        tid, since = str(drop.get("native_turn") or drop.get("turn") or ""), self.store.since
        gone = {t["id"] for t in self.store.truncate_before(tid)}
        if not gone:
            raise RuntimeError("找不到那一句")
        if self.context.summed in gone or self.store.since != since:  # the summary tells of what was taken back; back to before a fresh start
            self.context.close()
            self.context = self._from_words()
        else:
            self.context.cut(gone)
        self._emit_context(estimated=True, source="rewind")

    def rewind_files(self, turns: list[str] | str, dry_run: bool = False) -> dict[str, Any]:
        """Put back what these turns changed and moved: what undo.put_back says, and {error, files}."""
        r = self.store.rollback([turns] if isinstance(turns, str) else list(turns), dry_run=dry_run)
        return {**r, "error": "" if r["ok"] else r["message"], "files": r["restored"] + r["deleted"]}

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
            tools = native_tools.schemas()
            for name in self.clients:
                for t in self._server_tools.get(name, []):
                    if t.get("name") and t["name"] not in native_tools.BUILT_IN_TOO:
                        tools.append({"type": "function", "function": {
                            "name": f"mcp__{name}__{t['name']}", "description": str(t.get("description") or ""),
                            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}}}})
            return tools

    # ---------- the conversation ----------

    def _system(self) -> str:
        """The line's prompt, and what Claude Code would tell the model by itself: where it is, and the project's rules.
        Nothing that changes by itself: the vendor's cache begins here."""
        about = [f"工作目录：{self.cwd}", f"系统：{platform.system()} {platform.release()}"]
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

    def _now(self) -> str:
        """The day and the time, said with the user's words when some time has passed."""
        t = datetime.now()
        if self._told and t.date() == self._told.date() and (t - self._told).total_seconds() < 600:
            return ""
        self._told = t
        return f"（现在是 {t:%Y-%m-%d} 星期{'一二三四五六日'[t.weekday()]} {t:%H:%M}）"

    def _emit(self, turn: _Turn, kind: str, data: Any) -> None:
        if not turn.dead:
            self.on_event(kind, data)

    def _tell_used(self, turn: _Turn) -> None:
        """What it has used goes out once: when it is over, or when the session goes away under it."""
        with turn.telling:
            if turn.dead:
                return
            used, turn.used = turn.used, dict.fromkeys(turn.used, 0)
            cny, turn.cny = turn.cny, None
        if any(used.values()):
            self.on_event("usage", {"model": self.model, "tokens": used, "all_tokens": used, "cost_usd": None, "cost_cny": cny,
                                    "cost_basis": "api", "session": self.session_id, "turn": None if turn.quiet else turn.id})

    def _say(self, turn: _Turn, text: str) -> None:
        turn.text += text
        self._emit(turn, "text", text)

    def _run_turn(self, turn: _Turn, user_text: str, note: str = "") -> None:
        status, message, refusal, api_status, refused = "ok", "", "", 0, False
        ctx = turn.ctx
        try:
            if not turn.quiet:
                self.store.begin_turn(user_text, provider=self.provider, model=self.model, turn_id=turn.id)
                self._emit(turn, "mark", {"native_turn": turn.id})
            ctx.add(turn.id, {"role": "user", "content": "\n".join(
                x for x in (self._now(), note, MEANWHILE if turn.takes_up else "", user_text) if x)})
            self._converse(turn, ctx)
            if turn.stop.is_set():
                status = "interrupted"
        except native_api.ApiError as e:
            status, api_status, refused = "error", e.status, e.refused and ctx.refuse(turn.id)
            message = refusal = self._api_words(e)
            log.warning("[%s] %s refused: %s %s", self.line_id, self.provider, e.status, e.raw[:300])
            self._emit(turn, "api_error", {"status": e.status, "kind": "api_error", "text": message, "final": True})
        except Exception as e:
            log.exception("[%s] native turn failed", self.line_id)
            status, message = "error", str(e) or type(e).__name__
        finally:
            ctx.settle(native_context.STOPPED)
            self._tell_used(turn)
            if not turn.dead:
                try:
                    if not turn.quiet:
                        self.store.finish_turn(turn.id, turn.text or refusal, status=status, why=message, refused=refused, goes_on=turn.goes_on)
                except Exception:  # whatever went wrong there, the window is waiting for the end of the turn
                    log.exception("[%s] could not note the end of the turn", self.line_id)
                self.turn_done.set()
                done = {"status": status, "message": message or turn.text, "turn_id": turn.id}
                self.on_event("done", {**done, **({"api_status": api_status} if api_status else {}), **({"goes_on": True} if turn.goes_on else {})})

    def _api_words(self, e: native_api.ApiError) -> str:
        v = access.vendor(self.provider, self.cfg)
        if e.status == -1:
            return e.raw
        if e.status == 0:
            return f"连不上 {v}：{e.raw[:80]}。"
        return access.api_error_line(self.provider, e.status, e.kind, e.raw, method=f"{self.provider}_key", cfg=self.cfg)

    def _asking(self, turn: _Turn) -> tuple[Callable[[list[dict], Callable[[str], None]], dict], dict[str, dict]]:
        """ask(messages, say) -> the model's answer to them, and the tools it is offered: name -> what they take."""
        key, url, v = access.provider_key(self.provider), native_api.chat_url(self.provider, self.cfg), access.vendor(self.provider, self.cfg)
        if not key and self.llm_call is native_api.stream:
            raise native_api.ApiError(-1, f"{v} 还没填 API key：设置 → AI 服务商。")
        tools, prompt = self._load_tools(), self._system()
        offered = {t["function"]["name"]: t["function"]["parameters"] for t in tools}

        def busy(e: native_api.ApiError) -> None:
            if not turn.retry_said:
                turn.retry_said = True
                text = f"连不上 {v}，正在重试。" if not e.status else access.api_error_line(
                    self.provider, e.status, e.kind, e.raw, method=f"{self.provider}_key", retrying=True, cfg=self.cfg)
                self._emit(turn, "api_error", {"status": e.status, "kind": "", "final": False, "text": text})

        def ask(messages: list[dict], say: Callable[[str], None]) -> dict:
            effort = self.effort
            options = native_api.request_options(self.provider, self.model, effort, effort != "off", self.cfg)
            thinks = options.get("thinking") != {"type": "disabled"}
            whole = native_api.thoughts_back if thinks and self.provider == "deepseek" else list
            thinks = thinks and (self.provider == "deepseek" or bool(depths.levels("native", self.provider, self.model, self.cfg)))
            system = {"role": "system", "content": prompt + (THINK_IN_CHINESE if thinks else "")}
            used: dict[str, int] = {}
            began = time.time()
            try:
                res = native_api.answer(lambda some, on_delta: self.llm_call(url, key, {
                    "model": native_api.chat_model(self.model), "messages": [system, *whole(some)], **options, **({"tools": tools} if tools else {})},
                    on_delta, turn.stop), messages, offered, say, turn.stop, RETRY_WAITS, busy)
                used = res["usage"]
                return res
            except native_api.ApiError as e:
                used = e.usage
                raise
            finally:
                cny = money.cost(self.provider, self.model, used, self.cfg, began)
                with turn.telling:
                    for k in turn.used:
                        turn.used[k] += int(used.get(k) or 0)
                    turn.cny = turn.cny if cny is None else (turn.cny or 0.0) + cny
                prompt_toks = int(used.get("input") or 0) + int(used.get("cache_read") or 0) + int(used.get("cache_write") or 0)
                if prompt_toks > 0:
                    self._emit_context(prompt_toks + int(used.get("output") or 0), estimated=False, source="api")
        return ask, offered

    def _converse(self, turn: _Turn, ctx: native_context.Context) -> None:
        ask, offered = self._asking(turn)
        v = access.vendor(self.provider, self.cfg)
        not_taken = f"（{v} 不收这段内容，已经拿掉。换个来源，或者告诉用户这里看不了。）"
        empty, noted, trimmed, last_words, reminded, answered = 0, False, False, False, False, False
        put_back: Callable[[], None] | None = None  # what gave way because the vendor did not take it
        for _ in range(MAX_TOOL_ROUNDS):
            if turn.stop.is_set():
                return
            if ctx.pictures() > native_context.PICTURES:
                ctx.blind(keep=native_context.LATEST_PICTURES)
            auto_limit = self._auto_limit() if self.store.auto_compact is not False else int(self._context_window() * 0.95)
            if ctx.size() > auto_limit:
                self._sum_up(turn, ctx, ask, mode="auto")
            aloud = _Aloud(self, turn)
            try:
                res = ask(ctx.messages, aloud)
            except native_api.ApiError as e:
                if e.said:
                    ctx.add(turn.id, {"role": "assistant", "content": e.said, **native_context.thought(e.reasoning)})
                elif e.too_long and not trimmed and ctx.trim(ctx.size() // 2):
                    trimmed = True
                    continue
                elif e.refused and not put_back and (put_back := ctx.withdraw(not_taken)):
                    continue
                elif e.refused and put_back:
                    put_back()  # it was not that
                raise
            finally:
                aloud.over()
            content, calls, finish = res["content"], res["tool_calls"], res["finish"]
            if finish == "content_filter" and not content and not calls:
                if not put_back and (put_back := ctx.withdraw(not_taken)):
                    continue
                if put_back:
                    put_back()
            put_back = None
            if turn.stop.is_set():
                ctx.add(turn.id, {"role": "assistant", "content": (content + "\n" if content else "") + "（被用户打断了）"})
                return
            thought = native_context.thought(res["reasoning"])
            if last_words and calls:
                calls = []
                if not content:
                    self._say(turn, "\n同一步反复做都没有进展，先停在这里。")
            if not calls:
                if res["garbled"] and empty < 2:
                    empty += 1
                    ctx.add(turn.id, {"role": "assistant", "content": content or "……", **thought})
                    ctx.add(turn.id, {"role": "user", "content": GARBLED})
                    continue
                left = self._left_undone(turn, content) if finish == "stop" and not last_words else []
                if left and self.words_for == turn.id:
                    turn.goes_on = True  # your words first, then the rest
                elif left and not reminded:
                    reminded = answered = True
                    ctx.add(turn.id, {"role": "assistant", "content": content, **thought})
                    ctx.add(turn.id, {"role": "user", "content": UNDONE.format(todos.by_name(left), HALT if turn.takes_up else "")})
                    continue
                # nothing more to say after a last note, after the reminder, nor in a turn of the service's own
                settled = bool(content) or turn.quiet or last_words or bool(turn.text.strip()) and (noted or answered)
                if not settled and empty < 1 and finish not in ("length", "content_filter"):  # it thought and then said nothing: once more
                    empty += 1
                    continue
                note = {"length": "（太长了，后面的没有说完。）" if content else "想得太久，没有答出内容：拆小一点再问。",
                        "content_filter": f"（{v} 不肯回答这个。）"}.get(finish, "" if settled else "没有答出内容，换个说法再问一次。")
                if note:
                    self._say(turn, note)
                if content + note:
                    ctx.add(turn.id, {"role": "assistant", "content": content + note, **thought})
                return
            notes = {tc["function"]["name"] for tc in calls} <= NOTES
            todo = [self._read_call(tc, offered, cut_short=finish == "length" and tc is calls[-1]) for tc in calls]
            ctx.add(turn.id, {"role": "assistant", "content": content, **thought, "tool_calls": [tc for tc, _, _ in todo]})
            pictures: list[str] = []
            handed_in = turn.list_refused = False
            for tc, args, wrong in todo:
                if turn.stop.is_set():
                    break  # settle() says for the rest that they did not run
                name = tc["function"]["name"]
                if handed_in and not plan.looks(name, args):  # it has not read yet what the user says to its plan
                    args, wrong = None, plan.WAITS
                if turn.list_refused and name in risk.LISTS:
                    args, wrong = None, LIST_WAITS
                handed_in = handed_in or name.endswith("present_plan")
                # the list as it was, beside other steps, is no going round in circles; alone it is
                pictures += self._call(turn, ctx, tc["id"], name, args, wrong, counts=notes or name != "todo_write")
            answered, noted = False, notes and (any(tc["function"]["name"] == RECORD_TOOL for tc in calls) or not todos.left(turn.todos))
            if pictures:  # vendors that take pictures only from the user
                ctx.add(turn.id, {"role": "user", "content": [{"type": "text", "text": "（上面的工具返回的图）"}] + [
                    {"type": "image_url", "image_url": {"url": u}} for u in pictures]})
            if self.words_for == turn.id and not turn.stop.is_set():
                turn.goes_on = True
                return
            if turn.stuck and not turn.stop.is_set():
                ctx.add(turn.id, {"role": "user", "content": STUCK})
                last_words = True
        self._say(turn, ("\n" if turn.text else "") + f"这件事已经连着做了 {MAX_TOOL_ROUNDS} 步，先停在这里。说“继续”就接着做。")

    def _left_undone(self, turn: _Turn, words: str) -> list[str]:
        """The steps still open on the list of this work, when the answer reads like its end and is no question."""
        if not words or textmod.asks(words) or self.store.plan:
            return []
        return todos.left(turn.todos or (self.store.steps() if turn.takes_up else {}))

    @staticmethod
    def _read_call(tc: dict, offered: dict[str, dict], cut_short: bool) -> tuple[dict, dict | None, str]:
        """(the call as it goes into the conversation, its arguments, what is wrong with them)"""
        raw = tc["function"].get("arguments") or ""
        name = native_calls.tool_name(tc["function"]["name"], offered)
        args, wrong = native_calls.arguments(raw, offered.get(name), strict=name in risk.LISTS)
        try:
            as_it_was = args is not None and json.loads(raw) == args
        except ValueError:
            as_it_was = False
        if not as_it_was:  # vendors refuse a call that is not JSON: of one that cannot be read the model sees what it wrote
            raw = json.dumps(args if args is not None else {"没有读懂的原文": raw[:600]}, ensure_ascii=False)
        call = {"id": str(tc.get("id") or "call_" + uuid.uuid4().hex[:12]), "type": "function", "function": {"name": name, "arguments": raw}}
        if isinstance(tc.get("extra_content"), dict):
            call["extra_content"] = tc["extra_content"]
        return call, args, native_calls.CUT_SHORT if wrong and cut_short else wrong

    # ---------- a conversation that has grown too long ----------

    def _sum_up(self, turn: _Turn, ctx: native_context.Context, ask: Callable, *,
                focus: str = "", mode: str = "auto", force: bool = False) -> dict[str, Any]:
        """All but its latest part becomes a summary the model writes; without one the oldest is cut."""
        before = max(int(self.store.context_info().get("used") or 0), ctx.size())
        keep = min(native_context.KEEP, max(6_000, ctx.size() // 4)) if force else native_context.KEEP
        seam = ctx.seam(keep=keep)
        if force and not seam and any(t for t, _ in ctx.items):
            seam = len(ctx.items)
        summary, cid, t0 = "", "sum" + uuid.uuid4().hex[:8], time.monotonic()
        if not turn.quiet:
            self._step(turn, cid, SUM_TOOL, {"focus": focus} if focus else {})
        prompt = SUM_UP + (f"\n额外保留重点：{focus.strip()}" if focus and focus.strip() else "")
        if seam:
            try:
                summary = ask([*ctx.messages[:seam], {"role": "user", "content": prompt}], lambda chunk: None)["content"].strip()
            except native_api.ApiError as e:
                log.warning("[%s] no summary: %s %s", self.line_id, e.status, e.raw[:200])
        if turn.stop.is_set():
            summary = ""
        elif summary:
            ctx.replace_before(seam, "\n\n".join(x for x in (SUMMED, summary, self._users_words(ctx, seam)) if x))
            self._told = None  # the day went with the rest
        if not turn.stop.is_set():
            ctx.trim(limit=self._auto_limit())  # when that was not enough
        after = ctx.size()
        rec = None
        if not turn.stop.is_set() and (summary or after < before):
            rec = self.store.record_compaction(before, after, summary, mode=mode, engine="native", focus=focus)
            self._emit_context(after, estimated=True, source="compact")
            self.on_event("compacted", rec)
        if not turn.quiet:
            self._step_done(turn, cid, SUM_TOOL, {"focus": focus} if focus else {}, bool(summary),
                            summary or "（没有写成摘要，只留下最近的对话。）", int((time.monotonic() - t0) * 1000))
        return {"ok": bool(summary or after < before), "before": before, "after": after,
                "summary": summary, "compaction": rec}

    def compact(self, focus: str = "", mode: str = "manual") -> dict[str, Any]:
        """Explicitly compact the current native context while idle."""
        if not self._alive:
            return {"ok": False, "message": "会话未启动，暂时无法整理上下文。"}
        if self.turn_active:
            return {"ok": False, "message": "当前正在回复，请等这一轮结束后再整理上下文。"}
        if not any(t for t, _ in self.context.items):
            return {"ok": False, "message": "当前对话还没有可整理的内容。"}
        turn = _Turn(QUIET + uuid.uuid4().hex[:10], True, self.context)
        self._turn = turn
        self.turn_done.clear()
        try:
            ask, _ = self._asking(turn)
            res = self._sum_up(turn, self.context, ask, focus=focus, mode=mode, force=True)
            if not res.get("ok"):
                return {"ok": False, "message": "未能生成摘要，请稍后再试。"}
            return res
        except native_api.ApiError as e:
            return {"ok": False, "message": self._api_words(e)}
        except Exception as e:
            log.exception("[%s] native compact failed", self.line_id)
            return {"ok": False, "message": f"整理上下文失败：{e}"}
        finally:
            self._tell_used(turn)
            self.turn_done.set()

    def _users_words(self, ctx: native_context.Context, seam: int, room: int = 6000) -> str:
        """What the user said in the part that goes, word for word: the latest first when there is not room for all."""
        gone, turns, out = {t for t, _ in ctx.items[:seam]}, self.store.known(), []
        last = next((i for i in range(len(turns) - 1, -1, -1) if turns[i]["id"] in gone), -1)
        for t in reversed(turns[:last + 1]):
            text = str(t.get("user") or "").strip()
            if not text or t.get("refused"):
                continue
            text = session_store.both_ends(text, 1500 if out else room)
            room -= len(text)
            if room < 0 and out:
                break
            out.append("- " + text.replace("\n", "\n  "))
        return "用户说过的话（原文，从早到晚）：\n" + "\n".join(reversed(out)) if out else ""

    # ---------- tools ----------

    def _step(self, turn: _Turn, call_id: str, name: str, shown: dict) -> None:
        if not turn.quiet:
            self.store.record_tool_call(turn.id, tool_id=call_id, name=name, arguments=shown, at=len(turn.text), running=True)
        self._emit(turn, "tool", {"id": call_id, "name": name, "input": shown})

    def _step_done(self, turn: _Turn, call_id: str, name: str, shown: dict, ok: bool, out: str, ms: int) -> None:
        if not turn.quiet:
            self.store.record_tool_call(turn.id, tool_id=call_id, name=name, arguments=shown, output=out, ok=ok, duration_ms=ms)
        self._emit(turn, "tool_result", {"id": call_id, "name": name, "input": shown, "ok": ok, "duration_ms": ms,
                                         "output": session_store.both_ends(out, session_store.MAX_TOOL_OUTPUT_CHARS)})

    def _call(self, turn: _Turn, ctx: native_context.Context, call_id: str, name: str, args: dict | None, wrong: str = "",
              counts: bool = True) -> list[str]:
        """Run one tool call and put its result into the conversation; pictures the caller still has to hand over.
        wrong: why it cannot be run. counts: the same call again and again is a sign that it gets nowhere."""
        shown = todos.read(name, args) or args or {}
        self._step(turn, call_id, name, shown)
        t0, asked, pictures = time.monotonic(), self._asking_s, []
        if args is None:
            ok, out = False, wrong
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
        out = native_tools.shorten(access.redact(out), native_tools.MAX_RESULT_CHARS)
        self._step_done(turn, call_id, name, shown, ok, out, max(0, int((time.monotonic() - t0 - (self._asking_s - asked)) * 1000)))
        told, stop = turn.repeats.heed(name, args, ok, out, looks=name in native_tools.NAMES) if counts else ("", False)
        if told:
            out, turn.stuck = f"{out}\n（{told}）", turn.stuck or stop
        if pictures and not self._eyes():
            out, pictures = (out + "\n" if out else "") + f"（{NO_EYES}能用控件名字或文字办的就用文字办。）", []
        if pictures and self.provider == "deepseek":  # takes pictures in the tool's own result
            ctx.add(turn.id, {"role": "tool", "tool_call_id": call_id, "content": [{"type": "text", "text": out or "图："}] + [
                {"type": "image_url", "image_url": {"url": u}} for u in pictures]})
            return []
        ctx.add(turn.id, {"role": "tool", "tool_call_id": call_id, "content": out or "（没有输出）"})
        return pictures

    def _execute(self, turn: _Turn, name: str, args: dict[str, Any]) -> tuple[bool, str, list[str]]:
        if self.store.plan and not plan.looks(name, args):
            return False, plan.REFUSED, []
        if name in native_tools.NAMES:
            return self.toolbox.run(turn, name, args)
        m = re.fullmatch(r"mcp__(\w+?)__(.+)", name)
        client = self.clients.get(m.group(1)) if m else None
        if client is None:
            return False, native_calls.no_such_tool(name, [t["function"]["name"] for t in self._load_tools()]), []
        res = client.call_tool(m.group(2), args, stop=turn.stop)
        texts, pictures = [], []
        for c in res.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "image" and c.get("data"):
                pictures.append(f"data:{c.get('mimeType') or 'image/png'};base64,{c['data']}")
            elif isinstance(c, dict) and c.get("text"):
                texts.append(str(c["text"]))
        return not res.get("isError"), "\n".join(texts), pictures
