"""One line's conversation on disk, the same whichever engine answers: the turns, every tool call with its output, and
every file change with what the file was before.

~/.voice-claude/sessions/<line_id>.json holds the turns; <line_id>.files/ holds file contents by their hash (the bytes,
so a GBK or CRLF file comes back exactly). That is what the window shows, what a new engine is told when a line
switches models, and what a rollback puts back. A rollback never touches a file somebody changed since.
<line_id>.context.jsonl beside it is the native engine's (native_context.py), and goes when the conversation goes.
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import attachments, files, moves, paths, recycle, shortcuts, text as textmod, todos, undo
from .undo import MAX_SNAPSHOT_BYTES, snapshot

log = logging.getLogger(__name__)

MAX_DIFF_BYTES = 512 * 1024  # a diff of a larger file is not worked out
MAX_TOOL_OUTPUT_CHARS = 8000
MAX_TOOL_INPUT_CHARS = 8000
MAX_THOUGHT_CHARS = 8000
MAX_STORED_TURNS = 120
SAVE_EVERY = 2.0  # seconds: tool calls in quick succession are written together
PAID_IN_YUAN = ("deepseek", "kimi")  # whose answers have a price (money.py)
UNTITLED = "新对话"
# what looks like a key in a tool's arguments or output is not kept
_KEYS = re.compile(r"\b(sk-(?:ant-|proj-)?|ghp_|gho_|github_pat_|xox[abp]-|AKIA|AIza)[A-Za-z0-9_\-]{12,}", re.ASCII)  # (是sk-…, too)


def title_from(said: str) -> str:
    """What a conversation without a name of its own goes by: its first sentence (or the files you gave it; or the name of
    the 常用语 that it is)."""
    words, given = attachments.split(said)
    kept = shortcuts.name_of(words) if words.strip() else ""
    if kept:
        return kept
    first = " ".join((words.strip().splitlines() or [""])[0].split()) or "、".join(Path(f).name for f in given)
    return first[:28] + ("…" if len(first) > 28 else "")


def sessions_dir() -> Path:
    d = paths.HOME_DIR / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_file(line_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (line_id or "default"))
    return sessions_dir() / f"{safe}.json"


def hide_keys(text: str) -> str:
    return _KEYS.sub(lambda m: m.group(1) + "…", text)


def both_ends(text: str, limit: int, where: str = "") -> str:
    """A long output shortened in the middle: how it began, and how it ended (errors stand there)."""
    if len(text) <= limit:
        return text
    head, tail = text[:limit * 2 // 5], text[-(limit * 3 // 5):]
    return f"{head}\n…（中间省略 {len(text) - len(head) - len(tail)} 字{'；' + where if where else ''}）…\n{tail}"


def _tidy(value: Any, limit: int = MAX_TOOL_INPUT_CHARS) -> Any:
    """A tool's arguments as they are kept: no keys, no whole files."""
    if isinstance(value, str):
        value = hide_keys(value)
        return value if len(value) <= limit else value[:limit] + "\n…（已截断）"
    if isinstance(value, dict):
        return {str(k): _tidy(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_tidy(v, limit) for v in value]
    return value


def _as_bytes(content: str | bytes | None) -> bytes | None:
    return content.encode("utf-8") if isinstance(content, str) else content


def _as_text(raw: bytes | None) -> str | None:
    """For the diff: None when it is not text. A Word, Excel or PowerPoint file as the words in it."""
    if raw is None:
        return None
    from . import documents, native_files  # (they import paths and access; only needed here)
    doc = documents.as_text(raw)
    if doc is not None or len(raw) > MAX_DIFF_BYTES:
        return doc if doc is None or len(doc) <= MAX_DIFF_BYTES else None
    try:
        return native_files.decode(raw).text.replace("\r\n", "\n")
    except native_files.NotText:
        return None


def make_unified_diff(path: str, before: str | None, after: str | None, max_lines: int = 200) -> str:
    """A readable unified diff between two versions of a file; None = the file was not there."""
    name = Path(path).name

    def lines(text: str | None) -> list[str]:
        out = (text or "").splitlines(keepends=True)
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        return out
    diff = list(difflib.unified_diff(lines(before), lines(after), fromfile="/dev/null" if before is None else f"a/{name}",
                                     tofile="/dev/null" if after is None else f"b/{name}", n=3))
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"…（还有 {len(diff) - max_lines} 行）\n"]
    return "".join(diff)


def kept_apart(raw: bytes, here: set[str]) -> list[dict[str, Any]]:
    """The turns in an .earlier.jsonl, oldest first, without those that are still `here`."""
    out: dict[str, dict] = {}
    for line in raw.split(b"\n"):  # not splitlines() of the text: a page's U+2028 stands in it as it is
        try:
            t = json.loads(line)
        except ValueError:
            continue
        if isinstance(t, dict) and t.get("id") and t["id"] not in here:
            out[t["id"]] = t
    return list(out.values())


class _Either:
    """Set as soon as one of these events is."""

    def __init__(self, *events: threading.Event):
        self.events = events

    def is_set(self) -> bool:
        return any(e.is_set() for e in self.events)

    def wait(self, timeout: float) -> bool:
        return self.events[0].wait(timeout) or self.is_set()


def standing(turn: dict[str, Any], what: str = "") -> list[dict[str, Any]]:
    """What this turn did to files and what has not been put back. what: "deleted": only what is in the recycle bin."""
    return [d for d in turn.get("diffs") or [] if not d.get("undone", turn.get("rolled_back")) and _is(d, what)]


def _is(d: dict[str, Any], what: str) -> bool:
    return bool(d.get("deleted")) if what == "deleted" else d["action"] == "move" if what == "moves" else True


