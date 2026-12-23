"""Direct native multi-provider Agent Harness engine (DeepSeek, Kimi, OpenAI API key).

Runs pure Python (stdlib HTTP + SSE streaming, zero LiteLLM and zero `claude.exe` wrapper) with:
- Full streaming text output + multi-step tool loop (read/write/edit/list/search files, shell, China-friendly web
  search & fetch, voice-claude control tools, and high-risk gated ok-use desktop/browser tools).
- Unified cross-model session history, expandable tool call logs, and automatic before/after file diff snapshots
  with one-step rollback via SessionStore.
- Built-in context compaction so long sessions stay responsive and within token budgets.
- Exact same Session surface as ClaudeSession and CodexSession (`start / send / interrupt / close / kill /
  restart / rewind_to / rewind_files / alive`) so Switchboard and Line treat all engines identically.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from . import access, ok_use_mcp, risk, self_dev, session_store, testing, web_search
from .config import Config

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 20
MAX_CONTEXT_CHARS = 80_000
MAX_TOOL_RESULT_CHARS = 12_000
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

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


def _builtin_tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "读取工作区或指定路径的文本文件内容，可指定起止行号。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径（相对工作目录或绝对路径）"},
                        "start_line": {"type": "integer", "description": "起始行（从 1 开始，默认 1）"},
                        "end_line": {"type": "integer", "description": "结束行（默认 250）"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "新建或覆写文件，自动记录改动前后快照与 unified diff 以便用户查看或回滚。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径"},
                        "content": {"type": "string", "description": "完整文件内容"},
                    },
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "在文件中精确替换一段文本，自动生成 diff 快照。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径"},
                        "old_text": {"type": "string", "description": "要替换的原文本（必须精确匹配）"},
                        "new_text": {"type": "string", "description": "替换后的新文本"},
                    },
                    "required": ["path", "old_text", "new_text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "列出目录中的文件和子目录。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "目录路径（默认当前工作目录）"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_files",
                "description": "在工作目录中按正则或关键字搜索文件内容。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "搜索关键词或正则表达式"},
                        "path": {"type": "string", "description": "限定子目录（默认当前工作目录）"},
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_shell",
                "description": "在工作目录中运行命令（高危/删除/修改系统命令会先向用户确认）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "要执行的命令"},
                        "timeout": {"type": "integer", "description": "超时秒数（默认 60）"},
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "国内直连网页搜索（Bing 中国 / 百度 / 可选 Bocha），查询最新资料。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "搜索关键词"},
                        "limit": {"type": "integer", "description": "返回条数（1-10，默认 5）"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_fetch",
                "description": "抓取指定网页的正文内容。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "以 http:// 或 https:// 开头的网址"},
                    },
                    "required": ["url"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "rollback_changes",
                "description": "将最近一轮或指定轮次修改过的文件回滚到改动前状态。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "turn_id": {"type": "string", "description": "可选：指定轮次 id；留空回滚最近一次有改动的轮次"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "self_dev_start",
                "description": "启动安全自我修改会话：创建隔离 git worktree（不动当前运行中的程序），返回工作区路径供你修改 voice-claude 自身源码。",
                "parameters": {
                    "type": "object",
                    "properties": {"goal": {"type": "string", "description": "本次自我修改的目标描述"}},
                    "required": ["goal"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "self_dev_diff",
                "description": "查看自我修改隔离工作区的改动文件与 diff。",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "self_dev_verify",
                "description": "在隔离工作区执行自我修改强制验收（py_compile 语法检查 + 核心单元测试 + 安全保护区检查）。",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "self_dev_apply",
                "description": "将验收通过的自我修改应用到主仓库并交由看门狗重启（15 秒启动失败自动回滚）。会先请求用户确认。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "commit_message": {"type": "string", "description": "提交说明（可选）"},
                        "restart": {"type": "boolean", "description": "是否立刻由看门狗重启生效（默认 true）"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "self_dev_rollback",
                "description": "手动退回到上一次自我修改前的安全版本（会先请求用户确认）。",
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]


def _stream_openai_compat(url: str, api_key: str, payload: dict[str, Any],
                          on_delta: Callable[[str], None],
                          stop_event: threading.Event,
                          timeout: float = 120.0) -> dict[str, Any]:
    """Perform one streaming OpenAI-compatible Chat Completions call using stdlib urllib."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    body = json.dumps({**payload, "stream": True, "stream_options": {"include_usage": True}}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "voice-claude-native/2.0",
        },
    )
    text_parts: list[str] = []
    tool_calls_acc: dict[int, dict[str, Any]] = {}
    usage: dict[str, int] = {}

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                if stop_event.is_set():
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk.get("usage"), dict):
                    u = chunk["usage"]
                    usage = {
                        "input": int(u.get("prompt_tokens") or 0),
                        "output": int(u.get("completion_tokens") or 0),
                        "cache_read": int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
                        "cache_write": 0,
                    }
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                content = delta.get("content")
                if content:
                    text_parts.append(content)
                    on_delta(content)
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    slot = tool_calls_acc.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])
    except urllib.error.HTTPError as e:
        raw_err = ""
        try:
            raw_err = e.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise NativeApiError(e.code, raw_err or str(e)) from e

    tool_calls = [tool_calls_acc[k] for k in sorted(tool_calls_acc)]
    return {"content": "".join(text_parts), "tool_calls": tool_calls, "usage": usage}


