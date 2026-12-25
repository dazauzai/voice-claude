"""A small server of our own that answers POST /v1/responses the way OpenAI's pages describe it (native_responses.py names
them), and takes a request in no other way: a mistake in what we send comes back as the 400 it would be there.

Written after those pages, not after our code; nothing here has been compared with the real service."""
from __future__ import annotations

import base64
import http.server
import itertools
import json
import os
import re
import threading
from typing import Any, Callable, Iterator

FIELDS = {"background", "include", "input", "instructions", "max_output_tokens", "max_tool_calls", "metadata", "model", "parallel_tool_calls",
          "previous_response_id", "prompt_cache_key", "prompt_cache_options", "reasoning", "safety_identifier", "service_tier", "store", "stream",
          "stream_options", "temperature", "text", "tool_choice", "tools", "top_logprobs", "top_p", "truncation"}
EFFORTS = {"gpt-6.1-sol": "low medium high xhigh max", "gpt-6-astra": "low medium high xhigh max", "gpt-6-luna": "none low medium high xhigh max",
           "gpt-5.4": "none low medium high xhigh", "gpt-4.1": ""}
Step = Callable[["Server", Any, dict], None]


# ---------- what an answer is made of ----------

def think(*summary: str, tokens: int = 40) -> dict:
    return {"type": "reasoning", "summary": summary, "tokens": tokens}


def say(text: str, phase: str = "") -> dict:
    return {"type": "message", "text": text, "phase": phase}


def refuse(text: str) -> dict:
    return {"type": "message", "refusal": text}


def call(name: str, _id: str, _raw: str = "", **args: Any) -> dict:
    return {"type": "function_call", "name": name, "call_id": _id, "arguments": _raw or json.dumps(args, ensure_ascii=False)}


def answer(*parts: dict, why: str = "", error: dict | None = None, tokens: tuple[int, int, int] = (100, 60, 30), seal: str = "") -> Step:
    """tokens: read, of them out of the cache, and written into it. why: it is not whole. error: it failed."""
    return lambda server, h, body: server.stream(h, server.events(parts, body, why, error, tokens, seal))


def refusal(status: int, code: str = "", message: str = "no", param: str | None = None, type: str = "invalid_request_error", **headers: str) -> Step:
    def step(server: "Server", h: Any, body: dict) -> None:
        server.refuse(h, status, {"message": message, "type": type, "param": param, "code": code or None}, headers)
    return step


