"""Asking a vendor's own API for one answer, streamed: DeepSeek and Kimi by Chat Completions, OpenAI by its Responses API
(native_responses.py puts that into the same form). Standard library only."""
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
from email.utils import formatdate, parsedate_to_datetime
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlsplit

from . import access, native_calls, native_context, native_responses, network, testing
from .config import Config
from .mcp_links import loopback

CHAT = "/chat/completions"
URLS = {
    "deepseek": "https://api.deepseek.com/v1" + CHAT,
    "kimi": "https://api.moonshot.cn/v1" + CHAT,
    "openai": "https://api.openai.com/v1" + native_responses.ENDING,
}
CONNECT_S = 15.0
SILENT_S = 300.0  # not a byte for so long: the connection is dead
SILENT_DEEPSEEK_S = 90.0  # it sends a sign of life while a question waits; the others may think for minutes without one
SILENT_OPENAI_S = 600.0  # it can be told to think much longer
RETRY_STATUS = {0, 408, 409, 429, 500, 502, 503, 504, 529}
PIECES = 4  # an answer that breaks off is taken up so many times
LONGEST_WAIT = 120.0  # a vendor that asks for more seconds is not waited for: that is told at once
SILENTLY_S = 5.0  # the first wait goes unsaid when it is no longer than this
# What an address has refused for a model since the program started, so it is not tried again: "chat" (it wants to be asked
# the other way), or a word of native_responses.not_taken.
_TOLD: dict[tuple[str, str], tuple[str, ...]] = {}
_THE_OTHER_WAY = re.compile(r"v1/responses|responses api", re.I)


def chat_url(pid: str, cfg: Config | None = None) -> str:
    """Where this vendor is asked ([providers.<id>] chat_url, openai_base_url or base_url change it). How it is asked goes
    by the end of the address: an own one is taken for Chat Completions, which every relay has, unless it says /responses."""
    over = dict((getattr(cfg, "providers", None) or {}).get(pid, {})) if cfg is not None else {}
    if over.get("chat_url"):
        return str(over["chat_url"]).strip()
    b = str(over.get("openai_base_url") or over.get("base_url") or "").strip().rstrip("/")
    if not b:
        return URLS.get(pid, URLS["deepseek"])
    if b.endswith("/anthropic"):  # the one for Claude Code (https://api.moonshot.ai/anthropic)
        b = b[:-len("/anthropic")] + "/v1"
    if b.endswith((CHAT, native_responses.ENDING)):
        return b
    return b + (native_responses.ENDING if urlsplit(b).hostname == "api.openai.com" else CHAT)


def by_responses(url: str) -> bool:
    return url.rstrip("/").endswith(native_responses.ENDING)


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
    elif provider == "openai" and by_responses(chat_url(provider, cfg)) and (how := native_responses.reasoning(m, effort, thinking)):
        out["reasoning"] = how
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

    def __init__(self, status: int, message: str, kind: str = "", about: str = "", wait: float = 0.0):
        super().__init__(message)
        self.status, self.raw, self.kind = status, message, kind
        self.about = about  # the field of the request that is wrong
        self.wait = wait  # seconds the vendor asks us to wait
        self.final = False  # or that it does not want to be asked again
        self.reasoning = ""  # what it had thought when the connection went
        self.said = ""  # and said, in an answer that could not be brought to its end
        self.usage: dict[str, int] = {}

    @property
    def refused(self) -> bool:
        return self.picture or access.words_refused(self.status, self.kind, self.raw)

    @property
    def picture(self) -> bool:
        """It is a picture that is not taken: its kind, or its size (OpenAI says so by a code)."""
        return self.status in (400, 413) and "image" in self.kind

    @property
    def too_long(self) -> bool:
        return self.status in (400, 413) and not self.picture and "schema" not in self.raw.lower() and bool(re.search(r"context|too (?:long|large)|maximum|token", self.raw, re.I))

    @property
    def sealed(self) -> bool:
        """OpenAI cannot open what it had sealed of its thinking."""
        return "invalid_encrypted_content" in self.kind


