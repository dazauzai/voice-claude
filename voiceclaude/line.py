"""One line = one Claude Code conversation for one project, with a state and a mailbox for what happened while
the user was not listening."""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import threading
import time
import uuid
from typing import Any, Callable, Iterator

from . import plan, session_store, text as textmod, todos

log = logging.getLogger(__name__)

STARTING, IDLE, WORKING, WAITING, DEAD, CLOSED = "starting", "idle", "working", "waiting", "dead", "closed"
_SENTENCE_END = re.compile(r"[。！？!?；;\n]")


GONE, STOPPED = "程序退出了，这句没有发出去", "停了，这句没有发出去"


class Own:
    """A turn of the user's that the service does itself, without an engine (录音转成文字)."""

    def __init__(self, was: str, brief: bool = False):
        self.stop = threading.Event()  # the user does not want it any more
        self.over = threading.Event()
        self.was = was  # the line's state when it began
        self.brief = brief  # over in a moment: what is said meanwhile waits for that


class Unsent(RuntimeError):
    """A session's send: the process that the words were for went away, or another took its place, before it had them. reader: the thread
    that reads what it says, and sees to what follows from its end."""

    def __init__(self, why: str, reader: threading.Thread | None = None):
        super().__init__(why)
        self.reader = reader


def last_sentence(text: str, limit: int = 80) -> str:
    parts = [p.strip() for p in _SENTENCE_END.split(text) if p.strip()]
    s = parts[-1] if parts else text.strip()
    return s[:limit]


def why_failed(message: str, reply: str, limit: int = 300) -> str:
    """The reason the engine gave for a turn that failed, from its first word on; "" when all it gave was the answer."""
    s = " ".join(message.split())
    if not s or message.strip() in reply:
        return ""
    return s if len(s) <= limit else s[:limit] + "…"


def for_how_long(seconds: float) -> str:
    s = int(seconds)
    return f"{s} 秒" if s < 60 else f"{s // 60} 分 {s % 60} 秒" if s < 3600 else f"{s // 3600} 小时 {s % 3600 // 60} 分"


def classify_done(status: str, reply: str) -> str | None:
    """What a finished turn means for someone who was not listening: 'error' / 'needs_you' / 'report' / None."""
    if status == "interrupted":
        return None
    if status == "error":
        return "error"
    return "needs_you" if textmod.asks(reply) else "report"


FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}  # the tools whose edits file checkpointing can undo


def file_hash(path: str) -> str | None:
    """A content fingerprint, to tell later whether a file was changed after Claude last wrote it (None: unreadable,
    missing, or too big to bother)."""
    try:
        if os.path.getsize(path) > 50 * 1024 * 1024:
            return None
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()
    except OSError:
        return None


