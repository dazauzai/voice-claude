"""What the native engine's model has been given of a conversation, word for word: the user's sentences, the answers with
their thinking and tool calls, the results. In memory and, a line for each, in sessions/<line>.context.jsonl: a chat that
was put away, or a program that went away in the middle of a turn, goes on with everything the model knew.
(session_store.py keeps the record, for the user; this is the model's.)

A vendor's cache holds only what begins exactly as before, and costs a small part of the price. So nothing in here is
changed, only added to, until it grows too long: then its older part becomes a summary (engine_native.py asks for it).
"""
from __future__ import annotations

import itertools
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

from . import files, session_store

log = logging.getLogger(__name__)

LIMIT = 200_000  # tokens: upper cap for native auto-summary (larger contexts answer slower, cost more and forget more)
KEEP = 40_000  # of these the latest stay word for word next to a summary
ACP_WARN_TOKENS = 180_000  # Antigravity (1M window): warn user before long-stream latency/TLS errors climb
ACP_AUTO_TOKENS = 220_000  # Antigravity default auto-compact threshold (when auto_compact is enabled)
IMAGE_TOKENS = 1_100
PICTURES, LATEST_PICTURES = 12, 4  # with more than 12 every question carries megabytes: then only the latest 4 stay
TRIM_TO = 0.6  # without a summary it is cut to this share, so the cache is broken rarely and not on every turn
STOPPED = "（被用户打断了，没有执行）"
WENT_AWAY = "（程序中途关掉了，不知道有没有执行完，要紧的先看一眼）"


def context_window(provider: str, model: str = "", cfg=None) -> int:
    """Best-known context window (in tokens) for a provider/model, overridable via [providers.<id>] context_window."""
    pid = str(provider or "").strip().lower()
    m = str(model or "").strip().lower()
    over = (getattr(cfg, "providers", None) or {}).get(pid, {}) if cfg is not None else {}
    if over.get("context_window"):
        try:
            v = int(over["context_window"])
            if v >= 4_096:
                return v
        except (TypeError, ValueError):
            pass
    if "[1m]" in m or "1m" in re.findall(r"(?:^|[-_\[\s])1m(?:$|[-_\]\s])", m):
        return 1_000_000
    if pid in ("antigravity", "gemini") or m.startswith("gemini"):
        return 1_000_000
    if pid == "deepseek" or m.startswith("deepseek"):
        return 256_000 if "256k" in m else 128_000
    if pid == "kimi" or m.startswith("kimi") or "moonshot" in m:
        return 256_000
    if pid == "claude" or m.startswith("claude") or m in ("opus", "sonnet", "haiku"):
        return 200_000
    if pid in ("openai", "codex") or m.startswith(("gpt-", "o1", "o3", "o4")):
        if m.startswith(("gpt-4o", "gpt-4-")):
            return 128_000
        if m.startswith(("o1", "o3", "o4")):
            return 200_000
        return 400_000
    return 200_000


def auto_compact_limit(provider: str, model: str = "", cfg=None, window: int = 0) -> int:
    """Auto-summary trigger threshold for the native engine: 80% of the model's real window, capped at LIMIT."""
    w = int(window or 0) or context_window(provider, model, cfg)
    return min(max(32_000, int(w * 0.80)), LIMIT)


def format_tokens(n: int) -> str:
    """Compact human-readable token count: 850, 4.2K, 227K, 1M."""
    v = max(0, int(n or 0))
    if v >= 1_000_000:
        s = f"{v / 1_000_000:.2f}".rstrip("0").rstrip(".")
        return f"{s}M"
    if v >= 100_000:
        return f"{round(v / 1_000)}K"
    if v >= 1_000:
        s = f"{v / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{s}K"
    return str(v)


def context_payload(used: int, limit: int, *, estimated: bool = False, warn_at: int = 0, auto_at: int = 0,
                    auto_on: bool = False, compacted: int = 0, source: str = "", engine: str = "") -> dict:
    """Normalized context occupancy snapshot shared by all engines and sent to the UI."""
    u = max(0, int(used or 0))
    lim = max(1, int(limit or 200_000))
    pct = round(min(100.0, u * 100.0 / lim), 1)
    if pct >= 85.0 or (auto_at > 0 and u >= auto_at):
        level = "high"
    elif pct >= 70.0 or (warn_at > 0 and u >= warn_at):
        level = "warn"
    else:
        level = "ok"
    return {
        "used": u,
        "limit": lim,
        "percent": pct,
        "level": level,
        "estimated": bool(estimated),
        "warn_at": max(0, int(warn_at or 0)),
        "auto_at": max(0, int(auto_at or 0)),
        "auto_on": bool(auto_on),
        "compacted": max(0, int(compacted or 0)),
        "source": str(source or ""),
        "engine": str(engine or ""),
        "updated_at": time.time(),
    }


def tokens(text: str) -> int:
    """About how many: DeepSeek's rule of thumb, 0.3 for a Latin letter and 0.6 for a Chinese character."""
    plain = len(text.encode("ascii", "ignore"))
    return int(plain * 0.3 + (len(text) - plain) * 0.6)