def error_text(raw: str) -> tuple[str, str, str]:
    """The vendor's own sentence, its type and code, and the field it is about, out of an error body."""
    try:
        d = json.loads(raw)
    except ValueError:
        return raw, "", ""
    return _told(d.get("error", d) if isinstance(d, dict) else d, raw)


def _told(e: Any, raw: str = "") -> tuple[str, str, str]:
    if not isinstance(e, dict):
        return str(e), "", ""
    kind = " ".join(dict.fromkeys(str(e[k]) for k in ("type", "code") if e.get(k)))
    return str(e.get("message") or raw or kind), kind, str(e.get("param") or "")


def _wait(headers: Any) -> float:
    """So many seconds the vendor asks us to wait. It may say so in milliseconds, or by a date."""
    ms, s, now = ((headers or {}).get(k) or "" for k in ("Retry-After-Ms", "Retry-After", "Date"))
    if ms.isdigit() or s.isdigit():
        return float(ms) / 1000 if ms.isdigit() else float(s)
    try:
        return max(0.0, (parsedate_to_datetime(s) - parsedate_to_datetime(now or formatdate(usegmt=True))).total_seconds())
    except (TypeError, ValueError):
        return 0.0


class _Connection(http.client.HTTPSConnection):
    """Gives up soon when nobody answers, and is patient once somebody did."""

    def connect(self) -> None:
        patience, self.timeout = self.timeout, CONNECT_S
        super().connect()
        self.sock.settimeout(patience)


class _Handler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Connection, req, context=self._context)


def _refusal(e: Exception) -> ApiError:
    """What a request ended with, as an ApiError."""
    if isinstance(e, ValueError) and ("header value" in str(e) or getattr(e, "encoding", "") == "latin-1"):  # (its text can have the key in it)
        return ApiError(-1, "API key 里有不该有的字符：设置 → AI 服务商，重新粘贴一次。")
    if isinstance(e, UnicodeError) or isinstance(e, http.client.InvalidURL) and "control characters" in str(e):  # it has not left the computer
        return ApiError(-1, "服务商的地址里有不该有的字符：看看 config.toml 里的 base_url。")
    if not isinstance(e, urllib.error.HTTPError):
        return ApiError(0, str(getattr(e, "reason", "") or e) or type(e).__name__)
    try:
        body = e.read().decode("utf-8", errors="replace")[:2000]
    except Exception:
        body = ""
    said, kind, about = error_text(body)
    err = ApiError(e.code, said or str(e), kind, about, _wait(e.headers))
    err.final = (e.headers or {}).get("x-should-retry") == "false"
    return err


