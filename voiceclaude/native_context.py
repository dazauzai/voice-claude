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
from pathlib import Path
from typing import Any, Callable, Iterable

from . import files, native_responses, session_store

log = logging.getLogger(__name__)

LIMIT = 200_000  # tokens: all three vendors take 256K or more; a longer one answers slower, costs more and forgets more
KEEP = 40_000  # of these the latest stay word for word next to a summary
IMAGE_TOKENS = 1_100
PICTURES, LATEST_PICTURES = 12, 4  # with more than 12 every question carries megabytes: then only the latest 4 stay
TRIM_TO = 0.6  # without a summary it is cut to this share, so the cache is broken rarely and not on every turn
STOPPED = "（被用户打断了，没有执行）"
WENT_AWAY = "（程序中途关掉了，不知道有没有执行完，要紧的先看一眼）"
_SEALED = re.compile(r'("encrypted_content": "[^"\\]*")')


def tokens(text: str) -> int:
    """About how many: DeepSeek's rule of thumb, 0.3 for a Latin letter and 0.6 for a Chinese character."""
    plain = len(text.encode("ascii", "ignore"))
    return int(plain * 0.3 + (len(text) - plain) * 0.6)


def weight(m: dict) -> int:
    c = m.get("content")
    n = sum(IMAGE_TOKENS if part.get("type") == "image_url" else tokens(str(part.get("text") or "")) for part in c) \
        if isinstance(c, list) else tokens(c or "")
    return 8 + n + tokens(m.get("reasoning_content") or "") + int(m.get("reasoning_tokens") or 0) \
        + sum(tokens(tc["function"]["arguments"]) + 20 for tc in m.get("tool_calls") or [])


def thought(reasoning: str, res: dict | None = None) -> dict[str, Any]:
    """The thinking goes back with its message: DeepSeek and Kimi want it there while tools are in use. OpenAI's comes sealed,
    among the items the answer `res` was made of; those go back then (native_responses.py)."""
    own = {k: res[k] for k in native_responses.OWN if res.get(k)} if res else {}
    return own or ({"reasoning_content": reasoning} if reasoning else {})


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
        """(In what is sealed a few letters may look like a key: changed it could not be opened any more.)"""
        parts = _SEALED.split(json.dumps({"t": turn, "m": m}, ensure_ascii=False))
        return "".join(p if k % 2 else session_store.hide_keys(p) for k, p in enumerate(parts)) + "\n"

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
            for i in range(len(self.items) - 1, -1, -1) if not self._closed else ():
                turn, m = self.items[i]
                if not m.get("tool_calls"):
                    continue
                end = i + 1
                while end < len(self.items) and self.items[end][1].get("role") == "tool":
                    end += 1
                have = {r.get("tool_call_id") for _, r in self.items[i + 1:end]}
                left = [(turn, {"role": "tool", "tool_call_id": tc["id"], "content": why}) for tc in m["tool_calls"] if tc["id"] not in have]
                if left and end < len(self.items):  # a picture that one of them gave stands behind them already
                    self.items[end:end] = left
                    self.save()
                else:
                    for t, r in left:
                        self.add(t, r)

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

    def withdraw(self, instead: str, picture: bool = False) -> Callable[[], None] | None:
        """The vendor does not take what is in here now, and it took all that it answered: so the results it has not
        answered yet give way to `instead`, or, before a new sentence of the user's, its last answer does. (picture: only
        the pictures among them, or else the older ones, which another model took.) Returns how to put that back, for when
        it was not to blame; None: there is nothing but the user's own words."""
        with self._lock:
            i, before = self._last_answer(), list(self.items)
            shown = [k for k, (_, m) in enumerate(before) if isinstance(m.get("content"), list)]
            results = [k for k in range(i + 1, len(before)) if k in shown or not picture and before[k][1].get("role") == "tool"]
            for k in results or (shown if picture else [i] if i >= 0 and before[i][1].get("content") else []):
                turn, m = self.items[k]
                self.items[k] = (turn, {**{x: y for x, y in m.items() if x not in ("reasoning_content", *native_responses.OWN)}, "content": instead})
            if self.items == before:
                return None
            self.save()

            def back() -> None:
                with self._lock:
                    if not results or before[results[0]][0] != before[-1][0]:  # (or results of the turn before, which stay)
                        self.items = before
                        self.save()
            return back

    def forget_sealed(self) -> None:
        """The vendor cannot open what it had sealed (it was for another account, say): the answers stay, in their words."""
        with self._lock:
            self.items = list(zip(self.turns, native_responses.without_own(self.messages)))
            self.save()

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
                short = [(g[0][0], {"role": "assistant", "content": said[-1] if said else "（做了几步，细节省略了）"})]
                if g[0][1].get("role") == "user":  # (the summary before it may tell of what was asked: then it begins with a step)
                    short.insert(0, g[0])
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
