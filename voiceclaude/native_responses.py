"""OpenAI's Responses API: only there do its present models think and use tools at the same time.

The engine keeps a conversation in one form for every vendor (native_context.py: messages, tool_calls). Here a request is put
into OpenAI's form, and its stream is read back into ours. OpenAI is told not to store it (store = false), so what the model
thought comes sealed (encrypted_content) and goes back in its place with everything else it gave out: then it can go on from
there after a tool.

After OpenAI's own pages, read on 2026-12-26: developers.openai.com/api/docs/guides/ migrate-to-responses, reasoning,
function-calling, streaming-responses, prompt-caching, error-codes, safety-checks/misalignment-monitoring, /api/docs/models,
and the reference of POST /responses.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable

ENDING = "/responses"  # how its address ends
OWN = ("items", "reasoning_tokens")  # what is kept with an answer for OpenAI alone
# how hard a model can think, by how its name begins; one that is not here is asked without the field
_EFFORTS = ((("gpt-6-luna", "gpt-6.1-terra", "gpt-5.6"), "none low medium high xhigh max"), (("gpt-6",), "low medium high xhigh max"),
            (("gpt-5.4",), "none low medium high xhigh"), (("gpt-5", "o3", "o4"), "low medium high"))
_LIMITED = re.compile(r"rate_limit|slow_down|quota|credit|_limit_exceeded")
_OURS = re.compile(r"^(invalid|unsupported|missing|unknown_param|image|empty_image|failed_to_download|context_length|data_residency)|polic|not_found")


# ---------- our form -> theirs ----------

def request(payload: dict[str, Any]) -> dict[str, Any]:
    """The body of POST /responses for a payload in our form. What else is in it (reasoning, extra_body) goes along."""
    rest = {k: v for k, v in payload.items() if k not in ("model", "messages", "tools")}
    if "reasoning_effort" in rest:  # as it is called at the other interface
        rest["reasoning"] = {**(rest.get("reasoning") or {}), "effort": rest.pop("reasoning_effort")}
    tools = {"tools": [_tool(t["function"]) for t in payload["tools"]]} if payload.get("tools") else {}
    return {"model": payload["model"], "input": items(payload["messages"]), **tools, "store": False, **rest}


def _tool(fn: dict[str, Any]) -> dict[str, Any]:
    # strict would make every argument a must; when nothing is said about it, it is tried
    return {"type": "function", "name": fn["name"], "description": fn.get("description") or "",
            "parameters": {"type": "object", "properties": {}, **(fn.get("parameters") or {})}, "strict": False}


def items(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] == "tool":
            out.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": _parts(m.get("content"))})
        elif m["role"] == "assistant":
            out += _as_it_came(m) or _in_words(m)
        else:  # (the system prompt is a developer message at the beginning: `instructions` are not read from the cache)
            out.append({"role": "developer" if m["role"] == "system" else m["role"], "content": _parts(m.get("content"))})
    return out


def _parts(content: Any) -> Any:
    if not isinstance(content, list):
        return content or ""
    return [{"type": "input_image", "image_url": p["image_url"]["url"], "detail": "auto"} if p.get("type") == "image_url"
            else {"type": "input_text", "text": str(p.get("text") or "")} for p in content]


def _call(tc: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"type": "function_call", **more, "call_id": tc["id"], "name": tc["function"]["name"], "arguments": tc["function"]["arguments"]}


def _in_words(m: dict[str, Any]) -> list[dict[str, Any]]:
    """An answer without what was thought before it: one we changed, or that did not come to its end."""
    return ([{"role": "assistant", "content": m["content"]}] if m.get("content") else []) + [_call(tc) for tc in m.get("tool_calls") or []]


def _as_it_came(m: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The items the vendor gave out, in their order. None: there are none, or the message says something else by now."""
    kept, calls = m.get("items") or [], {tc["id"]: tc for tc in m.get("tool_calls") or []}
    said = "".join(words(i) for i in kept if i["type"] == "message")
    if not kept or "".join(said.split()) != "".join(str(m.get("content") or "").split()) \
            or [i.get("call_id") for i in kept if i["type"] == "function_call"] != list(calls):
        return None
    # (a call goes back as it was carried out: its name and arguments may have been mended)
    return [_call(calls[i["call_id"]], **({"id": i["id"]} if i.get("id") else {})) if i["type"] == "function_call" else i for i in kept]