def _followed(d: dict[str, Any], later: list[Callable[[str], str]]) -> dict[str, Any]:
    """A change of a file, with where the file is after the lists that came later and stay; in the bin it is not touched. Of what was
    deleted, where the folders are by now that it comes back to."""
    def now(p: str) -> str:
        was = p
        for one in later:
            p = one(p)
        return was if moves.there(was) and not moves.there(p) else p  # that list did not come so far, or somebody has put it back
    if d["action"] == "move":
        return {**d, "now": now} if d.get("deleted") and later else d
    p = now(d["path"])
    return {**d, "in_bin": True} if recycle.inside(p) else {**d, "path": p}


class SessionStore:
    """The record of one line. Safe to use from several threads."""

    def __init__(self, line_id: str, path: Path | None = None):
        self.line_id = line_id
        self.path = path or session_file(line_id)
        self.lock = threading.RLock()
        self.undoing = threading.RLock()  # files are moved, or changes taken back: one at a time
        self.halt = threading.Event()  # ends that between two files
        self.moving = ""  # "moves" or "deleted" while a list of files is carried out
        self.noting = threading.Lock()  # the note of a piece of work is worked out: one at a time
        self.on_moved: Callable[[Callable[[str], str]], None] = lambda now: None  # files went elsewhere, or home again: where one is by now
        self._written = 0.0
        self._dirty = False
        self._hands_off = False  # deleted, or there but not readable: not written (again)
        self._heard: dict[str, str] = {}  # a turn about to begin -> what was recognized
        self.data: dict[str, Any] = self._load()

    @property
    def files_dir(self) -> Path:
        return self.path.with_suffix(".files")

    @property
    def context_file(self) -> Path:
        return self.path.with_suffix(".context.jsonl")

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            d = None
            try:
                d = json.loads(files.read_text(self.path))
            except ValueError:
                pass
            except OSError as e:
                log.warning("cannot read %s (%s); left as it is, what is said now is not saved", self.path, e)
                self._hands_off = True
            if isinstance(d, dict) and isinstance(d.get("turns"), list):
                d["turns"] = [t for t in d["turns"] if isinstance(t, dict) and t.get("id")]
                for t in d["turns"]:
                    if t.get("status") == "running":  # the program went away in the middle of it
                        t["status"] = "interrupted"
                return d
            if not self._hands_off:
                log.warning("session store damaged (%s); kept aside, starting fresh", self.path)
                try:
                    self.path.replace(self.path.with_suffix(".broken"))
                except OSError:
                    self._hands_off = True
        now = time.time()
        return {"line_id": self.line_id, "version": 2, "title": "", "cwd": "", "provider": "", "created_at": now,
                "updated_at": now, "turns": []}

    # ---------- the conversation's own facts ----------

    def set_meta(self, *, title: str | None = None, cwd: str | None = None, provider: str | None = None, model: str | None = None,
                 effort: str | None = None, parent: str | None = None, auto_wake: bool | None = None,
                 forked_from: str | None = None, forked_at: str | None = None) -> bool:
        """model, effort: the ones chosen here, "" the usual ones. parent: parent line id for sub-sessions."""
        with self.lock:
            changed = False
            for key, value in (("title", title), ("cwd", cwd), ("provider", provider), ("model", model), ("effort", effort),
                               ("parent", parent), ("auto_wake", auto_wake), ("forked_from", forked_from), ("forked_at", forked_at)):
                if value is not None and self.data.get(key) != value:
                    self.data[key] = value
                    changed = True
            return self._write() if changed else True  # not a new message: its place in the list stays

    def meta(self) -> dict[str, Any]:
        return {"line_id": str(self.data.get("line_id") or self.line_id), "title": str(self.data.get("title") or ""),
                "cwd": str(self.data.get("cwd") or ""), "provider": str(self.data.get("provider") or ""), "model": str(self.data.get("model") or ""),
                "effort": str(self.data.get("effort") or ""), "parent": str(self.data.get("parent") or ""),
                "auto_wake": bool(self.data.get("auto_wake", True)),
                "forked_from": str(self.data.get("forked_from") or ""), "forked_at": str(self.data.get("forked_at") or ""),
                "created_at": float(self.data.get("created_at") or self.data.get("updated_at") or 0),
                "updated_at": float(self.data.get("updated_at") or 0), "turn_count": len(self.turns) + self.earlier_count}

    def set_session(self, rec: dict | None) -> None:
        """The engine's own conversation behind this one ({id, engine, fork_at, note}), to be continued when it is opened
        again. note: what the model still has to hear."""
        with self.lock:
            if self.data.get("session") != rec:
                self.data["session"] = rec
                self._write()

    # ---------- context window occupancy & compaction history ----------

    def context_info(self) -> dict[str, Any]:
        got = self.data.get("context")
        return dict(got) if isinstance(got, dict) else {}

    def set_context(self, ctx: dict[str, Any]) -> None:
        """Persist latest context snapshot without bumping updated_at (so sidebar order does not jump)."""
        with self.lock:
            if not isinstance(ctx, dict):
                return
            self.data["context"] = dict(ctx)
            self.save(soon=True, said=False)

    @property
    def auto_compact(self) -> bool | None:
        """Per-conversation override for auto-compact: None = follow default, True/False = explicit."""
        v = self.data.get("auto_compact")
        return bool(v) if isinstance(v, bool) else None

    def set_auto_compact(self, on: bool | None) -> None:
        with self.lock:
            if on is None:
                self.data.pop("auto_compact", None)
            else:
                self.data["auto_compact"] = bool(on)
            self._write()

    def compactions(self) -> list[dict[str, Any]]:
        got = self.data.get("compactions")
        return [dict(c) for c in got if isinstance(c, dict)] if isinstance(got, list) else []

    def record_compaction(self, before: int, after: int, summary: str = "", *, mode: str = "manual",
                          engine: str = "", focus: str = "") -> dict[str, Any]:
        """Record a compaction event for timeline rendering and metrics (never pollutes turns/rewind)."""
        with self.lock:
            entry = {
                "id": "cmp-" + uuid.uuid4().hex[:8],
                "timestamp": time.time(),
                "before": max(0, int(before or 0)),
                "after": max(0, int(after or 0)),
                "mode": str(mode or "manual"),
                "engine": str(engine or ""),
                "focus": str(focus or "")[:200],
                "summary": hide_keys(str(summary or "").strip())[:12_000],
            }
            items = self.data.setdefault("compactions", [])
            items.append(entry)
            del items[:-20]
            ctx = dict(self.data.get("context") or {})
            ctx["compacted"] = len(items)
            if after >= 0:
                ctx["used"] = int(after)
            self.data["context"] = ctx
            self.save(said=False)
            return dict(entry)

    # ---------- 都允许: what the user has said yes to for the rest of this conversation (allowed.py) ----------

    def allowed(self) -> list[dict]:
        got = self.data.get("allowed")
        return [dict(a) for a in got if isinstance(a, dict) and a.get("kind") and a.get("what")] if isinstance(got, list) else []

    def allow(self, what: dict) -> None:
        with self.lock:
            same = {"kind": what["kind"], "what": what["what"]}
            self.data["allowed"] = [a for a in self.allowed() if {k: a[k] for k in same} != same] + [{**same, "name": what["name"], "at": time.time()}]
            self._write()

    def disallow(self, what: str = "") -> int:
        """Take one of them back, or all of them; how many there were."""
        with self.lock:
            had = self.allowed()
            left = [a for a in had if what and a["what"] != what]
            if len(left) < len(had):
                self.data["allowed"] = left
                self._write()
            return len(had) - len(left)

    # ---------- 先出方案 (plan.py) ----------

    @property
    def plan(self) -> str:
        """"on": nothing is changed until the user has said yes to a plan. "dropped": they gave it up (算了); that holds
        until they say something else. "": as always."""
        return str(self.data.get("plan") or "")

    def set_plan(self, state: str) -> None:
        with self.lock:
            if self.plan != state:
                self.data["plan"] = state
                self._write()

    def save(self, soon: bool = False, said: bool = True) -> None:
        """soon: may wait for the next save (the next tool call, the end of the turn). said: something was said or done
        here, so the conversation goes to the top of the list."""
        with self.lock:
            if said:
                self.data["updated_at"] = time.time()
            self._dirty = True
            if soon and time.monotonic() - self._written < SAVE_EVERY:
                return
            self._write()

    def _write(self) -> bool:
        """False when the disk does not take it now: the conversation goes on, and the next save writes it all."""
        if self._hands_off:
            return False
        if len(self.turns) > MAX_STORED_TURNS:
            self._put_away(self.turns[:-MAX_STORED_TURNS])
        try:
            files.write_json(self.path, self.data)
            self._dirty = False
        except OSError as e:
            log.warning("could not save %s (%s); the next save writes it", self.path.name, e)
            self._dirty = True
        self._written = time.monotonic()
        return not self._dirty

    def flush(self) -> None:
        with self.lock:
            if self._dirty:
                self._write()

    # ---------- the oldest turns of a long conversation: in a file of their own, to be read, not to be undone ----------

    @property
    def earlier_file(self) -> Path:
        return self.path.with_suffix(".earlier.jsonl")

    @property
    def earlier_count(self) -> int:
        return int(self.data.get("earlier") or 0)

    def _put_away(self, old: list[dict[str, Any]]) -> None:
        try:
            with open(self.earlier_file, "ab") as f:
                f.write("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in old).encode("utf-8", "replace"))
        except OSError as e:
            log.warning("could not put the oldest turns of %s away (%s); they stay where they are", self.path.name, e)
            return
        del self.turns[:len(old)]
        self.data["earlier"] = self.earlier_count + len(old)
        self._drop_unused_files()

    def earlier(self) -> list[dict[str, Any]]:
        with self.lock:
            try:
                return kept_apart(self.earlier_file.read_bytes(), {t["id"] for t in self.turns})
            except OSError:
                return []

    # ---------- turns ----------

    @property
    def turns(self) -> list[dict[str, Any]]:
        return self.data["turns"]

    def heard_as(self, turn_id: str, heard: str) -> None:
        """The words of this turn, which is about to begin, were spoken: this is what was recognized."""
        self._heard[turn_id] = heard

    def put_right(self, turn_id: str, text: str) -> None:
        """The user has corrected what was misheard: these are their words."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is None:
                return
            if self.turns[0] is turn and self.data.get("title") == title_from(str(turn.get("user") or "")):
                self.data["title"] = title_from(text)
            turn["user"] = text
            self.save()

    def begin_turn(self, user_text: str, *, provider: str = "", model: str = "", turn_id: str = "") -> dict[str, Any]:
        with self.lock:
            if self.data.get("title") in ("", None, UNTITLED):
                self.data["title"] = title_from(user_text) or self.data.get("title")
            if provider:
                self.data["provider"] = provider
            if turn_id:  # said again (its first try went to a process that went away)
                self.data["turns"] = [t for t in self.turns if t["id"] != turn_id]
            entry = {"id": turn_id or "t" + uuid.uuid4().hex[:10], "timestamp": time.time(), "provider": provider, "model": model,
                     "user": user_text, "assistant": "", "status": "running", "tools": [], "diffs": [], **({"plan": self.plan} if self.plan else {}),
                     **({"heard": heard} if (heard := self._heard.pop(turn_id, "")) else {}),
                     **({"since": self.since} if self.since else {})}
            self.turns.append(entry)
            self.save()
            return entry

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        return next((t for t in reversed(self.turns) if t.get("id") == turn_id), None)

    def latest_turn(self) -> dict[str, Any] | None:
        return self.turns[-1] if self.turns else None

    def record_tool_call(self, turn_id: str, *, tool_id: str = "", name: str, arguments: Any, output: str = "", ok: bool = True,
                         duration_ms: int = 0, at: int = 0, running: bool = False, new: list[str] | None = None, wrote: Iterable[str] = ()) -> dict[str, Any] | None:
        """A tool call (running=True), or (same tool_id) its result. None when the turn is gone (rewound meanwhile). at: how
        much of the answer had been written when it was called, so the page can show it in its place. new: the files that it is
        to write and that are not there yet. wrote: those that it has written, by their full paths."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is None:
                return None
            whole = hide_keys(str(output or ""))
            out = both_ends(whole, MAX_TOOL_OUTPUT_CHARS)
            links = sorted(textmod.links(whole) - textmod.links(out))[:300] if len(whole) > len(out) else []  # what is cut out may be asked for (delivery.py)
            rec = next((r for r in turn["tools"] if tool_id and r.get("id") == tool_id), None)
            if rec is None:
                rec = {"id": tool_id or "c" + uuid.uuid4().hex[:8], "name": name, "input": _tidy(arguments), "duration_ms": 0, "at": int(at),
                       "timestamp": time.time(), **({"new": list(new)} if new else {})}
                turn["tools"].append(rec)
            rec.update(output=out, ok=bool(ok), duration_ms=int(duration_ms) or rec["duration_ms"], running=running)
            if not running:
                del rec["running"]
                rec["done_at"] = time.time()
                if links:
                    rec["links"] = links
                if ok and (numbers := {p: moves.which(p) for p in wrote}):
                    rec["numbers"] = numbers  # to find them when they have been renamed (delivery.py)
            self.save(soon=True)
            return rec

    def note_down(self, turn_id: str, what: str, /, **rec: Any) -> None:
        """Something that a turn did or met with, for its note (delivery.py). what: "read" (a file: path, first, last, of, unit, scan),
        "asked" (a question you answered: q, yes, said, what), "failed" (a file of a list that stayed: path, why)."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is not None:
                some = turn.setdefault(what, [])
                some.append({"call": turn["tools"][-1]["id"] if turn.get("tools") else "", **{k: hide_keys(v) if isinstance(v, str) else v for k, v in rec.items()}})
                del some[:-400]
                self.save(soon=True)

    def work_of(self, turn_id: str) -> list[dict[str, Any]]:
        """The turns of the piece of work that this one belongs to: it stops in between for what you say meanwhile."""
        with self.lock:
            first = last = next((i for i, t in enumerate(self.turns) if t["id"] == turn_id), None)
            if first is None:
                return []
            while first and self.turns[first - 1].get("goes_on"):
                first -= 1
            while self.turns[last].get("goes_on") and last + 1 < len(self.turns):
                last += 1
            return self.turns[first:last + 1]

    def keep_note(self, turn_id: str, note: dict[str, Any]) -> bool:
        """The note of the work that ended with this turn. False: the turn is gone."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is None:
                return False
            if note:
                turn["note"] = {**note, "at": time.time()}
            else:
                turn.pop("note", None)
            self.save(said=False)  # nothing else may be written for a long time
            return True

    def record_thought(self, turn_id: str, *, text: str, secs: float, at: int = 0, after: int = 0) -> None:
        """What it thought, for whoever opens the conversation again; no part of what was said (in_words) or found. at: how
        much of the answer had been written, after: how many tools had been called when it began."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is not None and text.strip():
                some = turn.setdefault("thoughts", [])
                some.append({"id": len(some), "at": int(at), "after": int(after), "secs": round(float(secs), 1),
                             "text": both_ends(hide_keys(text.strip()), MAX_THOUGHT_CHARS)})
                self.save(soon=True)

    def finish_turn(self, turn_id: str, assistant_text: str, status: str = "ok", why: str = "", refused: bool = False,
                    goes_on: bool = False) -> None:
        """why: the reason it failed, for whoever opens the conversation again. refused: the vendor does not take these
        words, so no engine is given them again. goes_on: it ended in the middle of the work, for the user's next words."""
        with self.lock:
            turn = self.get_turn(turn_id)
            if turn is not None:
                turn["assistant"], turn["status"] = assistant_text, status
                if why:
                    turn["why"] = why[:500]
                if refused:
                    turn["refused"] = True
                if goes_on:
                    turn["goes_on"] = True
                self.save()

    def note_used(self, turn_id: str, tokens: dict, cost_usd: float | None, cost_cny: float | None) -> float:
        """What a turn used, kept with it; the yuan of the whole conversation so far (a turn taken back was paid for)."""
        with self.lock:
            total = self.spend(cost_cny)
            turn = self.get_turn(turn_id)
            if turn is not None:
                turn["used"] = {"tokens": dict(tokens), "cost_usd": cost_usd, "cost_cny": cost_cny, "chat_cny": total}
                self.save(soon=True, said=False)
            return total

    def spend(self, cny: float | None) -> float:
        """Added to what the conversation has cost; the sum."""
        with self.lock:
            if cny:
                if "spent_cny" not in self.data and (self.earlier_count or any(
                        t.get("status") == "ok" and t.get("provider") in PAID_IN_YUAN and (t.get("used") or {}).get("cost_cny") is None for t in self.turns)):
                    self.data["spent_before"] = True  # some of it was paid when nobody counted
                self.data["spent_cny"] = round(float(self.data.get("spent_cny") or 0) + float(cny), 6)
                self.save(soon=True, said=False)
            return self.spent_cny

    @property
    def spent_cny(self) -> float:
        """What the conversation has cost; 0 where only a part of that is known."""
        return 0.0 if self.data.get("spent_before") else float(self.data.get("spent_cny") or 0)

    @property
    def since(self) -> float:
        """When the engine began with an empty head last."""
        return float(self.data.get("context_from") or 0)

    def known(self) -> list[dict[str, Any]]:
        """The turns since then."""
        with self.lock:
            return [t for t in self.turns if float(t.get("timestamp") or 0) >= self.since]

    def unfinished(self) -> bool:
        """Did the work stop in the middle, for the user's next words?"""
        return todos.broke_off(self.known())

    def steps(self) -> dict[str, Any]:
        """The model's list of steps, where one is open (todos.py)."""
        return todos.at(self.known())

    def truncate_before(self, turn_id: str) -> list[dict[str, Any]]:
        """Drop `turn_id` and every turn after it; the dropped turns."""
        with self.lock:
            idx = next((i for i, t in enumerate(self.turns) if t.get("id") == turn_id), None)
            if idx is None:
                return []
            dropped = self.turns[idx:]
            del self.turns[idx:]
            if self.turns and not self.known():  # back to before its fresh start: what it knew then
                self.data["context_from"] = self.turns[-1].get("since") or 0
            if not self.turns and self.data.get("title") == title_from(str(dropped[0].get("user") or "")):
                self.data["title"] = ""  # the next first sentence names it
            self._drop_unused_files()
            self.save()
            return dropped

    # ---------- file changes ----------

    def _keep(self, raw: bytes | None) -> str:
        """The bytes under their hash; "" when there is nothing to keep."""
        if raw is None or len(raw) > MAX_SNAPSHOT_BYTES:
            return ""
        sha = hashlib.sha256(raw).hexdigest()
        f = self.files_dir / sha
        if not f.exists():
            try:
                files.write(f, raw)
            except OSError as e:  # the change is shown all the same; only putting it back is not possible
                log.warning("could not keep a copy (%s)", e)
                return ""
        return sha

    def _kept(self, sha: str) -> bytes | None:
        try:
            return (self.files_dir / sha).read_bytes() if sha else None
        except OSError:
            return None

    def _drop_unused_files(self) -> None:
        used = {d.get(k) for t in self.turns for d in t.get("diffs") or [] for k in ("before_file", "after_file")}
        try:
            for f in self.files_dir.iterdir():
                if f.name not in used:
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    def record_file_diff(self, turn_id: str, path: str, before: str | bytes | None, after: str | bytes | None,
                         *, existed: bool | None = None, was: os.stat_result | None = None) -> dict[str, Any]:
        """A file written, changed or deleted by this turn. before / after: its content, None = not there. existed:
        the file was there although `before` could not be kept (too large). call: the tool call that did it (they run
        one at a time), so the page can show it in its place. was: how the file was before; it is known again by its number
        when it has another name then (delivery.py)."""
        b, a = _as_bytes(before), _as_bytes(after)
        existed = b is not None if existed is None else existed
        with self.lock:
            turn = self.get_turn(turn_id) or self.latest_turn() or self.begin_turn("")
            old, new = _as_text(b), _as_text(a)
            readable = (old is not None or not existed) and (new is not None or a is None)
            rec = {"id": "d" + uuid.uuid4().hex[:8], "path": os.path.abspath(path),
                   "call": turn["tools"][-1]["id"] if turn.get("tools") else "",
                   "action": "delete" if a is None else "edit" if existed else "create",
                   "before_file": self._keep(b), "after_file": self._keep(a),
                   "after_hash": hashlib.sha256(a).hexdigest() if a is not None else "",
                   "diff": hide_keys(make_unified_diff(path, old if existed else None, new if a is not None else None)) if readable
                   else "（不是文本，或者太大，不显示改动）", "timestamp": time.time()}
            if was is not None:
                rec["number"], rec["born"] = was.st_ino, getattr(was, "st_birthtime", was.st_ctime)
            self._one_more(turn, rec)
            self.save()
            return rec

    @staticmethod
    def _one_more(turn: dict[str, Any], rec: dict[str, Any]) -> None:
        if turn.get("rolled_back"):  # what it did before was put back; this was not
            for d in turn["diffs"]:
                d.setdefault("undone", True)
            turn["rolled_back"], rec["undone"] = False, False
        turn["diffs"].append(rec)

    @contextlib.contextmanager
    def carrying(self, stop: threading.Event, what: str = "moves") -> Iterator[_Either]:
        """While files are moved (what: "moves", or "deleted") nothing is taken back. What is given ends it: stop, or halt, set by one
        who wants it back already."""
        with self.undoing:
            self.halt.clear()
            self.moving = what
            try:
                yield _Either(stop, self.halt)
            finally:
                self.moving = ""

    def record_moves(self, turn_id: str, m: moves.Moves) -> dict[str, Any] | None:
        """The moves this turn is about to make, on disk before the first of them: they can be taken back even when the
        program ends in the middle. None: that could not be written down, so nothing may be moved."""
        with self.lock:
            turn = self.get_turn(turn_id) or self.latest_turn() or self.begin_turn("")
            sha = self._keep(m.kept(over=False))
            if not sha:
                return None
            rec = {"id": "d" + uuid.uuid4().hex[:8], "path": m.folder, "name": m.title, "call": turn["tools"][-1]["id"] if turn.get("tools") else "",
                   "action": "move", "before_file": sha, "after_file": "", "after_hash": "", "diff": hide_keys(m.listing()), "files": [], "timestamp": time.time(),
                   **({"deleted": True} if m.deleted else {})}  # moved into the recycle bin (deletes.py)
            self._one_more(turn, rec)
            self.save()
            self.flush()
            if self._dirty:
                self.forget_file_diff(turn["id"], rec["id"])
                return None
            return rec

    def moves_made(self, rec: dict[str, Any], m: moves.Moves) -> None:
        """What has become of them."""
        with self.lock:
            rec.update(name=m.title, diff=hide_keys(m.listing()), before_file=self._keep(m.kept(over=True)) or rec["before_file"],
                       files=[] if m.deleted else [hide_keys(i.dst) for i in m.items[:200]])
            self._save_and_tidy()
        self.on_moved(moves.places([(a, b) for a, b, _ in m.steps]))

    def _save_and_tidy(self) -> None:
        """What was put by goes when the record that does not name it any more is on the disk."""
        self.save()
        self.flush()
        if not self._dirty:
            self._drop_unused_files()

    def forget_file_diff(self, turn_id: str, diff_id: str) -> None:
        """The change was not made after all."""
        with self.lock:
            for t in self.turns:
                if t["id"] == turn_id:
                    t["diffs"] = [d for d in t.get("diffs") or [] if d["id"] != diff_id]
                    t["rolled_back"] = bool(t["diffs"]) and not standing(t)
            self._save_and_tidy()

    def _steps(self, d: dict[str, Any]) -> list[tuple[str, str]]:
        """What a list of moves did: from where to where. Not of what is no longer in the bin: that is in nobody's way."""
        return [(s[0], s[1]) for s in (undo.kept_steps(self._kept(d.get("before_file", ""))) or {"steps": []})["steps"] if not d.get("deleted") or moves.there(s[1])]

    def delivered(self, turn_id: str, n: int) -> dict[str, Any] | None:
        """The n-th file in the note of this turn, with where it is by now."""
        with self.lock:
            turn = self.get_turn(turn_id) or next((t for t in self.earlier() if t["id"] == turn_id), {})
            note = turn.get("note") or {"files": []}
            if not 0 <= n < len(note["files"]):
                return None
            f = _followed({**note["files"][n], "action": "edit"}, [moves.places(self._steps(d)) for t in self.turns for d in standing(t)
                                                                   if d["action"] == "move" and d["timestamp"] > note["at"]])
        if not f.get("in_bin") and not moves.there(f["path"]) and (now := moves.found(f.get("number") or 0, f["path"])):
            f.update(path=now, name=os.path.basename(now))  # it has another name by now, or lies somewhere else
        return f

    def changes(self, turn_ids: list[str]) -> list[dict[str, Any]]:
        """What these turns did to files and what still stands of it, each with where the file is by now."""
        with self.lock:
            every = [(d, t["id"] in turn_ids) for t in self.turns for d in standing(t)]
            out, later = [], []
            for d, mine in reversed(every if any(mine for _, mine in every) else []):
                if mine:
                    out.insert(0, _followed(d, [*later]) if later and d["action"] != "move" else d)
                if d["action"] == "move":
                    later.insert(0, moves.places(self._steps(d)))
        return out

    def in_the_bin(self, turn_ids: list[str]) -> bool:
        """Is something that these turns deleted still in there?"""
        with self.lock:
            return any(self._steps(d) for t in self.turns if t["id"] in turn_ids for d in standing(t, "deleted"))

    def rollback(self, turn_ids: list[str], *, dry_run: bool = False, stop: threading.Event | None = None, what: str = "") -> dict[str, Any]:
        """Take back what these turns did to files (undo.py), but for what is taken back already. what: "deleted": only that."""
        with self.undoing:
            with self.lock:
                every = [(d, t["id"] in turn_ids and _is(d, what)) for t in self.turns for d in standing(t)]
            records, later = [], []
            for d, back in reversed(every if any(back for _, back in every) else []):
                if back:
                    records.insert(0, _followed(d, [*later]))
                elif d["action"] == "move":
                    later.insert(0, moves.places(self._steps(d)))
            return undo.put_back(records, self._kept, None if dry_run else self._taken_back, stop)

    def _taken_back(self, done: undo.Done, had: int) -> None:
        with self.lock:
            every = [d for t in self.turns for d in t.get("diffs") or []]
            at = {d["id"]: n for n, d in enumerate(every)}
            for k, (d, left, now) in enumerate(done):
                if (n := at.get(d["id"])) is None:
                    continue
                if left:
                    every[n]["before_file"] = self._keep(json.dumps(left, ensure_ascii=False).encode("utf-8", "surrogatepass")) or every[n]["before_file"]
                else:
                    every[n]["undone"] = True
                for later in every[n + 1:] if now and k >= had else ():  # what was changed after the moves is somewhere else now
                    if later["action"] != "move":
                        later["path"] = now(later["path"])
            self._save_and_tidy()
        for *_, now in done[had:]:
            if now:
                self.on_moved(now)

    def rollback_turn(self, turn_id: str | None = None, *, dry_run: bool = False, what: str = "") -> dict[str, Any]:
        """The same for one turn. Without an id the latest one that is not put back yet; what: "edits": that changed a content,
        if there is one, "moves": the latest that moved anything, and no older one when that has been put back; "deleted": the same
        for what was put into the recycle bin, and nothing else that this turn did."""
        with self.undoing:
            self.halt.clear()
            with self.lock:
                left = [(t, {d["action"] == "move" for d in standing(t)}) for t in reversed(self.turns) if not t.get("rolled_back")]
                if turn_id:
                    turn = self.get_turn(turn_id)
                elif what in ("moves", "deleted"):
                    turn = next((t for t in reversed(self.turns) if any(_is(d, what) for d in t.get("diffs") or [])), None)
                else:
                    turn = what == "edits" and next((t for t, moved in left if False in moved), None) or next((t for t, moved in left if moved), None)
            asked, only = what in ("moves", "deleted"), what if what == "deleted" else ""
            why = {"moves": "这个对话里没有移动过文件。", "deleted": "这个对话里没有能拿回来的文件。更早删的、在别处删的，在 Windows 的回收站里选中，点还原。"}.get(what, "没有要改回去的文件。") if turn is None else \
                "这一轮没有删过文件。" if only and not any(_is(d, only) for d in turn.get("diffs") or []) else \
                "已经放回去了。" if asked and (turn.get("rolled_back") or not standing(turn, what)) else \
                "这一轮的文件已经是原来的样子了。" if not standing(turn, only) else \
                "" if only else self._moved_on(turn)
            if why:
                return {**self.rollback([], dry_run=True), "message": why, "turn_id": turn["id"] if turn else ""}
            r = self.rollback([turn["id"]], dry_run=dry_run, stop=self.halt, what=only)
            if not dry_run and (r["ok"] or not standing(turn)) and len(standing(turn)) == len(standing(turn, only)):  # else a part of it stays as it is
                with self.lock:
                    for d in turn["diffs"]:
                        d.setdefault("undone", False)  # one that was changed since: a rewind further back still counts it
                    turn["rolled_back"] = not r["stuck"]  # what could not go back can be tried again
                    self.save()
        return {**r, "turn_id": turn["id"], "latest": turn is next((t for t, moved in left if moved), None)}

    def _moved_on(self, turn: dict[str, Any]) -> str:
        """In words, when a later list has moved on or deleted what this turn has moved, or put something into a folder that it has moved."""
        with self.lock:
            since = next((n for n, t in enumerate(self.turns, 1) if t is turn), len(self.turns))
            mine, later = ([(d, s) for t in some for d in standing(t) if d["action"] == "move" for s in self._steps(d)] for some in ([turn], self.turns[since:]))
        places = {moves.key(b) for _, (_, b) in mine}
        around = {up for p in places for up in moves.upward(p)}
        last = next((d for d, (a, b) in reversed(later) if moves.key(a) in around or any(up in places for p in (a, b) for up in moves.upward(moves.key(p)))), None)
        return "" if last is None else "这些文件后来删掉了，先把删掉的拿回来。" if last.get("deleted") else "后来又移动过这些文件，先把后面那一次放回原处。"

    def list_diffs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.lock:
            out = [{"turn_id": t["id"], "diff_id": d["id"], "path": d["path"], "action": d["action"], "name": d.get("name", ""), "diff": d["diff"],
                    "rolled_back": d not in standing(t), "timestamp": d.get("timestamp", t.get("timestamp", 0))}
                   for t in reversed(self.turns) for d in reversed(t.get("diffs") or [])]
        return out[:limit]

    # ---------- for the engine that goes on with it ----------

    def start_over(self) -> None:
        """The engine begins a new conversation; what was said stays here to read, but is not handed on any more."""
        with self.lock:
            self.data["context_from"] = time.time()
            self._remove(self.context_file)
            self.save()

    def handed_on(self) -> list[dict[str, Any]]:
        """The finished turns an engine may be told of."""
        return [t for t in self.known() if t.get("status") != "running" and not t.get("refused")]

    def in_words(self, max_turns: int = 20, max_chars: int = 24000, skip: str = "", after: str = "") -> list[tuple[str, dict[str, str]]]:
        """The latest turns as (turn, {role, content}), oldest first: what was said, without the tools. after: only the
        turns that came after this one."""
        turns = self.handed_on()
        if after:
            turns = turns[next((i + 1 for i, t in enumerate(turns) if t["id"] == after), 0):]
        turns = [t for t in turns[-max_turns:] if t["id"] != skip]
        out: list[list[tuple[str, dict[str, str]]]] = []
        total = 0
        for t in reversed(turns):
            u, a = str(t.get("user") or "").strip(), str(t.get("assistant") or "").strip()
            if not u and not a:
                continue
            diffs = [d for d in t.get("diffs") or [] if d["action"] != "move"]
            moved = [f"{d.get('name')}（{d['path']}）{'，后来放回去了' if d.get('undone') else ''}" for d in t.get("diffs") or [] if d["action"] == "move"]
            changed = "、".join(dict.fromkeys(d["path"] for d in diffs))
            undone = "、".join(dict.fromkeys(d["path"] for d in diffs if d.get("undone")))
            if t.get("goes_on"):
                a = (a + "\n" if a else "") + "（做到这里用户说了下一句，剩下的还没做）"
            elif t.get("status") in ("interrupted", "error") or not a:
                a = (a + "\n" if a else "") + ("（这一句没有答完：被打断了）" if t.get("status") != "error" else "（这一句没有答成）")
            if changed:
                a += f"\n（这一轮改了文件：{changed}" + (f"；后来改回去了：{undone}" if undone else "") + "）"
            if moved:
                a += f"\n（这一轮{'；'.join(moved)}）"
            total += len(u) + len(a)
            if total > max_chars and out:
                break
            out.append([(t["id"], m) for m in ({"role": "user", "content": u}, {"role": "assistant", "content": a}) if m["content"]])
        return [x for pair in reversed(out) for x in pair]

    def export_chat_messages(self, **how: Any) -> list[dict[str, str]]:
        return [m for _, m in self.in_words(**how)]

    def export_handoff_context(self, max_turns: int = 8, max_chars: int = 8000, skip: str = "") -> str:
        """The latest turns in words, for an engine that cannot be given them as messages (Claude Code, Codex)."""
        msgs = self.export_chat_messages(max_turns=max_turns, max_chars=max_chars, skip=skip)
        if not msgs:
            return ""
        lines = ["（下面是这个对话之前说过的，你这里没有记录。接着往下做，做完的不要重做：）"]
        for m in msgs:
            body = " ".join(m["content"].split())
            lines.append(f"- {'用户' if m['role'] == 'user' else '助手'}：{body[:600]}{'…' if len(body) > 600 else ''}")
        return "\n".join(lines)

    @staticmethod
    def _remove(*some: Path) -> bool:
        ok = True
        for f in some:
            try:
                files.remove(f)
            except OSError as e:
                log.warning("could not remove %s (%s)", f.name, e)
                ok = False
        return ok

    def fork_to(self, new_id: str, *, turn_id: str = "", title: str = "") -> tuple["SessionStore", str]:
        """Clone this conversation (all turns, or up through `turn_id` inclusive) into a brand-new SessionStore.
        The original conversation and its file backups stay completely untouched. Returns (new_store, forked_turn_id)."""
        with self.lock:
            all_turns = list(self.turns)
            if turn_id:
                idx = next((i for i, t in enumerate(all_turns) if t.get("id") == turn_id), None)
                if idx is None:
                    raise ValueError("找不到要分叉的那一轮。")
                kept = all_turns[:idx + 1]
                forked_at = turn_id
            else:
                kept = all_turns
                forked_at = str(kept[-1]["id"]) if kept else ""
            cloned_turns = []
            for t in kept:
                ct = json.loads(json.dumps(t))
                if ct.get("status") == "running":
                    ct["status"] = "interrupted"
                if isinstance(ct.get("diffs"), list):
                    ct["diffs"] = [{k: v for k, v in d.items() if k not in ("before", "after", "backup", "moved")}
                                   for d in ct["diffs"] if isinstance(d, dict)]
                ct["rolled_back"] = False
                cloned_turns.append(ct)
            meta = self.meta()
            base_title = meta.get("title") or (title_from(str(cloned_turns[0].get("user") or "")) if cloned_turns else UNTITLED)
            clean_title = " ".join((title or "").split())[:40]
            if not clean_title:
                suffix = " (分支)"
                clean_title = base_title[:max(1, 40 - len(suffix))] + suffix
            now = time.time()
            dst = SessionStore(new_id)
            with dst.lock:
                dst.data = {
                    "line_id": new_id, "version": 2, "title": clean_title,
                    "cwd": meta.get("cwd") or "", "provider": meta.get("provider") or "",
                    "model": meta.get("model") or "", "effort": meta.get("effort") or "",
                    "forked_from": self.line_id, "forked_at": forked_at,
                    "created_at": now, "updated_at": now, "spent_cny": 0.0,
                    "turns": cloned_turns,
                }
                if self.earlier_count and self.earlier_file.exists():
                    try:
                        dst.earlier_file.write_bytes(self.earlier_file.read_bytes())
                        dst.data["earlier"] = self.earlier_count
                    except OSError as e:
                        log.warning("could not copy earlier turns when forking %s -> %s: %s", self.line_id, new_id, e)
                handoff = dst.export_handoff_context(max_turns=16, max_chars=16000)
                if handoff:
                    dst.data["session"] = {"id": "", "engine": "", "note": handoff}
                dst._write()
        return dst, forked_at

    def delete_file(self) -> bool:
        """False: something holds on to it, and it would be in the list again."""
        with self.lock:
            self._hands_off = True  # a turn still ending must not bring the file back
            self.data["turns"] = []
            self._drop_unused_files()
            ok = self._remove(self.path, self.earlier_file, self.context_file)
            try:
                self.files_dir.rmdir()
            except OSError:
                pass
            return ok


_listed: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}  # path -> ((mtime, size), its row): read once per change


