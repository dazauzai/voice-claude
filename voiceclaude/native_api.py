"""Asking a vendor's own API (DeepSeek, Kimi, OpenAI: Chat Completions, streamed) for one answer. Standard library only."""
from __future__ import annotations

import http.client
import json
import queue
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Iterable

from . import access, native_calls, native_context, testing
from .config import Config

URLS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "kimi": "https://api.moonshot.cn/v1/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
}
CONNECT_S = 15.0
SILENT_S = 300.0  # not a byte for so long: the connection is dead
SILENT_DEEPSEEK_S = 90.0  # it sends a sign of life while a question waits; the others may think for minutes without one
RETRY_STATUS = {0, 408, 409, 429, 500, 502, 503, 504, 529}
PIECES = 4  # an answer that breaks off is taken up so many times


def chat_url(pid: str, cfg: Config | None = None) -> str:
    """The address of this vendor's Chat Completions ([providers.<id>] chat_url, openai_base_url or base_url change it)."""
    over = dict((getattr(cfg, "providers", None) or {}).get(pid, {})) if cfg is not None else {}
    if over.get("chat_url"):
        return str(over["chat_url"]).strip()
    if over.get("openai_base_url"):
        return str(over["openai_base_url"]).rstrip("/") + "/chat/completions"
    if over.get("base_url"):  # may be the one for Claude Code (https://api.moonshot.ai/anthropic)
        b = str(over["base_url"]).rstrip("/")
        if b.endswith("/anthropic"):
            return b[:-len("/anthropic")] + "/v1/chat/completions"
        return b if b.endswith("/chat/completions") else b + "/chat/completions"
    return URLS.get(pid, URLS["deepseek"])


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
    return provider in ("openai", "gemini")


def request_options(provider: str, model: str, effort: str, thinking: bool, cfg: Config | None = None) -> dict[str, Any]:
    """Thinking on / off and how hard (depths.py), in the vendor's own fields."""
    m, effort = chat_model(model).lower(), (effort or "").lower()
    level = {"minimal": "low", "low": "low", "medium": "high", "high": "high", "xhigh": "high", "max": "max"}.get(effort, "")
    out: dict[str, Any] = {}
    if provider == "deepseek":
        if not thinking:
            out["thinking"] = {"type": "disabled"}
            out["max_tokens"] = 65_536  # as much as it may write when it thinks; unasked it stops after 8K, in the middle of a file
        elif level:
            out["reasoning_effort"] = level
    elif provider == "kimi":
        if m.startswith("kimi-k3"):  # always thinks; without the field it thinks as hard as it can
            out["reasoning_effort"] = level or "low"
        elif m.startswith("kimi-k2.6") and not thinking:
            out["thinking"] = {"type": "disabled"}
    elif provider == "gemini":
        if not thinking or effort == "off":
            out["reasoning_effort"] = "none"
        elif effort in ("low", "medium", "high"):
            out["reasoning_effort"] = effort
        elif level:
            out["reasoning_effort"] = "high" if level == "max" else level
    over = (getattr(cfg, "providers", None) or {}).get(provider, {}) if cfg is not None else {}
    if isinstance(over.get("extra_body"), dict):
        out.update(over["extra_body"])
    return out


def heard(on_delta: Callable[[str], None], what: str) -> Callable[..., None]:
    """Whoever gets the words may hear of more, by methods beside the call: thought(piece), "" = it has stopped thinking, and
    writing(tool, characters) while a call is still being written."""
    return getattr(on_delta, what, None) or (lambda *a: None)


def thoughts_back(messages: list[dict]) -> list[dict]:
    """DeepSeek refuses its own tool call when what it thought before it is missing, be it nothing: it was told not to
    think, say, and now it is to (400)."""
    return [m if "reasoning_content" in m or not m.get("tool_calls") else {**m, "reasoning_content": ""} for m in messages]


class ApiError(RuntimeError):
    """status 0: no answer at all (no network, a timeout, a dropped connection); -1: not even asked, the message says why."""

    def __init__(self, status: int, message: str, kind: str = "", wait: float = 0.0):
        super().__init__(message)
        self.status, self.raw, self.kind = status, message, kind
        self.wait = wait  # seconds the vendor asks us to wait
        self.reasoning = ""  # what it had thought when the connection went
        self.said = ""  # and said, in an answer that could not be brought to its end
        self.usage: dict[str, int] = {}

    @property
    def refused(self) -> bool:
        return access.words_refused(self.status, self.kind, self.raw)

    @property
    def too_long(self) -> bool:
        return self.status in (400, 413) and bool(re.search(r"context|too (?:long|large)|maximum|token", self.raw, re.I))