class Server:
    def __init__(self, *script: Step, bite: int = 0):
        self.script, self.bite = list(script), bite  # bytes sent at a time, 0 = event by event
        self.asked: list[dict] = []  # every request, also the ones refused
        self.wrong: list[str] = []  # what was wrong with them
        self.keys: list[str] = []
        self.paths: list[str] = []
        self.given: dict[str, tuple[dict, dict | None]] = {}  # item id -> it as it was given out, what was thought before it
        self.count = itertools.count(1)
        me = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.asked.append(body)
                me.keys.append(self.headers.get("Authorization") or "")
                me.paths.append(self.path)
                mistake = me.mistake(body) if self.path.endswith("/responses") else None
                if mistake:
                    me.wrong.append(mistake[1])
                    me.refuse(self, 400, {"message": mistake[1], "type": "invalid_request_error", "param": mistake[2], "code": mistake[0]})
                else:
                    me.script.pop(0)(me, self, body)

            def log_message(self, *a):
                pass
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.http.handle_error = lambda *a: None  # (somebody hung up)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.http.server_port}/v1"

    @property
    def url(self) -> str:
        return self.base + "/responses"

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()

    # ---------- what it takes ----------

    def mistake(self, body: dict) -> tuple[str, str, str] | None:
        """(code, message, param) of the first thing that is wrong."""
        for k in body:
            if k not in FIELDS:
                return "unknown_parameter", f"Unknown parameter: '{k}'.", k
        if body.get("stream") is not True or body.get("store") is not False:
            return "", "this server only streams, and stores nothing", "store"
        for i, t in enumerate(body.get("tools") or []):
            if t.get("type") != "function" or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", t.get("name") or ""):
                return "missing_required_parameter", f"Missing required parameter: 'tools[{i}].name'.", f"tools[{i}].name"
            if t.get("strict") is not False and set(t["parameters"].get("properties") or {}) != set(t["parameters"].get("required") or []):
                return "invalid_function_parameters", f"Invalid schema for function '{t['name']}': 'required' has to name every property.", f"tools[{i}].parameters"
        about, levels = body.get("reasoning"), EFFORTS.get(body["model"], "low medium high").split()
        if about is not None and not levels:
            return "unsupported_parameter", "Unsupported parameter: 'reasoning.effort' is not supported with this model.", "reasoning.effort"
        if about and about.get("effort", levels[0]) not in levels:
            return "unsupported_value", f"Unsupported value: '{about['effort']}' is not supported with the '{body['model']}' model.", "reasoning.effort"
        return self._input(body["input"])

    def _input(self, items: list[dict]) -> tuple[str, str, str] | None:
        open_calls: list[str] = []
        for i, it in enumerate(items):
            where, kind = f"input[{i}]", it.get("type", "message")
            if kind == "message" and it.get("role") != "assistant" and open_calls:
                break  # (an answer goes back whole, in its order, and the results come after it)
            if kind == "message":
                if it.get("role") not in ("user", "assistant", "system", "developer") or not it.get("content"):
                    return "invalid_value", f"Invalid value at {where}.", where
                kinds = {p.get("type") for p in it["content"]} if isinstance(it["content"], list) else set()
                if not kinds <= ({"output_text", "refusal"} if it["role"] == "assistant" else {"input_text", "input_image", "input_file"}):
                    return "invalid_value", f"Invalid value: {sorted(kinds)} at {where}.content.", f"{where}.content"
            elif kind == "function_call":
                try:
                    json.loads(it["arguments"])
                except ValueError:
                    return "invalid_value", f"{where}.arguments is not JSON", f"{where}.arguments"
                open_calls.append(it["call_id"])
            elif kind == "function_call_output":
                if it["call_id"] not in open_calls:
                    return "", f"No tool call found for function call output with call_id {it['call_id']}.", "input"
                open_calls.remove(it["call_id"])
            elif kind != "reasoning":
                return "invalid_value", f"Invalid value: '{kind}'.", f"{where}.type"
            if it.get("id") or kind == "reasoning":
                known, before = self.given.get(it.get("id"), (None, None))
                if kind == "reasoning" and (known is None or it != {k: known[k] for k in ("type", "id", "summary", "encrypted_content")}):
                    return "invalid_encrypted_content", f"The encrypted content for item {it.get('id')} could not be verified.", f"{where}.encrypted_content"
                if known is None or kind == "message" and it != known:
                    return "", f"Item {it['id']} is not as it was given out.", where
                if before and (i == 0 or items[i - 1].get("id") != before["id"]):
                    return "", f"Item {it['id']} came without the reasoning item {before['id']} before it.", where
        return ("", f"No tool output found for function call {open_calls[0]}.", "input") if open_calls else None

    # ---------- what it says ----------

    def refuse(self, h: Any, status: int, error: dict, headers: dict | None = None) -> None:
        body = json.dumps({"error": error}).encode()
        h.send_response(status)
        for k, v in {"Content-Type": "application/json", "Content-Length": str(len(body)), **(headers or {})}.items():
            h.send_header(k.replace("_", "-"), v)
        h.end_headers()
        h.wfile.write(body)

    def begin(self, h: Any, length: int = 0) -> None:
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        if length:
            h.send_header("Content-Length", str(length))
        h.end_headers()

    @staticmethod
    def raw(e: dict) -> bytes:
        return f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n".encode()

    def stream(self, h: Any, events: Iterator[dict], most: int = 10 ** 9) -> None:
        """most: so many events, and then the connection goes."""
        self.begin(h, length=10 ** 6 if most < 10 ** 9 else 0)
        sent = [self.raw(e) for e in itertools.islice(events, most)]
        for piece in sent if not self.bite else [b"".join(sent)[i:i + self.bite] for i in range(0, len(b"".join(sent)), self.bite)]:
            h.wfile.write(piece)
            h.wfile.flush()

    def events(self, parts: tuple[dict, ...], body: dict, why: str = "", error: dict | None = None, tokens: tuple[int, int, int] = (100, 60, 30),
               seal: str = "") -> Iterator[dict]:
        n = itertools.count()

        def e(kind: str, **d: Any) -> dict:
            return {"type": kind, **d, "sequence_number": next(n)}
        r = {"id": f"resp_{next(self.count)}", "object": "response", "created_at": 1782700000, "status": "in_progress", "error": None, "incomplete_details": None,
             "model": body["model"], "output": [], "store": False, "usage": None}
        yield e("response.created", response=r)
        yield e("response.in_progress", response=r)
        out: list[dict] = []
        for at, p in enumerate(parts):
            here = {"output_index": at}
            if p["type"] == "reasoning":
                item = {"id": f"rs_{next(self.count)}", "type": "reasoning", "summary": []}
                yield e("response.output_item.added", **here, item={**item, "encrypted_content": "gAAAA-not-whole-yet"})
                for k, s in enumerate(p["summary"] if (body.get("reasoning") or {}).get("summary") else ()):
                    part = {"item_id": item["id"], **here, "summary_index": k}
                    yield e("response.reasoning_summary_part.added", **part, part={"type": "summary_text", "text": ""})
                    for x in range(0, len(s), 3):
                        yield e("response.reasoning_summary_text.delta", **part, delta=s[x:x + 3])
                    yield e("response.reasoning_summary_text.done", **part, text=s)
                    yield e("response.reasoning_summary_part.done", **part, part={"type": "summary_text", "text": s})
                    item["summary"].append({"type": "summary_text", "text": s})
                item["encrypted_content"] = "gAAAA" + seal + base64.urlsafe_b64encode(os.urandom(60)).decode()
            elif p["type"] == "function_call":
                item = {"id": f"fc_{next(self.count)}", "type": "function_call", "call_id": p["call_id"], "name": p["name"], "arguments": ""}
                yield e("response.output_item.added", **here, item={**item, "status": "in_progress"})
                for x in range(0, len(p["arguments"]), 5):
                    yield e("response.function_call_arguments.delta", item_id=item["id"], **here, delta=p["arguments"][x:x + 5])
                item.update(arguments=p["arguments"], status="completed")
                yield e("response.function_call_arguments.done", item_id=item["id"], **here, arguments=p["arguments"])
            else:
                item = {"id": f"msg_{next(self.count)}", "type": "message", "role": "assistant", **({"phase": p["phase"]} if p.get("phase") else {})}
                yield e("response.output_item.added", **here, item={**item, "status": "in_progress", "content": []})
                kind, key = ("refusal", "refusal") if "refusal" in p else ("output_text", "text")
                part = {"item_id": item["id"], **here, "content_index": 0}
                whole = {"type": kind, key: p[key], **({"annotations": [], "logprobs": []} if key == "text" else {})}
                yield e("response.content_part.added", **part, part={**whole, key: ""})
                for x in range(0, len(p[key]), 2):
                    yield e(f"response.{kind}.delta", **part, delta=p[key][x:x + 2], **({"logprobs": []} if key == "text" else {}))
                yield e(f"response.{kind}.done", **part, **{key: p[key]})
                yield e("response.content_part.done", **part, part=whole)
                item.update(status="completed", content=[whole])
            if not (why and at == len(parts) - 1):  # (the last one of an answer that is cut off is never done)
                before = out[-1] if out and out[-1]["type"] == "reasoning" else None
                self.given[item["id"]] = (json.loads(json.dumps(item)), before)
                out.append(item)
                yield e("response.output_item.done", **here, item=item)
        if error is not None:
            yield e("response.failed", response={**r, "status": "failed", "error": error})
            return
        thought = sum(p.get("tokens", 0) for p in parts)
        r.update(output=out, status="incomplete" if why else "completed", incomplete_details={"reason": why} if why else None, usage={
            "input_tokens": tokens[0], "input_tokens_details": {"cached_tokens": tokens[1], "cache_write_tokens": tokens[2]},
            "output_tokens": thought + 7, "output_tokens_details": {"reasoning_tokens": thought}, "total_tokens": tokens[0] + thought + 7})
        yield e("response.incomplete" if why else "response.completed", response=r)