class Line:
    """session_factory(line, resume) -> an object with start/send/interrupt/close/kill/restart and that calls
    line.on_session(kind, data) for its events (ClaudeSession fits)."""

    def __init__(self, id: str, name: str, cwd: str, kind: str, session_factory: Callable[["Line", str], Any],
                 on_event: Callable[[str, str, dict], None], now: Callable[[], float] = time.monotonic):
        self.id, self.name, self.cwd, self.kind = id, name, cwd, kind
        self.session_factory = session_factory
        self.on_event = on_event
        self.now = now
        self.session: Any = None
        self.session_id = ""
        self.state = STARTING
        self.mailbox: list[dict] = []
        self.reply = ""  # text of the current / last turn
        self.api_error = ""  # this turn's vendor refusal, as told to the user (claude.py's api_error)
        self.last_text = ""
        self.busy_since: float | None = None
        self.last_used = self.heard = now()  # heard: anything at all from its engine
        self.stirred = 0.0  # Claude Code only: what goes on there without a turn of yours was heard of last; 0 = nothing does
        self.turns = 0
        self.turns_since_record = 0  # the user's turns since this line last wrote a record (records.py)
        self.record_asked = False  # nudged since; a new turn of the user's clears it
        self.pending_nudged = False  # nudged for the model / provider switch waiting to be made
        self.quiet, self.nudged_at = False, 0.0  # a turn of the service's own is running: nothing of it shown or said
        self.provider = "claude"  # who answers on this line; the switchboard sets it before start()
        self.engine = "claude"  # "claude" (Claude Code), "codex" (ChatGPT plan), or "native" (DeepSeek/Kimi/OpenAI Key)
        self.tool_job: Any = None  # the turn voice-claude's own file tools work for, on another engine (native_tools.Job)
        self.own: Own | None = None  # the service itself is at the turn
        self._held: list[tuple[Any, str, Any]] | None = None  # (session, kind, data): what the engine says by itself during that turn. It comes after it
        self.progress: Any = None  # how far that, or a tool of the model's, is with a recording (transcripts.Far)
        self.store = session_store.SessionStore(id)  # unified cross-model history, tool logs, and file diff snapshots
        self.store.on_moved = self._files_moved
        self.store_turn = ""
        self.pending_model: str | None = None  # applied once the current turn is over
        self.pending_provider: str | None = None
        self.pending_restart = False
        self.first_turn_after_switch = False  # the first turn on a new provider may fail to resume: then start afresh once
        self.started_resume = ""  # the conversation id this process was started to continue ("" = a new one)
        self.ready_seen = False  # the process has accepted a message since it was started
        self.started_at = 0.0
        self.last_said = ""  # the user's latest words, sent again if the process died before answering them
        self.last_about, self.last_notes = "", ""  # what the model was told with them: what belongs to them, and what had waited for the user's words
        self.taken = False  # the engine has begun with them
        self.refused = False  # its process does not take the rewind it was started with: the conversation goes on as it was
        # One record per user turn of the current conversation, for rewinding: our id, the words, the engine's ids
        # (Claude Code: the prompt's uuid and the turn's last transcript entry; Codex: the turn id), files changed.
        self.turn_log: list[dict] = []
        self.log_from_start = True  # turn_log reaches back to the conversation's first message
        self.base_point: dict | None = None  # where a resumed conversation stood before this process's first message
        self.rewinding = False  # a rewind is running: no new words until it is done
        self.todos_told: dict = self.store.steps()  # the model's list of steps as the windows have it (todos.py)
        self.pending_note = ""  # said to the model with the user's next words (files that were put back, say)
        self.words = ""  # the turn during which the user has said more, which it has not heard yet
        self.goes_on = False  # the turn at work ends, or is ended, for a new one of the same work (switchboard.set_planning)
        self.last_plan = ""  # the plan it handed in last: once more is an empty one
        self.sending = False  # a sentence is on its way to the session: from when it is its turn until the session has it
        self._ending: threading.Thread | None = None  # who sees to what follows from the end of the process
        self._life = threading.Lock()  # opened in one thread, closed in another; a sentence and a new start of the engine: who comes first
        self.starts = threading.RLock()  # whoever starts its engine anew holds it: one at a time
        self._say_seq = 0
        self._say_lock = threading.RLock()  # one sentence goes out at a time
        self._running: object | None = None  # the turn the session is at (a sentence: its entry in turn_log); None once its `done` has been passed on
        self.thinking: dict | None = None  # what it is thinking: {id, text, told (letters passed on), at, kept_at, after, since}
        self._put_in: list[tuple[int, int, int]] = []  # sentences of ours in `reply` that the own engine does not count: (its length, steps and thoughts before it)
        self._word_since = 0.0  # when it was its turn last (you had said something, a tool was done): a thought is timed from there
        self._told_at = 0.0
        self._waiting: set[object] = set()  # sentences on their way to the session (behind a turn that still has to end)
        self.stops = 0  # how often the user stopped this line: a sentence still on its way then does not go out
        self._exits = 0  # how often its process went away by itself
        self.said_at, self._exits_then = 0, 0  # these two when the last sentence set out

    # ---------- lifecycle ----------

    def start(self, resume: str = "") -> None:
        """Launch the Claude process. It is usable at once: stdin is buffered, and Claude Code only reports
        'ready' (system/init) AFTER it has accepted the first message, so nothing may wait for that event. That takes a
        second or two (the login, the network): a line that is closed meanwhile is left with no process."""
        self.state = STARTING
        self.started_resume, self.ready_seen, self.started_at = resume or "", False, self.now()
        self.turn_log = []  # turns of an earlier process are not known here, so they cannot be rewound
        self.log_from_start, self.base_point, self._running = not resume, None, None
        session = self.session_factory(self, resume)
        if self.state == CLOSED:
            return
        self.session = session
        session.start()
        with self._life:
            if self.state != CLOSED:
                self.state = DEAD if self.state == DEAD else IDLE  # (it may have gone already)
                return
        session.close()

    @contextlib.contextmanager
    def anew(self, between: bool = False) -> Iterator[bool]:
        """Its engine is started again in here: one at a time, a sentence waits until it is up, and a line that is closed
        meanwhile is left with no process. between: only between two turns (False: there is one, and nothing may be done)."""
        with self.starts:
            with self._life:
                was = self.state
                free = not between or was in (IDLE, WAITING) and not getattr(self.session, "turn_active", False)
                if free and was != CLOSED:
                    self.state = STARTING
            if not free:
                yield False
                return
            try:
                yield True
            except BaseException:
                with self._life:
                    if self.state == STARTING:
                        self.state = was
                raise
            with self._life:
                if self.state in (STARTING, IDLE):
                    self.state = WAITING if was == WAITING else IDLE
                closed = self.state == CLOSED
            if closed and self.session is not None:
                self.session.close()

    def _over(self, state: str) -> None:
        """Its turn is over. Not while its engine is being started anew: that is still the old one speaking, and a sentence waits for the new one."""
        with self._life:
            if self.state not in (DEAD, CLOSED, STARTING):
                self.state = state

    END_WAIT = 30.0
    LAST_LINES = 5.0  # after its process has gone, that is told within so many seconds. Not when a program it had started holds on to its output

    def _let_it_end(self, stops: int, alone: bool = False) -> str:
        """A turn that is still running (just stopped, or the service's own) ends first, its `done` passed on: what still
        comes of it is its own, not the next sentence's. A line whose engine is just being started, too. From here on the line
        is at work; returns what it was before. Raises when the user stops the line meanwhile. alone: it does without an engine."""
        until = time.monotonic() + self.END_WAIT
        told = time.monotonic() + 2.0  # by then its end has been passed on
        while self.stops == stops:
            now = time.monotonic()
            if self.own is not None and not self.own.brief:  # (one that you have just stopped has been waited for: own_ends)
                raise RuntimeError("正在转文字：先停下，或者等它转完再说。")
            if self._held is not None or self.state == STARTING or self._ends or getattr(self.session, "turn_active", False):
                told, wait = now + 2.0, now < until
            else:
                wait = now < told and self._running is not None and hasattr(self.session, "turn_active")
            if not wait:
                if self.session is None and not alone:
                    raise RuntimeError(self.start_error or "那条线不在了")
                with self._life:
                    if self.state == CLOSED or self.state == DEAD and not alone:
                        raise RuntimeError(GONE if self.state == DEAD else "那条线不在了")
                    if self.state != STARTING:
                        was, self.state = self.state, WORKING
                        self.sending, self._exits_then = True, self._exits
                        return was
                if now >= until:
                    raise RuntimeError(f"{self.name}还没有启动好，请稍后再说一遍")
            time.sleep(0.01)
        raise RuntimeError(STOPPED)

    TRIES = 5  # processes that a sentence is given to

    def say(self, text: str, turn: str | None = None, about: str = "", said_at: int | None = None) -> bool:
        """Send the user's words to Claude now. `turn` is the switchboard's id for this user message; `about` what the model
        is told with these very words; `said_at` as the attribute, for words that are said once more. When the process goes away before it
        has them, they go to the one that takes its place. If the session refuses, or nothing takes its place, nothing is kept but
        the record's word that they did not go out: the state and the note for the model are as before."""
        me, stops, turn = object(), self.stops if said_at is None else said_at, turn or "t" + uuid.uuid4().hex[:10]
        until = time.monotonic() + 2 * self.END_WAIT
        self._waiting.add(me)
        try:
            with self._say_lock:
                for left in reversed(range(self.TRIES)):
                    was, self.said_at = self._let_it_end(stops), stops
                    try:
                        return self._say(text, turn, about, was)
                    except Unsent:
                        if not left or self.state in (DEAD, CLOSED) or time.monotonic() > until:
                            raise
        finally:
            self._waiting.discard(me)

    def do(self, text: str, turn: str, work: Callable[[Own], dict], said_at: int | None = None, brief: bool = False) -> None:
        """A turn that the service does itself: the engine hears nothing of it, and need not be there. work: in a thread of its own; it tells what it
        does with `tell`, and returns what the turn's `done` says. brief: it is over in a moment."""
        me, stops = object(), self.stops if said_at is None else said_at
        self._waiting.add(me)
        try:
            with self._say_lock:
                was, now = self._let_it_end(stops, alone=True), self.now()
                own, entry = Own(was if self.session is not None else DEAD, brief), {**self._entry(turn, text), "own": True}
                with self._life:
                    self.state = CLOSED if self.state == CLOSED else WORKING
                    self.sending = False
                    if self.state == CLOSED:
                        raise RuntimeError("那条线不在了")
                    self.own, self._held, self._running, self.quiet = own, [], entry, False
                self.store_turn = self.store.begin_turn(text, turn_id=turn, own=True)["id"]
                self.turn_log.append(entry)
                self.reply, self.api_error, self.goes_on, self.thinking, self._put_in = "", "", False, None, []
                self.busy_since = self.last_used = now
        finally:
            self._waiting.discard(me)
        self._called(text)
        threading.Thread(target=self._do, args=(own, work), daemon=True, name="own-turn").start()

    def _do(self, own: Own, work: Callable[[Own], dict]) -> None:
        try:
            done = work(own)
        except Exception as e:
            log.exception("[%s] a turn of the service's own", self.id)
            done = {"status": "error", "message": f"出错了：{e}"}
        try:
            self.tell(own, "done", done)
        finally:
            own.over.set()

    def tell(self, own: Own, kind: str, data: Any) -> None:
        """An event of such a turn; not when the line was closed meanwhile."""
        if self.own is not own:
            return
        self.heard = self.now()
        self._on_session(kind, data)
        if kind == "done":
            self._running = None
            self._let_go()

    def _let_go(self) -> None:
        """The service's own turn is over: now comes what the engine has said by itself meanwhile."""
        while True:
            with self._life:
                if not self._held:
                    self._held = None
                    return
                session, kind, data = self._held.pop(0)
            if session is self.session and not (kind == "exit" and getattr(session, "alive", False) is True):  # (else another has taken its place since)
                try:
                    self._pass_on(kind, data)
                except Exception:
                    log.exception("[%s] %s, said during a turn of the service's own", self.id, kind)

    def own_ends(self) -> None:
        """Returns when a turn of the service's own that the user has stopped is over."""
        if (own := self.own) is not None and own.stop.is_set():
            own.over.wait(self.END_WAIT)

    def not_stopped(self) -> None:
        """Raises when the user has stopped the line since the sentence on its way was said."""
        if self.stops != self.said_at:
            raise RuntimeError(STOPPED)

    def still_goes(self) -> None:
        """The sentence that has set out is to go out still, to the process that was there then. Raises when it is not."""
        self.not_stopped()
        if self._exits != self._exits_then:
            raise Unsent(GONE)

    @property
    def _ends(self) -> bool:
        return self._ending not in (None, threading.current_thread())

    def dealt_with(self) -> None:
        """Returns when what follows from the end of its process has been seen to: the window told, another one begun."""
        until = time.monotonic() + self.END_WAIT
        while self._ends and time.monotonic() < until:
            time.sleep(0.01)

    def seen_to(self) -> None:
        """It has been: whoever has waited for that may go on."""
        with self._life:
            if self._ending is threading.current_thread():
                self._ending = None

    @staticmethod
    def _entry(turn: str, text: str) -> dict:
        return {"turn": turn, "text": text, "prompt": None, "last": None,
                "codex_turn": None, "native_turn": None, "files": set(), "created": set(), "hashes": {}}

    def _called(self, text: str) -> None:
        if self.name == session_store.UNTITLED:  # called what the list calls it
            self.name = session_store.title_from(text) or self.name

    def _say(self, text: str, turn: str, about: str, was: str) -> bool:
        entry = self._entry(turn, text)
        about_plan = self._about_plan()
        if self.engine != "native":
            try:
                t_rec = self.store.begin_turn(text, provider=self.provider, model=getattr(self.session, "model", ""),
                                              turn_id=entry["turn"])
                self.store_turn = t_rec["id"]
            except Exception:
                log.debug("[%s] unified store begin_turn skipped", self.id, exc_info=True)
        before, exits = (was, self.busy_since, self.reply, self.last_said), self._exits_then
        self._say_seq += 1
        mine = self._say_seq
        self._running = entry
        self.turn_log.append(entry)  # before sending: the engine's ids for it may come back at once
        self.reply, self.api_error, self.goes_on, self.thinking, self._put_in = "", "", False, None, []
        self.last_said, self._word_since, self.taken = text, self.now(), False
        self.busy_since = self.now()
        if self.quiet and not getattr(self.session, "turn_active", False):
            self.quiet = False  # a quiet turn that never ended (its process went away): this is the user's turn
        try:
            self.still_goes()
            kept = self.pending_note
            note = "\n".join(x for x in (about, kept, "" if about_plan in kept else about_plan) if x)
            if self.engine == "native":  # it keeps the conversation itself, under the same id: the note is not the user's words
                self.session.send(text, turn_id=entry["turn"], **({"note": note} if note else {}))
            else:
                self.session.send(f"{note}\n{text}" if note else text)
            with self._life:
                if self._exits != exits:  # it went as it was given them
                    raise Unsent(GONE)
                self.sending, self.last_about = False, about
                self.last_notes = "\n".join(x for x in (kept, "" if about_plan in kept or about_plan == plan.NOTE else about_plan) if x)
                self.pending_note = self.pending_note.removeprefix(kept).lstrip("\n")  # one that came meanwhile waits for the next
        except Exception as e:
            if isinstance(e, Unsent):  # what follows from that first
                if e.reader not in (None, threading.current_thread()):
                    e.reader.join(self.LAST_LINES)
                    if self._exits != exits:
                        e.reader.join(2 * self.END_WAIT)
                self.dealt_with()
            with self._life:
                self.turn_log[:] = [x for x in self.turn_log if x is not entry]
                own = self._running is entry  # (or its process went away, and the state is not this call's any more)
                if own:
                    self._running = None
                if self._say_seq == mine:  # nothing said since: undo this call's own changes
                    self.sending = False
                    if own and self.state == WORKING:
                        self.state, self.busy_since = DEAD if getattr(self.session, "alive", True) is False else before[0], before[1]
                    self.reply, self.last_said = before[2], before[3]
            self._end_store_turn(session_store.UNSENT, "error", turn=turn)
            if isinstance(e, RuntimeError):
                raise
            raise RuntimeError(f"这句没有发出去：{e}") from e
        self._called(text)
        self.last_used = self.now()
        self.turns += 1
        self.turns_since_record += 1
        self.record_asked = False
        if len(self.turn_log) > 200:
            del self.turn_log[:-200]
            self.log_from_start, self.base_point = False, None  # the oldest turns are no longer known
        return True

    def _about_plan(self) -> str:
        """先出方案, as the model hears of it: with every message while it holds, and once when it does not any more."""
        if self.store.plan == "on":
            return plan.NOTE
        last = next((t for t in reversed(self.store.turns) if t.get("status") != "error" and not t.get("own")), {})  # (one that failed may not have got there)
        return plan.OVER if last.get("plan") and not self.store.plan else ""

    def unheard(self) -> None:
        """Its process went away before it began with the sentence: what else it was told waits for the user's next words again."""
        self.pending_note, self.last_notes = "\n".join(x for x in (self.last_notes, self.pending_note) if x), ""
        if (e := self._its_last()) and (t := self.store.get_turn(e["turn"])):
            t["unheard"] = True

    def words_wait(self, turn: str) -> None:
        """You have said more while it works on `turn` ("" = nothing waits any more). The native engine ends the turn after
        the step it is at, and they go in with all it has done; the others take them at the end of the work."""
        self.words = turn
        if hasattr(self.session, "words_for"):
            self.session.words_for = turn

    def again(self) -> None:
        """End the turn at work, and go on with the same thing in a new one."""
        if self.in_turn and not self.quiet and self.own is None:
            self.goes_on = True
            self.session.interrupt()

    def _files_moved(self, now: Callable[[str], str]) -> None:
        """Where the files are by now that the engine's own tools changed."""
        for e in self.turn_log:
            for f, p in list(e.get("at", {}).items()):
                e["at"][f] = now(p)

    def put_back(self, turns: list[dict]) -> None:
        """Those that a rewind had taken away, which the engine refused. The sentence under way stays the last one."""
        with self._life:
            at = next((i for i, e in enumerate(self.turn_log) if e is self._running), len(self.turn_log))
            self.turn_log[at:at] = turns

    def hold_back(self) -> None:
        """What is on its way to it does not go out."""
        self.stops += 1

    def interrupt(self) -> None:
        self.hold_back()
        self.goes_on = False
        if self.own is not None:
            self.own.stop.set()
            return
        self.store.halt.set()
        if self.tool_job is not None:
            self.tool_job.stop.set()
        if self.session is not None:
            self.session.interrupt()

    def kill_and_resume(self) -> None:
        """The emergency brake: kill the process tree, reconnect to the same conversation."""
        if self.session is None or self.own is not None:  # (the service's own work ends by itself in a moment)
            return
        self._on_thought("", True)
        self.session.kill()
        if not self.sending:  # (else it is on record as not sent)
            self._end_store_turn(self.reply, "interrupted")
        self.quiet, self._running = False, None
        try:
            with self.anew():
                self.session.restart()
        except Exception:
            log.exception("[%s] could not resume after kill", self.id)
            self.state = DEAD

    def close(self) -> None:
        if (own := self.own) is not None:
            own.stop.set()
            own.over.wait(self.LAST_LINES)
        if self.tool_job is not None:  # (it may be at a long recording)
            self.tool_job.stop.set()
        self._on_thought("", True)
        if self.session is not None:
            self.session.close()
        self._end_store_turn(self.reply, "interrupted")
        self.store.flush()
        with self._life:
            self.state, self.quiet, self._running, self.own, self._held = CLOSED, False, None, None, None
        if getattr(self.session, "alive", False):
            self.session.close()  # it was being started anew

    def nudge(self, text: str) -> bool:
        """A quiet turn of the service's own (the record nudge): nothing of it is shown, read out or kept as news, and
        it is no turn of the user's (no rewind point, not counted). Only when the line is idle and no sentence is on its way;
        one that is said meanwhile comes after it."""
        if not self._say_lock.acquire(blocking=False):
            return False
        run = object()
        try:
            with self._life:
                if self.session is None or self.state != IDLE:
                    return False
                self.state, self.said_at, self._exits_then = WORKING, self.stops, self._exits
            self.quiet, self.nudged_at = True, self.now()
            self.busy_since, self._running = self.now(), run
            self.session.send(text, quiet=True) if self.engine == "native" else self.session.send(text)
            return True
        except Exception:
            with self._life:
                if self._running is run:  # (or its process went away, and the state is not this call's any more)
                    self.quiet, self.state, self.busy_since, self._running = False, IDLE, None, None
            return False
        finally:
            self._say_lock.release()

    @property
    def busy(self) -> bool:
        return self.state == WORKING

    @property
    def keep_alive(self) -> bool:
        """Lines that must not be closed by the idle/limit rules."""
        return self.state in (STARTING, WORKING, WAITING) or self.in_turn or bool(self.unread())

    @property
    def in_turn(self) -> bool:
        """The model is at it, also while a request waits for the user's answer; or it has the next sentence in a moment. Or the service itself is."""
        return self.own is not None or self.state not in (DEAD, CLOSED) and (self.state == WORKING or bool(self._waiting)
                                                                             or bool(getattr(self.session, "turn_active", False)))

    @property
    def _records(self) -> bool:
        """The native engine writes down its turns itself."""
        return self.engine != "native" or self.own is not None

    @property
    def at_it(self) -> bool:
        """The turn is not over yet, or its end is still being passed on."""
        return self.in_turn or self._running is not None

    def _end_store_turn(self, reply: str, status: str, why: str = "", goes_on: bool = False, turn: str = "") -> None:
        """The current turn's end in the line's own record (the native engine writes its own)."""
        turn = turn or self.store_turn
        if turn == self.store_turn:
            self.store_turn = ""
        if turn and self._records:
            try:
                self.store.finish_turn(turn, reply, status=status, why=why, goes_on=goes_on)
            except Exception:
                log.warning("[%s] the turn's end was not stored", self.id, exc_info=True)

    # ---------- mailbox ----------

    def unread(self) -> list[dict]:
        return [m for m in self.mailbox if not m["read"]]

    def mark_read(self) -> None:
        for m in self.mailbox:
            m["read"] = True

    def post(self, kind: str, text: str) -> dict:
        item = {"kind": kind, "text": text, "time": time.time(), "read": False}
        self.mailbox.append(item)
        del self.mailbox[:-50]
        return item

    def summary_for_return(self) -> str:
        """Spoken when the user comes back: what happened meanwhile."""
        items = self.unread()
        if not items:
            return ""
        last = items[-1]["text"]
        if len(items) == 1:
            return f"你不在的时候，{self.name}说：{last}"
        return f"你不在的时候，{self.name}有 {len(items)} 条消息，最后一条：{last}"

    def status_text(self) -> str:
        word = {STARTING: "正在启动", IDLE: "闲着", WORKING: "在干活", WAITING: "等你回答", DEAD: "已退出", CLOSED: "已关闭"}[self.state]
        s = f"{self.name}{word}"
        if self.state == WORKING and self.busy_since is not None:
            s += f"（{for_how_long(self.now() - self.busy_since)}）"
        if self.in_turn and (plan := self.store.steps()):
            s += f"，{plan['now']}"
        if self.unread():
            s += f"，{len(self.unread())} 条没听的消息"
        return s

    def _wrote(self, tool_id: str) -> list[str]:
        """The files that a call has written, by their full paths, when it was one of the engine's own tools for that."""
        turn = self.store.get_turn(self.store_turn) or {}
        call = next((c for c in turn.get("tools") or [] if c.get("id") == tool_id), {})
        i = call["input"] if call.get("name") in FILE_TOOLS and isinstance(call.get("input"), dict) else {}
        one = i.get("file_path") or i.get("notebook_path")
        return [os.path.abspath(os.path.join(self.cwd, str(f))) for f in (i.get("files") if isinstance(i.get("files"), list) else [one] if one else [])]

    # ---------- what it thinks ----------

    THOUGHT_EVERY = 0.15  # seconds between two pieces that are passed on: a vendor sends hundreds a second

    def _on_thought(self, piece: str, over: bool, kept_at: int | None = None) -> None:
        """kept_at: where it belongs in the answer as the engine itself keeps that (else `reply` is what is kept)."""
        t, now = self.thinking, self.now()
        if t is None and piece.strip() and self.turn_log:
            turn = self.store.get_turn(self.turn_log[-1]["turn"]) or {}
            t = self.thinking = {"id": len(turn.get("thoughts") or []), "text": "", "told": 0, "at": len(self.reply),
                                 "kept_at": len(self.reply) if kept_at is None else kept_at,
                                 "after": len(turn.get("tools") or []), "since": self._word_since}
            self._told_at = 0.0
        if t is None:
            return
        t["text"] += piece
        if over:
            with self._life:  # once, also when the line is being closed meanwhile
                if self.thinking is not t:
                    return
                self.thinking = None
            self.store.record_thought(self.turn_log[-1]["turn"], text=t["text"], secs=now - t["since"], at=t["kept_at"], after=t["after"])
        if over or now - self._told_at >= self.THOUGHT_EVERY:
            at, t["told"], self._told_at = t["told"], len(t["text"]), now
            self.on_event(self.id, "thought", {"id": t["id"], "text": t["text"][at:], "from": at, "secs": round(now - t["since"], 1), "done": over})

    def thinking_now(self) -> dict:
        """For a window that opens the conversation in the middle: what it is thinking, and how long it has been its turn."""
        t, now = self.thinking, self.now()
        if not self.in_turn or self.quiet or self.own is not None:
            return {}
        return {"secs": round(now - self._word_since, 1), **({k: t[k] for k in ("id", "text", "at", "after")} if t else {})}

    def in_reply(self, turn: dict) -> dict:
        """The running turn, its steps and thoughts where they stand in `reply`."""
        on = lambda i, which: sum(put[0] for put in self._put_in if i >= put[which])
        return turn if not self._put_in else {**turn, **{k: [{**x, "at": int(x.get("at") or 0) + on(i, which)} for i, x in enumerate(turn[k])]
                                                         for which, k in enumerate(("tools", "thoughts"), 1) if turn.get(k)}}

    # ---------- events from the session ----------

    def on_session(self, kind: str, data: Any) -> None:
        self.heard = self.now()
        if kind == "exit" or kind == "done" and data.get("unasked"):
            self.stirred = 0.0
        elif self.engine == "claude" and (kind == "tool" and (data.get("input") or {}).get("run_in_background") is True
                                          or kind in ("beat", "text", "thought", "tool", "tool_result") and not self.in_turn):
            self.stirred = self.heard  # an agent it has sent to the background, or the turn it begins by itself when that is done
        if self._held is not None and kind not in ("ready", "mark", "usage", "limits", "rewind_failed"):  # what Claude Code does by itself has no place in the service's own turn
            with self._life:
                if self._held is not None:
                    self._held.append((self.session, kind, data))
                    return
        self._pass_on(kind, data)

    def _pass_on(self, kind: str, data: Any) -> None:
        if kind == "exit":
            self._gone(data)
            return
        if kind == "done" and data.get("unasked") and self.state == WORKING:
            return  # Claude Code had begun that turn itself: your sentence is on its way to it, and not answered by that
        run = self._running
        try:
            self._on_session(kind, data)
        finally:
            if kind == "done" and self._running is run:  # (a record nudge may have begun a turn of its own meanwhile)
                self._running = None

    def _gone(self, code: Any) -> None:
        """Its process went away by itself."""
        if self.thinking:
            self._on_thought("", True)
        with self._life:
            # an answer is waited for that will never come. Not to a turn that is over, nor to one of the service's own
            busy = not self.quiet and (self.state == WORKING or self.state == WAITING and self._running is not None)
            on_way = self.sending  # the words had not got there: say() has them, and hears of it
            self._exits += 1
            self.state, self.quiet, self.busy_since, self._running = DEAD, False, None, None
            self._ending = threading.current_thread()
        try:
            if not on_way:
                self._end_store_turn(self.reply, "interrupted")
            if not self.refused:
                self.post("error", "程序退出了")
            self.on_event(self.id, "dead", {"code": code, "busy": busy, **({"on_way": True} if on_way else {})})
        finally:
            self.seen_to()

    def _its_last(self) -> dict | None:
        """The last turn that the engine has had."""
        return next((e for e in reversed(self.turn_log) if not e.get("own")), None)

    def _on_session(self, kind: str, data: Any) -> None:
        if self.quiet and kind in ("thought", "text", "tool", "tool_result", "diff", "writing", "api_error"):
            return  # the service's own turn: not the user's conversation
        if kind == "thought":
            self._on_thought(str(data.get("text") or ""), bool(data.get("done")), data.get("at"))
            return
        if self.thinking and kind in ("text", "tool", "api_error", "done"):  # an engine need not say that it is over
            self._on_thought("", True)
        if kind in ("text", "tool", "tool_result", "diff", "api_error"):
            self._word_since = self.now()
        if self.quiet and kind == "mark":
            # its end moves the last turn's end, so a rewind of the next sentence drops that sentence alone; a rewind
            # of the last turn drops the quiet turn with it (two turns: the switchboard's rewind knows)
            if (e := self._its_last()) and data.get("last"):
                e["last"] = data["last"]
                e["quiet_after"] = True
            return
        if self.quiet and kind == "done":
            self.quiet = False
            if self.state != DEAD and not self.sending:  # (the user may have spoken meanwhile: their turn is next)
                self._over(IDLE)
                self.busy_since = None
            self.on_event(self.id, "done", {"status": data.get("status", "ok"), "last": "", "kind": None, "quiet": True})
            return
        if kind == "ready":
            # Arrives after every message in stream-json mode (not at process start); the first one marks the
            # moment Claude Code accepted the first message.
            first = not self.session_id
            self.session_id = data.get("session_id") or self.session_id
            self.ready_seen = self.taken = True
            if data.get("base_turn") and not self.log_from_start and self.base_point is None \
                    and not any(e.get("codex_turn") for e in self.turn_log):
                # where a resumed Codex thread stood; a sentence said while it was being resumed has no Codex turn yet
                self.base_point = {"codex_turn": data["base_turn"]}
            self.on_event(self.id, "ready", {"session_id": self.session_id, "first": first})
        elif kind == "text":
            at = len(self.reply)  # where it goes in the answer: a page that loaded the answer so far knows what it has
            self.reply += data
            self.last_text = self.reply
            self.on_event(self.id, "text", {"text": data, "at": at})
        elif kind == "api_error":
            # the vendor refused (no balance, a bad key, a rate limit): said and shown as this turn's answer, in the
            # window's words; Claude Code itself streams nothing then
            text = str(data.get("text") or "") + ("" if data.get("final") else "\n")
            text = ("\n" if self.reply and not self.reply.endswith("\n") else "") + text
            at = len(self.reply)
            self.reply += text
            self.last_text = self.reply
            if data.get("final"):
                self.api_error = str(data.get("why") or data.get("text") or "")
            elif self.engine == "native" and self.turn_log:
                t = self.store.get_turn(self.turn_log[-1]["turn"]) or {}
                self._put_in.append((len(text), len(t.get("tools") or []), len(t.get("thoughts") or [])))
            self.on_event(self.id, "text", {"text": text, "at": at})
        elif kind == "mark":
            # the engine's ids for the current turn (Claude Code prompt / last entry uuid, Codex turn id, Native turn id)
            if e := self._its_last():
                for k in ("prompt", "codex_turn", "native_turn"):
                    if data.get(k) and not e.get(k):
                        e[k] = data[k]
                if data.get("last"):
                    e["last"] = data["last"]
        elif kind == "tool":
            inp, new = data.get("input", {}), []
            inp = todos.read(str(data.get("name") or ""), inp) or inp
            if data.get("name") in FILE_TOOLS and self.turn_log:
                path = inp.get("file_path") or inp.get("notebook_path")
                e = self.turn_log[-1]
                for f in inp.get("files") or ([path] if path else []):
                    full = os.path.join(self.cwd, f)
                    if f not in e["files"] and not os.path.exists(full):
                        e.setdefault("created", set()).add(f)  # the tool call comes before it runs: a new file
                        new.append(f)
                    e["files"].add(f)
                    e.setdefault("at", {}).setdefault(f, full)
            detail = inp.get("command") or inp.get("file_path") or inp.get("path") or inp.get("query") or inp.get("pattern") \
                or inp.get("description") or inp.get("name") or inp.get("target") or inp.get("text") or inp.get("now") or ""
            if not detail and isinstance(inp.get("files"), list):
                detail = "、".join(re.split(r"[\\/]", str(f))[-1] for f in inp["files"])
            tool_id = str(data.get("id") or "")
            if self._records and self.store_turn:
                try:
                    self.store.record_tool_call(self.store_turn, tool_id=tool_id, name=str(data.get("name", "")),
                                                arguments=inp, at=len(self.reply), running=bool(tool_id), new=new)
                except Exception:
                    pass
            ev = {"name": data.get("name", ""), "detail": str(detail)[:120], "input": inp}
            if tool_id:
                ev["id"] = tool_id
            self.on_event(self.id, "tool", ev)
        elif kind == "tool_result":
            if self._records and self.store_turn and data.get("id"):
                try:
                    self.store.record_tool_call(self.store_turn, tool_id=str(data["id"]), name=str(data.get("name") or ""),
                                                arguments=data.get("input") or {}, output=str(data.get("output") or ""),
                                                ok=bool(data.get("ok", True)), duration_ms=int(data.get("duration_ms") or 0), wrote=self._wrote(str(data["id"])))
                except Exception:
                    log.debug("[%s] tool result not stored", self.id, exc_info=True)
            self.on_event(self.id, "tool_result", data)
        elif kind == "diff":
            self.on_event(self.id, "diff", data)
        elif kind == "done":
            if self.goes_on:
                self.goes_on, data = False, {**data, "status": "ok", "goes_on": True}
            status = "error" if self.api_error else data.get("status", "ok")
            message = str(data.get("message") or "")
            why = (self.api_error or why_failed(message, self.reply)) if status == "error" else ""
            own, self.progress = self.own, None
            last = why or own is not None and data.get("last") or last_sentence(message or self.reply)
            what = None if data.get("goes_on") else classify_done(status, message or self.reply if own is None else "")
            self._end_store_turn(self.reply or ("" if why else message), status, why, bool(data.get("goes_on")))
            if own is not None:
                with self._life:
                    self.own = None
                    if self.state != CLOSED:
                        self.state = own.was if own.was in (WAITING, DEAD) else IDLE
            else:
                self._over(WAITING if what == "needs_you" else IDLE)  # (one that ends after its process went away: the line stays dead, and reconnects)
            self.busy_since = None
            if self.turn_log:  # how the files this turn wrote look now: later edits by anyone else can be told apart
                e = self.turn_log[-1]
                e["hashes"] = {f: file_hash(os.path.join(self.cwd, f)) for f in e["files"]}
            if what and self.kind != "manager":  # the manager's replies are conversation, not news to keep
                self.post(what, last if what != "error" or self.api_error else f"出错了：{why[:80] or last}")
            more = {"why": why} if why else {}
            if data.get("api_status"):  # the vendor refused
                more["api_status"] = int(data["api_status"])
            if data.get("goes_on"):  # not the end of the work: it stops for what you have said meanwhile
                more["goes_on"] = True
            if own is not None:
                more.update({k: data[k] for k in ("news", "stopped") if data.get(k)}, own=True)
            self.on_event(self.id, "done", {"status": status, "last": last, "kind": what, **more})
        elif kind == "usage":
            # a turn of the service's own counts, but is no part of your last answer
            last = self.turn_log[-1]["turn"] if self.turn_log and not self.quiet else None
            self.on_event(self.id, "usage", {**data, "turn": data.get("turn", last)})
        elif kind in ("limits", "gated_result", "writing"):
            self.on_event(self.id, kind, data)
        elif kind == "rewind_failed":
            self.refused = True  # (its end comes next)
            self.on_event(self.id, "rewind_failed", data or {})