def error_text(raw: str) -> tuple[str, str]:
    """The vendor's own sentence and its type (or code) out of an error body."""
    try:
        d = json.loads(raw)
    except ValueError:
        return raw, ""
    e = d.get("error", d) if isinstance(d, dict) else d
    return (str(e.get("message") or raw), str(e.get("type") or e.get("code") or "")) if isinstance(e, dict) else (str(e), "")


class _Connection(http.client.HTTPSConnection):
    """Gives up soon when nobody answers, and is patient once somebody did."""

    def connect(self) -> None:
        patience, self.timeout = self.timeout, CONNECT_S
        super().connect()
        self.sock.settimeout(patience)


class _Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Connection, req, context=self._context)


def _read(req: urllib.request.Request, timeout: float, lines: queue.Queue, held: dict) -> None:
    """In its own thread, so a stop never waits for the network: the answer's lines, then None or the exception."""
    try:
        # an opener of its own: the proxy the computer uses now, not the one it used when the program started
        with access.opener(_Handler).open(req, timeout=timeout) as resp:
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
        said, kind = error_text(body)
        wait = (e.headers or {}).get("Retry-After") or ""
        lines.put(ApiError(e.code, said or str(e), kind, float(wait) if wait.isdigit() else 0.0))
    except Exception as e:
        lines.put(ApiError(0, str(getattr(e, "reason", "") or e) or type(e).__name__))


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