def list_all_sessions() -> list[dict[str, Any]]:
    """What the sidebar needs of every saved conversation, newest first."""
    items: list[dict[str, Any]] = []
    for fp in sessions_dir().glob("*.json"):
        try:
            st = fp.stat()
            seen, row = _listed.get(str(fp), (None, None))
            if row is not None and seen == (st.st_mtime_ns, st.st_size):
                items.append(dict(row))
                continue
            raw = json.loads(files.read_text(fp))
            turns, earlier = raw["turns"] if isinstance(raw.get("turns"), list) else [], int(raw.get("earlier") or 0)
            lid = str(raw.get("line_id") or fp.stem)
            title = str(raw.get("title") or "") or (title_from(str(turns[0].get("user") or "")) if turns else "")
            mtime = st.st_mtime
            ctx = raw.get("context") if isinstance(raw.get("context"), dict) else {}
            items.append({"line_id": lid, "title": title or UNTITLED, "cwd": str(raw.get("cwd") or ""),
                          "provider": str(raw.get("provider") or ""), "parent": str(raw.get("parent") or ""),
                          "forked_from": str(raw.get("forked_from") or ""),
                          "context": dict(ctx) if ctx else {},
                          "created_at": float(raw.get("created_at") or raw.get("updated_at") or mtime),
                          "updated_at": float(raw.get("updated_at") or mtime), "turn_count": len(turns) + earlier})
            _listed[str(fp)] = ((st.st_mtime_ns, st.st_size), dict(items[-1]))
        except Exception:
            continue
    return sorted(items, key=lambda x: x["updated_at"], reverse=True)