def _read(req: urllib.request.Request, timeout: float, lines: queue.Queue, held: dict) -> None:
    """In its own thread, so a stop never waits for the network: the answer's lines, then None or the exception."""
    try:
        # an opener of its own: the proxy the computer uses now, not the one it used when the program started
        with access.opener(_Handler).open(req, timeout=timeout) as resp:
            held["resp"] = resp
            begun = b""
            for raw in resp:
                if not begun:
                    begun = raw.strip(b"\xef\xbb\xbf \t\r\n")
                    if begun.startswith(b"<"):  # as good as a 404: many relays show their own page then
                        lines.put(ApiError(404, "a web page", access.WEB_PAGE))
                        return
                lines.put(raw)
                if held.get("stop"):
                    return
        lines.put(None)
    except Exception as e:
        lines.put(_refusal(e))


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
    """One streamed call: {content, reasoning, tool_calls, usage, finish}, and from OpenAI native_responses.OWN."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    return _stream(url, api_key, payload, on_delta, stop, timeout)


def _stream(url: str, api_key: str, payload: dict[str, Any], on_delta: Callable[[str], None], stop: threading.Event,
            timeout: float = 0.0) -> dict[str, Any]:
    """(The tests ask a server of their own with this one.)"""
    here = (url, str(payload.get("model") or ""))
    first = None  # what it said when it wanted to be asked the other way
    while True:
        told = _TOLD.get(here, ())
        to = url.rstrip("/")[:-len(CHAT)] + native_responses.ENDING if "chat" in told else url
        if by_responses(to):
            body, parse = native_responses.leave_out(native_responses.request({**payload, "stream": True}), told), parse_responses
        else:
            body, parse = {**payload, "messages": native_responses.without_own(payload["messages"]), "stream": True,
                           "stream_options": {"include_usage": True}}, parse_stream
        lines: queue.Queue = queue.Queue()
        held: dict = {}
        req = urllib.request.Request(to, data=json.dumps(body, ensure_ascii=False).encode("utf-8", "replace"), method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "text/event-stream",
            "User-Agent": "voice-claude/2"})
        patience = timeout or (SILENT_DEEPSEEK_S if "api.deepseek.com" in url else SILENT_OPENAI_S if by_responses(to) else SILENT_S)
        threading.Thread(target=_read, args=(req, patience, lines, held), daemon=True, name="native-http").start()
        try:
            return parse(lines, on_delta, stop, lambda: _hang_up(held))
        except ApiError as e:
            if first and (e.status in (404, 405, 501) or "not implemented" in e.raw.lower()):  # a relay that does not have it
                _TOLD[here] = tuple(w for w in _TOLD.get(here, ()) if w != "chat")
                first.kind = f"{first.kind} {access.NO_OTHER_WAY}".strip()
                raise first
            if parse is parse_responses:
                what = native_responses.not_taken(body, e.status, e.kind, e.about, e.raw)
            else:
                what = "chat" if e.status in (400, 404) and url.rstrip("/").endswith(CHAT) and _THE_OTHER_WAY.search(e.raw) else ""
            if not what or what in told:
                raise
            first = e if what == "chat" else first
            _TOLD[here] = (*told, what)


def _data(lines: queue.Queue, stop: threading.Event, hang_up: Callable[[], None]) -> Iterator[str]:
    """What the events of a stream carry, as they come, until it ends or the user stops it."""
    while True:
        if stop.is_set():
            hang_up()
            return
        try:
            raw = lines.get(timeout=0.1)
        except queue.Empty:
            continue
        if raw is None:
            return
        if isinstance(raw, Exception):
            raise raw
        line = raw.decode("utf-8", errors="replace").strip()
        if line.startswith("data:"):  # else a blank line, its name, or the ": keep-alive" DeepSeek sends while it is busy
            yield line[5:].strip()


def parse_responses(lines: queue.Queue, on_delta: Callable[[str], None], stop: threading.Event,
                    hang_up: Callable[[], None] = lambda: None) -> dict[str, Any]:
    """What parse_stream does, for the events of the Responses API."""
    thoughts: list[str] = []

    def thought(piece: str) -> None:
        thoughts.append(piece)
        heard(on_delta, "thought")(piece)

    def events() -> Iterator[dict[str, Any]]:
        for data in _data(lines, stop, hang_up):
            try:
                event = json.loads(data)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event
    try:
        res = native_responses.read(events(), on_delta, thought, heard(on_delta, "writing"))
        wrong = res.pop("error")
        if stop.is_set():
            res["finish"] = res["finish"] or "stopped"
        elif wrong is not None:
            said, kind, about = _told(wrong)
            raise ApiError(native_responses.status(kind), said, kind, about)
        elif not res["finish"]:
            raise ApiError(0, "回答到一半连接断了")
        return res
    except ApiError as e:
        e.reasoning = "".join(thoughts)
        raise


def parse_stream(lines: queue.Queue, on_delta: Callable[[str], None], stop: threading.Event,
                 hang_up: Callable[[], None] = lambda: None) -> dict[str, Any]:
    text: list[str] = []
    reasoning: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    usage: dict[str, int] = {}
    finish, ended, thinking = "", False, False
    thought, writing = heard(on_delta, "thought"), heard(on_delta, "writing")

    try:
        for data in _data(lines, stop, hang_up):
            if data == "[DONE]":
                ended = True
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if isinstance(chunk.get("error"), dict):  # refused in the middle of the stream
                raise ApiError(int(chunk["error"].get("status") or 500), *error_text(data))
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
                    fn = tc.get("function") or {}
                    slot["function"]["name"] += str(fn.get("name") or "")
                    slot["function"]["arguments"] += str(fn.get("arguments") or "")
                    writing(slot["function"]["name"], len(slot["function"]["arguments"]))
        if stop.is_set():
            finish = finish or "stopped"
        elif finish in ("insufficient_system_resource", "aborted"):
            raise ApiError(503, "服务器忙")
        elif not finish and not ended:
            raise ApiError(0, "回答到一半连接断了")
    except ApiError as e:
        e.reasoning = "".join(reasoning)
        raise
    return {"content": "".join(text), "reasoning": "".join(reasoning), "tool_calls": [calls[k] for k in sorted(calls)],
            "usage": usage, "finish": finish}


def answer(ask: Callable[[list[dict], Callable[[str], None]], dict], messages: list[dict], names: Iterable[str], say: Callable[[str], None],
           stop: threading.Event, waits: tuple[float, ...], busy: Callable[[ApiError], None] = lambda e: None) -> dict[str, Any]:
    """One answer to its end: asked for again while the vendor is busy, taken up where it broke off when the connection
    went or it was too long for one piece. What `say` gets is for the user: no call that was written out as text.
    {content, reasoning, tool_calls, usage, finish, garbled}, with native_responses.OWN when it came in one piece; raises
    ApiError when it cannot be had."""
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
                own = {k: res[k] for k in native_responses.OWN if res.get(k)} if said == text else {}
                return {"content": said, "reasoning": reasoning, "tool_calls": calls, "usage": usage, "finish": res.get("finish") or "",
                        "garbled": garbled and not calls, **own}
            tries, pieces = 0, pieces + 1
            continue
        tries, pieces = (0, pieces + 1) if text else (tries, pieces)
        if broke.status not in RETRY_STATUS or broke.final or broke.wait > LONGEST_WAIT or tries >= len(waits) or pieces > PIECES \
                or access.out_of_credit(broke.status, broke.kind, broke.raw) or access.at_its_limit(broke.kind):
            broke.said, broke.reasoning, broke.usage = said, reasoning, usage
            raise broke
        if broke.reasoning and not text:
            visible.thought("\n\n")  # what it thinks now is thought anew
        if tries or broke.wait > SILENTLY_S:
            busy(broke)
        stop.wait(max(waits[tries], broke.wait))
        tries += 1
    return {"content": said, "reasoning": reasoning, "tool_calls": [], "usage": usage, "finish": "stopped", "garbled": False}


def list_models(pid: str, cfg: Config | None = None, timeout: float = 10.0) -> ApiError | None:
    """The vendor is asked which models it has, which costs nothing and takes a key that is good. None: it told; else what it
    said. (404 also for a list from somebody else's address: there it may be shown to everybody.)"""
    url = chat_url(pid, cfg).rstrip("/").removesuffix(CHAT).removesuffix(native_responses.ENDING)
    host = urlsplit(url).hostname or ""
    if testing.under_test_runner() and not loopback(host):
        raise RuntimeError(testing.REFUSAL)
    req = urllib.request.Request(url + "/models", headers={
        "Authorization": f"Bearer {access.provider_key(pid)}", "Accept": "application/json", "User-Agent": "voice-claude/2"})
    try:
        with access.opener().open(req, timeout=timeout) as resp:
            told = resp.read(1 << 20)
    except Exception as e:
        return _refusal(e)
    return None if b'"data"' in told and host in (*network.HOME, *network.ABROAD) else ApiError(404, "no list of its own")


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
        words = e.raw if e.status == -1 else network.explain(chat_url(pid, cfg), v, e.raw) if e.status == 0 else access.api_error_line(pid, e.status, e.kind, e.raw, method=f"{pid}_key", cfg=cfg)
        return {"ok": False, "message": words, "seconds": time.time() - t0}
    except Exception as e:
        return {"ok": False, "message": f"连不上 {v}：{e}。", "seconds": time.time() - t0}
    secs = time.time() - t0
    if res.get("content") or res.get("reasoning"):
        return {"ok": True, "message": f"接通了，{v} 用 {secs:.1f} 秒回答。", "seconds": secs}
    return {"ok": False, "message": f"{v} 什么都没有回。", "seconds": secs}