def stream(url: str, api_key: str, payload: dict[str, Any], on_delta: Callable[[str], None], stop: threading.Event,
           timeout: float = 0.0) -> dict[str, Any]:
    """One streamed call: {content, reasoning, tool_calls, usage, finish}."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    body = json.dumps({**payload, "stream": True, "stream_options": {"include_usage": True}}, ensure_ascii=False).encode("utf-8", "replace")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "text/event-stream",
        "User-Agent": "voice-claude/2"})
    lines: queue.Queue = queue.Queue()
    held: dict = {}
    timeout = timeout or (SILENT_DEEPSEEK_S if "api.deepseek.com" in url else SILENT_S)
    threading.Thread(target=_read, args=(req, timeout, lines, held), daemon=True, name="native-http").start()
    return parse_stream(lines, on_delta, stop, lambda: _hang_up(held))


def parse_stream(lines: queue.Queue, on_delta: Callable[[str], None], stop: threading.Event,
                 hang_up: Callable[[], None] = lambda: None) -> dict[str, Any]:
    text: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, int] = {}
    finish, ended, thinking = "", False, False
    thought, writing = heard(on_delta, "thought"), heard(on_delta, "writing")

    def broken(e: ApiError) -> ApiError:
        e.reasoning = "".join(reasoning)
        return e
    while not ended:
        if stop.is_set():
            hang_up()
            break
        try:
            raw = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if raw is None:
            break
        if isinstance(raw, Exception):
            raise broken(raw)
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
            raise broken(ApiError(int(chunk["error"].get("status") or 500), *error_text(data)))
        if isinstance(chunk.get("usage"), dict):
            usage = _usage(chunk["usage"])
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            if delta.get("reasoning_content"):
                reasoning.append(delta["reasoning_content"])
                thinking = True
                thought(delta["reasoning_content"])
            if thinking and (delta.get("content") or delta.get("tool_calls")):
                thinking = False
                thought("")
            if delta.get("content"):
                text.append(delta["content"])
                on_delta(delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(int(tc.get("index") or 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                slot["id"] = str(tc.get("id") or "") or slot["id"]
                if isinstance(tc.get("extra_content"), dict):
                    # Gemini requires the opaque thought signature back with the tool call.
                    slot["extra_content"] = tc["extra_content"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += str(fn.get("name") or "")
                slot["function"]["arguments"] += str(fn.get("arguments") or "")
                writing(slot["function"]["name"], len(slot["function"]["arguments"]))
    if stop.is_set():
        finish = finish or "stopped"
    elif finish in ("insufficient_system_resource", "aborted"):
        raise broken(ApiError(503, "服务器忙"))
    elif not finish and not ended:
        raise broken(ApiError(0, "回答到一半连接断了"))
    return {"content": "".join(text), "reasoning": "".join(reasoning), "tool_calls": [calls[k] for k in sorted(calls)],
            "usage": usage, "finish": finish}


def answer(ask: Callable[[list[dict], Callable[[str], None]], dict], messages: list[dict], names: Iterable[str], say: Callable[[str], None],
           stop: threading.Event, waits: tuple[float, ...], busy: Callable[[ApiError], None] = lambda e: None) -> dict[str, Any]:
    """One answer to its end: asked for again while the vendor is busy, taken up where it broke off when the connection
    went or it was too long for one piece. What `say` gets is for the user: no call that was written out as text.
    {content, reasoning, tool_calls, usage, finish, garbled}; raises ApiError when it cannot be had."""
    said, reasoning, usage = "", "", {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    tries = pieces = 0
    while not stop.is_set():
        new: list[str] = []

        def out(chunk: str) -> None:
            new.append(chunk)
            say(chunk)
        joined = native_calls.Joined(said, out) if said else None
        visible = native_calls.Visible(joined or out)
        # (what it thinks before it goes on in the middle of a table or a sentence stays out of it)
        visible.thought, visible.writing = heard(None if said else say, "thought"), heard(say, "writing")
        so_far = [{"role": "assistant", "content": said, **native_context.thought(reasoning)}, {"role": "user", "content": native_calls.go_on(said)}] if said else []
        res: dict[str, Any] = {}
        broke = None
        try:
            res = ask([*messages, *so_far], visible)
        except ApiError as e:
            broke = e
        visible.end()
        if joined:
            joined.end()
        text = "".join(new)
        said += text
        if text or broke is None:  # thoughts that led to nothing are thought again
            reasoning += str((broke.reasoning if broke else res.get("reasoning")) or "")
        for k in usage:
            usage[k] += int((res.get("usage") or {}).get(k) or 0)
        if stop.is_set():
            break
        if broke is None:
            _, calls, garbled = native_calls.written_out(str(res.get("content") or ""), names)
            calls = res.get("tool_calls") or calls
            if res.get("finish") != "length" or calls or not text or pieces >= PIECES:
                return {"content": said, "reasoning": reasoning, "tool_calls": calls, "usage": usage, "finish": res.get("finish") or "",
                        "garbled": garbled and not calls}
            tries, pieces = 0, pieces + 1
            continue
        tries, pieces = (0, pieces + 1) if text else (tries, pieces)
        if broke.status not in RETRY_STATUS or tries >= len(waits) or pieces > PIECES or access.out_of_credit(broke.status, broke.kind, broke.raw):
            broke.said, broke.reasoning, broke.usage = said, reasoning, usage
            raise broke
        if broke.reasoning and not text:
            visible.thought("\n\n")  # what it thinks now is thought anew
        if tries and not said:
            busy(broke)
        stop.wait(max(waits[tries], min(broke.wait, 60.0)))
        tries += 1
    return {"content": said, "reasoning": reasoning, "tool_calls": [], "usage": usage, "finish": "stopped", "garbled": False}


def probe(pid: str, cfg: Config, timeout: float = 30.0) -> dict[str, Any]:
    """Does this vendor answer with the saved key? One tiny question."""
    if testing.under_test_runner():
        return {"ok": False, "message": testing.REFUSAL, "seconds": 0.0}
    v, key, p = access.vendor(pid, cfg), access.provider_key(pid), access.provider_for(pid, cfg)
    if not key:
        return {"ok": False, "message": f"{v} 还没填 API key。", "seconds": 0.0}
    t0 = time.time()
    options = {"thinking": {"type": "disabled"}} if pid == "deepseek" else request_options(pid, p.model, "low", False, cfg)
    try:
        res = stream(chat_url(pid, cfg), key, {
            "model": chat_model(p.model), "messages": [{"role": "user", "content": "只回答一个字：好"}], **options}, lambda s: None,
            threading.Event(), timeout)
    except ApiError as e:
        words = f"连不上 {v}：{e.raw[:80]}。" if e.status == 0 else access.api_error_line(pid, e.status, e.kind, e.raw, method=f"{pid}_key", cfg=cfg)
        return {"ok": False, "message": words, "seconds": time.time() - t0}
    except Exception as e:
        return {"ok": False, "message": f"连不上 {v}：{e}。", "seconds": time.time() - t0}
    secs = time.time() - t0
    if res.get("content") or res.get("reasoning"):
        return {"ok": True, "message": f"接通了，{v} 用 {secs:.1f} 秒回答。", "seconds": secs}
    return {"ok": False, "message": f"{v} 什么都没有回。", "seconds": secs}