def without_own(messages: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages for a Chat Completions address, which knows nothing of such items."""
    return [{k: v for k, v in m.items() if k not in OWN} if any(k in m for k in OWN) else m for m in messages]


# ---------- how hard it thinks ----------

def efforts(model: str) -> tuple[str, ...]:
    """What this model can be told. (): nothing, as far as we know."""
    m = model.lower().rsplit("/", 1)[-1]
    return next((tuple(some.split()) for names, some in _EFFORTS if m.startswith(names)), ())


def reasoning(model: str, effort: str, thinking: bool) -> dict[str, str]:
    """The field of that name, {} = left out. What it thinks is never shown; a summary of it is, when asked for."""
    some = efforts(model)
    if not some:
        return {}
    want = "none" if not thinking or effort == "off" else "low" if effort == "minimal" else effort
    if want not in some:
        want = some[0] if want == "none" else some[-1] if want in ("xhigh", "max") else ""
    return {"effort": want} if want == "none" else {**({"effort": want} if want else {}), "summary": "auto"}


# ---------- their stream -> our form ----------

def words(item: dict[str, Any]) -> str:
    """What a message says; a refusal is also meant for the user."""
    return "".join(str(p.get("text") or p.get("refusal") or "") for p in item.get("content") or [] if isinstance(p, dict))


def _to_keep(done: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What goes back of an answer's items. []: what it thought did not come sealed, and without it the rest does not hold together."""
    if any(i.get("type") == "reasoning" and not i.get("encrypted_content") for i in done):
        return []
    only = {"reasoning": ("type", "id", "summary", "encrypted_content"), "function_call": ("type", "id", "call_id")}  # (its arguments are in tool_calls)
    return [{k: v for k, v in i.items() if k in only.get(i["type"], i)} for i in done if i.get("type")]


def status(code: str) -> int:
    """The status an error told in the middle of the stream would have come with."""
    if "misalignment_policy" in code:
        return 403
    return 429 if _LIMITED.search(code) else 400 if _OURS.search(code) else 503 if "overloaded" in code else 500


def usage(u: dict[str, Any]) -> dict[str, int]:
    """Tokens as usage.py counts them: `input` is what was neither read from the cache nor written to it."""
    details = u.get("input_tokens_details") or {}
    read, write = int(details.get("cached_tokens") or 0), int(details.get("cache_write_tokens") or 0)
    return {"input": max(0, int(u.get("input_tokens") or 0) - read - write), "output": int(u.get("output_tokens") or 0),
            "cache_read": read, "cache_write": write}


def read(events: Iterable[dict[str, Any]], say: Callable[[str], None], thought: Callable[[str], None],
         writing: Callable[[str, int], None]) -> dict[str, Any]:
    """The answer out of the events: {content, reasoning, tool_calls, usage, finish, items, reasoning_tokens, error}.
    finish "" without an error: the stream ended before the answer did."""
    text: list[str] = []
    summary: list[str] = []
    calls: dict[int, dict[str, Any]] = {}  # by their place in the answer
    done: dict[int, dict[str, Any]] = {}
    spoken: list[int] = []
    thinking, star = False, ""
    out: dict[str, Any] = {"usage": {}, "finish": "", "items": [], "reasoning_tokens": 0, "error": None}

    def think(piece: str) -> None:
        """(Its headings come **like this**, and what is thought is shown as plain text.)"""
        nonlocal thinking, star
        thinking, piece = True, star + piece
        star = "*" if piece.endswith("*") and not piece.endswith("**") else ""  # the other one is still to come
        piece = piece[:len(piece) - len(star)].replace("**", "")
        if piece:
            summary.append(piece)
            thought(piece)

    def thought_out() -> None:
        nonlocal thinking
        if thinking:
            thinking = False
            thought("")

    def tell(at: int, piece: str) -> None:
        thought_out()
        if at not in spoken:
            if spoken:  # a word before the work, and then the answer
                text.append("\n\n")
                say("\n\n")
            spoken.append(at)
        text.append(piece)
        say(piece)

    def call(at: int, item: dict[str, Any]) -> dict[str, Any]:
        slot = calls.setdefault(at, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        slot["id"] = str(item.get("call_id") or slot["id"])
        for k in ("name", "arguments"):
            slot["function"][k] = str(item.get(k) or slot["function"][k])
        return slot["function"]

    def over(at: int, item: dict[str, Any]) -> None:
        """An item is whole; before that what was thought may not be sealed yet."""
        done[at] = item
        if item.get("type") == "function_call":
            thought_out()
            call(at, item)
        elif item.get("type") == "message" and at not in spoken and words(item):  # it did not come in pieces
            tell(at, words(item))
    for e in events:
        kind, at, piece = str(e.get("type") or ""), int(e.get("output_index") or 0), str(e.get("delta") or "")
        item, r = e.get("item") or {}, e.get("response") or {}
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            if piece:
                tell(at, piece)
        elif kind == "response.reasoning_summary_text.delta":
            if piece:
                think(piece)
        elif kind == "response.reasoning_summary_part.added":
            if summary:
                think("\n\n")
        elif kind == "response.output_item.added":
            if item.get("type") == "function_call":
                thought_out()
                writing(call(at, item)["name"], 0)
        elif kind == "response.function_call_arguments.delta":
            fn = call(at, {})
            fn["arguments"] += piece
            writing(fn["name"], len(fn["arguments"]))
        elif kind == "response.output_item.done":
            over(at, item)
        elif kind in ("response.completed", "response.incomplete"):
            if not done:  # told only as a whole
                for i, it in enumerate(r.get("output") or []):
                    over(i, it)
            used = r.get("usage") or {}
            out["usage"] = usage(used)
            if kind == "response.completed":
                kept = _to_keep([done[i] for i in sorted(done)])
                out.update(finish="tool_calls" if calls else "stop", items=kept,  # (what does not go back takes no room either)
                           reasoning_tokens=int((used.get("output_tokens_details") or {}).get("reasoning_tokens") or 0) if kept else 0)
            else:
                why = (r.get("incomplete_details") or {}).get("reason")
                out["finish"] = "content_filter" if why == "content_filter" else "length"
            break
        elif kind == "response.failed":
            out["error"] = r.get("error") or {}
            break
        elif kind == "error" or not kind and e.get("error"):
            out["error"] = e.get("error") or {k: v for k, v in e.items() if k != "type"}
            break
    return {**out, "content": "".join(text), "reasoning": "".join(summary), "tool_calls": [calls[k] for k in sorted(calls)]}


# ---------- what is not taken ----------

def not_taken(body: dict[str, Any], status: int, kind: str, about: str, message: str) -> str:
    """What to leave out so that this request is taken: the summary (OpenAI may want an organisation verified for it), a depth
    this model does not know, or the whole field. "": it was refused for something else."""
    asked, what = body.get("reasoning"), f"{about} {message}".lower()
    if status != 400 or not isinstance(asked, dict) or not ("reasoning" in what or "summar" in what):
        return ""
    if asked.get("summary") and "summar" in what:
        return "summary"
    if asked.get("effort") and "effort" in what:
        return f"effort {asked['effort']}"
    return "reasoning" if about.startswith("reasoning") or "unsupported" in kind else ""


def leave_out(body: dict[str, Any], told: Iterable[str]) -> dict[str, Any]:
    """The body without what this model has not taken before."""
    asked = body.get("reasoning")
    if not isinstance(asked, dict) or not told:
        return body
    asked = {} if "reasoning" in told else {k: v for k, v in asked.items() if k not in told and f"{k} {v}" not in told}
    return {k: asked if k == "reasoning" else v for k, v in body.items() if k != "reasoning" or asked}