class NativeApiError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.raw = message


class NativeSession:
    """Direct native engine for DeepSeek, Kimi, and OpenAI API key — zero claude.exe / LiteLLM dependency."""

    def __init__(self, cfg: Config, system_prompt: str, on_event: Callable[[str, Any], None], *,
                 cwd: str | None = None, line_id: str = "app", resume: str = "", model: str | None = None,
                 effort: str | None = None, provider: str = "deepseek",
                 ask: Callable[[str, str, str, dict | None], tuple[bool, str]] | None = None,
                 store: session_store.SessionStore | None = None,
                 llm_call: Callable[..., dict[str, Any]] | None = None,
                 ok_use: ok_use_mcp.OkUseBridge | None = None):
        self.cfg = cfg
        self.system_prompt = system_prompt
        self.on_event = on_event
        self.cwd = os.path.abspath(os.path.expanduser(cwd or cfg.working_directory))
        self.line_id = line_id
        self.provider = provider or "deepseek"
        self.model = model or access.provider_for(self.provider, cfg).model
        self.effort = cfg.effort if effort is None else effort
        self.ask = ask or (lambda action, question, detail="", facts=None: (False, "没有人能批准这项高危操作"))
        self.store = store or session_store.SessionStore(line_id)
        self.llm_call = llm_call or _stream_openai_compat
        self.ok_use = ok_use
        self.port = 0  # set by switchboard for control endpoint tools
        self.session_id = resume or f"native-{line_id}"
        self.messages: list[dict[str, Any]] = []
        self._alive = False
        self.turn_active = False
        self.interrupted = False
        self._stop_event = threading.Event()
        self._lock = threading.Lock()

    @property
    def alive(self) -> bool:
        return self._alive

    def start(self) -> None:
        self._alive = True
        self._stop_event.clear()
        # Restore unified cross-model conversation history so switching providers never loses context
        self.messages = list(self.store.export_chat_messages(max_turns=20, max_chars=24000))
        self.on_event("ready", {"session_id": self.session_id, "engine": "native", "provider": self.provider})

    def send(self, text: str) -> None:
        if not self._alive:
            raise RuntimeError("原生引擎未启动，请稍后再说一遍")
        self.interrupted = False
        self._stop_event.clear()
        self.turn_active = True
        threading.Thread(target=self._run_turn, args=(text,), daemon=True, name=f"native-{self.line_id}").start()

    def interrupt(self) -> None:
        if self.turn_active:
            self.interrupted = True
            self._stop_event.set()

    def close(self) -> None:
        self._alive = False
        self._stop_event.set()
        self.turn_active = False
        if self.ok_use is not None:
            self.ok_use.close()

    def kill(self) -> None:
        self.close()

    def restart(self, model: str | None = None, provider: str | None = None, fresh: bool = False) -> None:
        self.close()
        if provider:
            self.provider = provider
            self.model = model or access.provider_for(self.provider, self.cfg).model
        elif model:
            self.model = model
        if fresh:
            self.store.clear()
            self.messages = []
        self.start()

    def rewind_to(self, keep: dict, drop: dict, single: bool = True) -> None:
        """Truncate unified session history right before `drop` so the user can resend cleanly."""
        tid = str(drop.get("native_turn") or drop.get("turn") or "")
        if tid:
            self.store.truncate_before(tid)
        elif self.store.turns:
            self.store.turns.pop()
            self.store.save()
        self.messages = list(self.store.export_chat_messages(max_turns=20, max_chars=24000))

    def rewind_files(self, turn_id: str = "", dry_run: bool = False) -> dict[str, Any]:
        r = self.store.rollback_turn(turn_id or None, dry_run=dry_run)
        files = list(r.get("restored", [])) + list(r.get("deleted", []))
        return {"ok": r.get("ok", False), "error": "" if r.get("ok") else r.get("message", ""), "files": files, "skipped": len(r.get("skipped", []))}

    # ---------- agent loop ----------

    def _build_tools_list(self) -> list[dict[str, Any]]:
        tools = _builtin_tool_schemas()
        # Attach ok-use tools dynamically when desktop control is enabled and ok-use is installed
        if getattr(self.cfg, "desktop_enabled", True) and getattr(self.cfg, "desktop_backend", "ok-use") == "ok-use":
            if self.ok_use is None and ok_use_mcp.is_installed():
                self.ok_use = ok_use_mcp.OkUseBridge(ask_fn=self.ask)
            if self.ok_use is not None and self.ok_use.available():
                for t in self.ok_use.list_tools():
                    name = str(t.get("name") or "")
                    if not name:
                        continue
                    tools.append({
                        "type": "function",
                        "function": {
                            "name": f"ok_use__{name}",
                            "description": str(t.get("description") or ""),
                            "parameters": t.get("inputSchema") or {"type": "object", "properties": {}},
                        },
                    })
        return tools

    def _compact_messages_if_needed(self) -> None:
        total = sum(len(str(m.get("content") or "")) for m in self.messages)
        if total <= MAX_CONTEXT_CHARS:
            return
        # Trim bulky older tool outputs first while preserving user/assistant turns
        for m in self.messages[:-6]:
            if m.get("role") == "tool" and len(str(m.get("content") or "")) > 600:
                m["content"] = str(m["content"])[:500] + "\n…（早期工具输出已自动压缩）"
        total = sum(len(str(m.get("content") or "")) for m in self.messages)
        while total > MAX_CONTEXT_CHARS and len(self.messages) > 6:
            dropped = self.messages.pop(0)
            total -= len(str(dropped.get("content") or ""))

    def _run_turn(self, user_text: str) -> None:
        turn_entry = self.store.begin_turn(user_text, provider=self.provider, model=self.model)
        turn_id = turn_entry["id"]
        self.on_event("mark", {"native_turn": turn_id})
        self.messages.append({"role": "user", "content": user_text})
        self._compact_messages_if_needed()

        key = access.provider_key(self.provider)
        url = native_chat_url(self.provider, self.cfg)
        if not key and self.llm_call is _stream_openai_compat:
            msg = f"还没填 {access.vendor(self.provider, self.cfg)} 的 API key。"
            self.store.finish_turn(turn_id, msg, status="error")
            self.turn_active = False
            self.on_event("api_error", {"status": 401, "kind": "authentication_failed", "text": msg, "final": True})
            self.on_event("done", {"status": "error", "message": msg, "api_status": 401})
            return

        tools = self._build_tools_list()
        final_text_parts: list[str] = []
        total_usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}

        try:
            for _round in range(MAX_TOOL_ROUNDS):
                if self._stop_event.is_set():
                    break
                payload: dict[str, Any] = {
                    "model": self.model,
                    "messages": [{"role": "system", "content": self.system_prompt}] + self.messages,
                }
                if tools:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto"

                round_text: list[str] = []

                def _emit_delta(chunk: str):
                    round_text.append(chunk)
                    self.on_event("text", chunk)

                res = self.llm_call(url, key, payload, _emit_delta, self._stop_event)
                u = res.get("usage") or {}
                for k in total_usage:
                    total_usage[k] += int(u.get(k) or 0)

                content = str(res.get("content") or "")
                tool_calls = res.get("tool_calls") or []
                if content:
                    final_text_parts.append(content)

                if not tool_calls or self._stop_event.is_set():
                    self.messages.append({"role": "assistant", "content": content})
                    break

                # Append assistant message with tool_calls and execute each tool locally
                self.messages.append({"role": "assistant", "content": content or None, "tool_calls": tool_calls})
                for tc in tool_calls:
                    if self._stop_event.is_set():
                        break
                    cid = str(tc.get("id") or ("c" + uuid.uuid4().hex[:8]))
                    fn = tc.get("function") or {}
                    tname = str(fn.get("name") or "")
                    raw_args = str(fn.get("arguments") or "{}")
                    try:
                        targs = json.loads(raw_args) if raw_args.strip() else {}
                        if not isinstance(targs, dict):
                            targs = {"raw": targs}
                    except json.JSONDecodeError:
                        targs = {"raw": raw_args}

                    self.on_event("tool", {"id": cid, "name": tname, "input": targs})
                    t0 = time.monotonic()
                    ok, out_text = self._execute_tool(turn_id, tname, targs)
                    dur_ms = int((time.monotonic() - t0) * 1000)
                    if len(out_text) > MAX_TOOL_RESULT_CHARS:
                        out_text = out_text[:MAX_TOOL_RESULT_CHARS] + "\n…（结果已截断）"

                    self.store.record_tool_call(turn_id, tool_id=cid, name=tname, arguments=targs,
                                                output=out_text, ok=ok, duration_ms=dur_ms)
                    self.on_event("tool_result", {"id": cid, "name": tname, "input": targs,
                                                  "output": out_text, "ok": ok, "duration_ms": dur_ms})
                    self.messages.append({"role": "tool", "tool_call_id": cid, "content": out_text})

            status = "interrupted" if self.interrupted else "ok"
            full_reply = "\n".join(p for p in final_text_parts if p)
            self.store.finish_turn(turn_id, full_reply, status=status)
            if any(total_usage.values()):
                self.on_event("usage", {
                    "model": self.model, "tokens": total_usage, "all_tokens": total_usage,
                    "cost_usd": None, "cost_basis": "api", "session": self.session_id,
                })
            self.turn_active = False
            self.on_event("done", {"status": status, "message": full_reply, "turn_id": turn_id})

        except NativeApiError as e:
            text = access.api_error_line(self.provider, e.status, "", e.raw, method=f"{self.provider}_key", cfg=self.cfg)
            self.store.finish_turn(turn_id, text, status="error")
            self.turn_active = False
            self.on_event("api_error", {"status": e.status, "kind": "api_error", "text": text, "final": True})
            self.on_event("done", {"status": "error", "message": text, "api_status": e.status})
        except Exception as e:
            log.exception("[%s] native turn failed", self.line_id)
            msg = f"{access.vendor(self.provider, self.cfg)} 调用失败：{e}"
            self.store.finish_turn(turn_id, msg, status="error")
            self.turn_active = False
            self.on_event("done", {"status": "error", "message": msg})

    # ---------- tool execution ----------

    def _resolve_path(self, raw: str) -> Path:
        p = Path(os.path.expanduser(raw or "."))
        if not p.is_absolute():
            p = Path(self.cwd) / p
        return p.resolve()

    def _execute_tool(self, turn_id: str, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        try:
            if name == "read_file":
                p = self._resolve_path(str(args.get("path") or ""))
                if not p.is_file():
                    return False, f"找不到文件：{p}"
                lines = p.read_text("utf-8", errors="replace").splitlines()
                start = max(1, int(args.get("start_line") or 1))
                end = min(len(lines), int(args.get("end_line") or (start + 249)))
                numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
                return True, f"文件 {p}（第 {start}-{end} 行 / 共 {len(lines)} 行）：\n" + "\n".join(numbered)

            if name == "write_file":
                p = self._resolve_path(str(args.get("path") or ""))
                content = str(args.get("content") or "")
                exists, before = session_store.read_text_snapshot(p)
                if exists:
                    ok, why = self.ask("native_write", f"要覆写已有文件 {p.name}，可以吗？", str(p),
                                       {"kind": "file_change", "changes": [{"path": str(p), "kind": "overwrite"}]})
                    if not ok:
                        return False, why or "用户拒绝覆写文件。"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
                diff_rec = self.store.record_file_diff(turn_id, str(p), before if exists else None, content)
                self.on_event("diff", {"turn_id": turn_id, "path": str(p), "action": diff_rec["action"], "diff": diff_rec["diff"]})
                return True, f"已写入 {p}（{len(content)} 字符）。\n{diff_rec['diff'][:2000]}"

            if name == "edit_file":
                p = self._resolve_path(str(args.get("path") or ""))
                if not p.is_file():
                    return False, f"找不到文件：{p}"
                old_text = str(args.get("old_text") or "")
                new_text = str(args.get("new_text") or "")
                before = p.read_text("utf-8", errors="replace")
                if old_text not in before:
                    return False, f"文件 {p.name} 中未找到精确匹配的 old_text。"
                after = before.replace(old_text, new_text, 1)
                p.write_text(after, encoding="utf-8")
                diff_rec = self.store.record_file_diff(turn_id, str(p), before, after)
                self.on_event("diff", {"turn_id": turn_id, "path": str(p), "action": diff_rec["action"], "diff": diff_rec["diff"]})
                return True, f"已修改 {p}。\n{diff_rec['diff'][:2000]}"

            if name == "list_dir":
                p = self._resolve_path(str(args.get("path") or "."))
                if not p.is_dir():
                    return False, f"目录不存在：{p}"
                entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:150]
                lines = [f"[DIR]  {e.name}" if e.is_dir() else f"[FILE] {e.name} ({e.stat().st_size} B)" for e in entries]
                return True, f"目录 {p}：\n" + ("\n".join(lines) or "（空目录）")

            if name == "search_files":
                pattern = str(args.get("pattern") or "")
                root = self._resolve_path(str(args.get("path") or "."))
                if not pattern:
                    return False, "pattern 不能为空"
                rx = re.compile(pattern, re.I)
                hits: list[str] = []
                for dirpath, dirnames, filenames in os.walk(root):
                    dirnames[:] = [d for d in dirnames if d not in (".git", ".venv", "node_modules", "__pycache__")]
                    for fn in filenames:
                        fp = Path(dirpath) / fn
                        try:
                            if fp.stat().st_size > 256 * 1024:
                                continue
                            for idx, line in enumerate(fp.read_text("utf-8", errors="ignore").splitlines(), 1):
                                if rx.search(line):
                                    hits.append(f"{fp.relative_to(root)}:{idx}: {line.strip()[:120]}")
                                    if len(hits) >= 60:
                                        return True, "\n".join(hits) + "\n…（命中过多，已截断）"
                        except OSError:
                            continue
                return True, "\n".join(hits) if hits else "未找到匹配内容。"

            if name == "run_shell":
                cmd = str(args.get("command") or "").strip()
                if not cmd:
                    return False, "command 不能为空"
                rkind, _ = risk.classify("shell", "", cmd, {"kind": "shell", "command": cmd})
                if rkind or any(w in cmd.lower() for w in ("rm ", "del ", "remove-item", "rmdir", "taskkill", "stop-process", "format ", "shutdown")):
                    ok, why = self.ask("native_shell", f"想运行高危命令：{cmd[:80]}，可以吗？", cmd, {"kind": "shell", "command": cmd})
                    if not ok:
                        return False, why or "用户拒绝运行该命令。"
                timeout = max(5, min(300, int(args.get("timeout") or 60)))
                r = subprocess.run(cmd, shell=True, cwd=self.cwd, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
                out = ((r.stdout or "") + ("\n[stderr]\n" + r.stderr if r.stderr else "")).strip()
                return r.returncode == 0, f"退出码 {r.returncode}\n{out or '（无输出）'}"

            if name == "web_search":
                scfg = getattr(self.cfg, "search", {}) or {}
                res = web_search.search(
                    str(args.get("query") or ""),
                    limit=int(args.get("limit") or 5),
                    provider=str(scfg.get("provider") or "auto"),
                    api_key=access.search_api_key(),
                )
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "web_fetch":
                res = web_search.fetch_url(str(args.get("url") or ""))
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "rollback_changes":
                res = self.store.rollback_turn(str(args.get("turn_id") or "") or None)
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "self_dev_start":
                res = self_dev.start(str(args.get("goal") or "self-update"))
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "self_dev_diff":
                res = self_dev.diff()
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "self_dev_verify":
                res = self_dev.verify()
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "self_dev_apply":
                preview = self_dev.diff(max_chars=1000)
                if not preview.get("ok"):
                    return False, str(preview.get("message") or "")
                if preview.get("protected"):
                    return False, f"拒绝自动应用：触及受保护内核文件 {', '.join(preview['protected'])}。"
                files = preview.get("files") or []
                ok, why = self.ask("self_dev_apply", f"自我修改已通过验收（改动 {len(files)} 个文件），要应用并重启吗？",
                                   preview.get("message", "")[:600], {"kind": "self_dev"})
                if not ok:
                    return False, why or "用户拒绝应用自我修改。"
                res = self_dev.apply(commit_message=str(args.get("commit_message") or ""),
                                     launch_watchdog=bool(args.get("restart", True)))
                return bool(res.get("ok")), str(res.get("message") or "")

            if name == "self_dev_rollback":
                ok, why = self.ask("self_dev_apply", "要把程序退回到上一次自我修改前的安全版本吗？", "", {"kind": "self_dev"})
                if not ok:
                    return False, why or "用户取消回滚。"
                res = self_dev.rollback()
                return bool(res.get("ok")), str(res.get("message") or "")

            if name.startswith("ok_use__"):
                real_name = name[len("ok_use__"):]
                if self.ok_use is None:
                    self.ok_use = ok_use_mcp.OkUseBridge(ask_fn=self.ask)
                res = self.ok_use.call_tool(real_name, args)
                parts = [str(c.get("text") or "") for c in (res.get("content") or []) if isinstance(c, dict)]
                return not bool(res.get("isError")), "\n".join(p for p in parts if p) or json.dumps(res, ensure_ascii=False)

            return False, f"未知工具：{name}"
        except Exception as e:
            return False, f"工具 {name} 执行出错：{e}"


def quick_probe(pid: str, cfg: Config, timeout: float = 30.0) -> dict[str, Any]:
    """Direct lightweight connectivity test for a native API-key provider (no claude.exe needed)."""
    if testing.under_test_runner():
        return {"ok": False, "message": testing.REFUSAL, "seconds": 0.0}
    key = access.provider_key(pid)
    if not key:
        return {"ok": False, "message": f"还没填 {access.vendor(pid, cfg)} 的 API key。", "seconds": 0.0}
    p = access.provider_for(pid, cfg)
    url = native_chat_url(pid, cfg)
    t0 = time.time()
    stop = threading.Event()
    chunks: list[str] = []
    try:
        res = _stream_openai_compat(
            url, key,
            {"model": p.model, "messages": [{"role": "user", "content": "只回答一个字：好"}], "max_tokens": 16},
            chunks.append, stop, timeout=timeout,
        )
        secs = time.time() - t0
        ans = (res.get("content") or "".join(chunks)).strip()
        if ans:
            return {"ok": True, "message": f"直连接通了，{access.vendor(pid, cfg)} 回答“{ans[:20]}”（{secs:.1f} 秒）。", "seconds": secs}
        return {"ok": False, "message": "服务商返回为空。", "seconds": secs}
    except NativeApiError as e:
        return {"ok": False, "message": access.api_error_line(pid, e.status, "", e.raw, cfg=cfg), "seconds": time.time() - t0}
    except Exception as e:
        return {"ok": False, "message": f"直连失败：{e}", "seconds": time.time() - t0}