def weight(m: dict) -> int:
    c = m.get("content")
    n = sum(IMAGE_TOKENS if part.get("type") == "image_url" else tokens(str(part.get("text") or "")) for part in c) \
        if isinstance(c, list) else tokens(c or "")
    return 8 + n + tokens(m.get("reasoning_content") or "") + sum(tokens(tc["function"]["arguments"]) + 20 for tc in m.get("tool_calls") or [])


def thought(reasoning: str) -> dict[str, str]:
    """The thinking goes back with its message: DeepSeek and Kimi want it there while tools are in use."""
    return {"reasoning_content": reasoning} if reasoning else {}


class Context:
    """The messages, each with the turn it belongs to ("" = the summary)."""

    def __init__(self, path: Path | None = None, vendor: str = "", items: Iterable[tuple[str, dict]] = (), summed: str = ""):
        self.path, self.vendor = path, vendor
        self.items: list[tuple[str, dict]] = list(items)
        self.summed = summed  # the last turn the summary tells of
        self._lock = threading.RLock()
        self._closed = False
        self._whole = False  # the file holds all of it: a new message is added to its end

    @property
    def messages(self) -> list[dict]:
        return [m for _, m in self.items]

    @property
    def turns(self) -> list[str]:
        return [t for t, _ in self.items]

    def size(self) -> int:
        return sum(weight(m) for _, m in self.items)

    # ---------- on disk ----------

    @classmethod
    def load(cls, path: Path, vendor: str) -> "Context | None":
        """The one that was kept. None: there is none, or it is another vendor's (tool calls and thinking are its own)."""
        try:
            head, *lines = path.read_bytes().split(b"\n")
        except OSError:
            return None
        try:
            head = json.loads(head)
            if head.get("vendor") != vendor:
                return None
            ctx = cls(path, vendor, summed=str(head.get("summed") or ""))
        except (ValueError, AttributeError):
            return None
        whole = lines[-1:] == [b""]
        for line in lines[:-1] if whole else lines:
            try:
                d = json.loads(line)
                if not isinstance(d["m"]["role"], str):
                    raise ValueError
            except (ValueError, KeyError, TypeError):  # the power went while it was written: what comes after makes no sense
                whole = False
                break
            ctx.items.append((str(d.get("t") or ""), d["m"]))
        ctx._whole = whole
        ctx.settle(WENT_AWAY)
        return ctx

    @staticmethod
    def _line(turn: str, m: dict) -> str:
        return session_store.hide_keys(json.dumps({"t": turn, "m": m}, ensure_ascii=False)) + "\n"

    def save(self) -> None:
        """All of it anew."""
        with self._lock:
            if self.path is None or self._closed:
                return
            head = json.dumps({"vendor": self.vendor, "summed": self.summed}, ensure_ascii=False) + "\n"
            try:
                files.write(self.path, (head + "".join(self._line(t, m) for t, m in self.items)).encode("utf-8", "replace"))
                self._whole = True
            except OSError as e:  # the conversation goes on; the next message tries again
                log.warning("could not keep %s (%s)", self.path.name, e)
                self._whole = False

    def add(self, turn: str, m: dict) -> None:
        with self._lock:
            if self._closed:
                return  # said by a turn that was given up
            self.items.append((turn, m))
            if self.path is None:
                return
            if not self._whole:
                self.save()
                return
            try:
                with open(self.path, "ab") as f:
                    f.write(self._line(turn, m).encode("utf-8", "replace"))
            except OSError as e:
                log.warning("could not add to %s (%s)", self.path.name, e)
                self._whole = False

    def close(self) -> None:
        with self._lock:
            self._closed = True

    def again(self) -> "Context":
        """The same, for a session that starts anew; what a turn of this one still says goes nowhere."""
        with self._lock:
            self.close()
            ctx = Context(self.path, self.vendor, self.items, self.summed)
            ctx._whole = self._whole
        ctx.settle(STOPPED)
        return ctx

    # ---------- in shape ----------

    def settle(self, why: str) -> None:
        """Every tool call has a result (a turn that was stopped left some without): the vendors refuse it otherwise."""
        with self._lock:
            i = len(self.items)
            while i and self.items[i - 1][1].get("role") == "tool":
                i -= 1
            if not i:
                return
            turn, m = self.items[i - 1]
            have = {r.get("tool_call_id") for _, r in self.items[i:]}
            for tc in m.get("tool_calls") or []:
                if tc["id"] not in have:
                    self.add(turn, {"role": "tool", "tool_call_id": tc["id"], "content": why})

    def _last_answer(self) -> int:
        """Everything before it the vendor has taken: it answered that. -1: there is none."""
        return next((i for i in range(len(self.items) - 1, -1, -1) if self.items[i][1].get("role") == "assistant"), -1)

    def cut(self, turns: Iterable[str]) -> bool:
        """These turns, and what came after them, were taken back."""
        with self._lock:
            gone = set(turns)
            i = next((i for i, (t, _) in enumerate(self.items) if t and t in gone), None)
            if i is None:
                return False
            del self.items[i:]
            self.save()
            return True

    def withdraw(self, instead: str) -> Callable[[], None] | None:
        """The vendor does not take what is in here now, and it took all that it answered: so the results it has not
        answered yet give way to `instead`, or, before a new sentence of the user's, its last answer does. Returns how to
        put that answer back, for when it was not to blame; None: there is nothing but the user's own words."""
        with self._lock:
            i, before = self._last_answer(), list(self.items)
            results = [k for k in range(i + 1, len(self.items)) if self.items[k][1].get("role") == "tool" or isinstance(self.items[k][1].get("content"), list)]
            for k in results or ([i] if i >= 0 and self.items[i][1].get("content") else []):
                turn, m = self.items[k]
                self.items[k] = (turn, {**{x: y for x, y in m.items() if x != "reasoning_content"}, "content": instead})
            if self.items == before:
                return None
            self.save()

            def back() -> None:
                with self._lock:
                    if not results or before[results[0]][0] != before[-1][0]:  # (or results of the turn before, which stay)
                        self.items = before
                        self.save()
            return back

    def refuse(self, turn: str) -> bool:
        """What the vendor has not taken leaves, or it would refuse every later sentence too: the turn's latest calls and
        their results, or the user's sentence. True: nothing of the turn is left."""
        with self._lock:
            i = self._last_answer()
            if i < 0 or self.items[i][0] != turn:
                self.cut([turn])
                return True
            del self.items[i:]
            self.save()
            return False

    def pictures(self) -> int:
        return sum(1 for _, m in self.items if isinstance(m.get("content"), list) for part in m["content"] if part.get("type") == "image_url")

    def blind(self, keep: int = 0) -> None:
        """Pictures out, all but the last `keep`; what was seen in them is in the answers after them."""
        with self._lock:
            left, changed = keep, False
            for k in range(len(self.items) - 1, -1, -1):
                turn, m = self.items[k]
                if not isinstance(m.get("content"), list):
                    continue
                n = sum(1 for part in m["content"] if part.get("type") == "image_url")
                if n and left <= 0:
                    words = "".join(str(part.get("text") or "") for part in m["content"])
                    self.items[k] = (turn, {**m, "content": words + "（图已省略；当时看到了图，看到的写在后面的回答里）"})
                    changed = True
                left -= n
            if changed:
                self.save()

    # ---------- too long ----------

    def seam(self, keep: int = KEEP) -> int:
        """Where the part begins that stays word for word: the latest `keep` tokens, from a sentence of the user's or an
        answer on, never between a call and its result. 0: nothing can go."""
        with self._lock:
            clean = [i for i, (_, m) in enumerate(self.items)
                     if m.get("role") == "assistant" or m.get("role") == "user" and not isinstance(m.get("content"), list)]
            size, best = 0, 0
            for i in range(len(self.items) - 1, 0, -1):
                size += weight(self.items[i][1])
                if size > keep and best:
                    break
                if i in clean:
                    best = i
            return best if any(t for t, _ in self.items[:best]) else 0  # a summary alone is not summed up again

    def replace_before(self, seam: int, summary: str) -> None:
        with self._lock:
            self.summed = next((t for t, _ in reversed(self.items[:seam]) if t), self.summed)
            self.items[:seam] = [("", {"role": "user", "content": summary})]
            self.save()

    def trim(self, limit: int = LIMIT) -> bool:
        """Shorter without a summary: earlier turns are cut to what was asked and answered, then left out, the oldest first;
        the turn at work keeps everything but the bulk of its older results. True when something was cut."""
        with self._lock:
            if self.size() <= limit:
                return False
            target = int(limit * TRIM_TO)
            self.blind(keep=2)
            *old, current = [list(g) for _, g in itertools.groupby(self.items, key=lambda x: x[0])]
            summary = old.pop(0) if old and not old[0][0][0] else []
            size = self.size()

            def heavy(some: list[tuple[str, dict]]) -> int:
                return sum(weight(m) for _, m in some)
            for k, g in enumerate(old):
                if size <= target:
                    break
                said = [m["content"] for _, m in g if m.get("role") == "assistant" and m.get("content")]
                short = [g[0], (g[0][0], {"role": "assistant", "content": said[-1] if said else "（做了几步，细节省略了）"})]
                if len(g) > 1:
                    size -= heavy(g) - heavy(short)
                    old[k] = short
            while size > target and old:
                size -= heavy(old.pop(0))
            results = [m for _, m in current if m.get("role") == "tool" and isinstance(m.get("content"), str)]
            for m in results[:-4]:
                if size <= target:
                    break
                if len(m["content"]) > 600:
                    size -= weight(m)
                    m["content"] = m["content"][:460] + "\n…（早先的结果，已省略；要用就再看一次）"
                    size += weight(m)
            self.items = summary + [x for g in old for x in g] + current
            self.save()
            return True
