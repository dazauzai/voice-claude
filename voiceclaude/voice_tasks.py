"""The window's side of 定时任务 (task_runs.py is the service's): the reminders that are up, and what the tasks have to say, read
out when there is room for it. A window provides _show_reminders() when it has cards for them, and _voice_coming().

What is heard last is what your next 好的 is for. So a question and what a task says never run into each other: a question comes
a moment after a task's words, and one that a reminder had to interrupt is read out again (voice_asks.py)."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from . import text as textmod
from .app_quit import BUSY, IDLE, LISTENING


def sentences(words: str) -> list[str]:
    splitter = textmod.SentenceSplitter()
    return splitter.feed(words) + splitter.flush()


@dataclass(eq=False)
class News:
    """What a task has to say: a reminder (it has a card), or a result."""
    words: list[str]  # its sentences
    card: dict | None = None
    rest: list[str] = field(default_factory=list)  # those that the voice has not been given yet
    since: float = 0.0  # a reminder that a question keeps waiting: since when
    began: float = 0.0  # time.monotonic() when it began to be heard, this time
    alone: bool = False  # nothing else was being read out as its turn came
    tries: int = 0
    cut: bool = False  # not read to its end, this time
    cuts: int = 0  # so often that happened in the middle

    def __post_init__(self):
        self.rest = list(self.words)

    @property
    def task(self) -> str:
        return str((self.card or {}).get("task") or "")


class TasksMixin:
    PAUSE = 2.0  # after the last word of a task: what you say then is for it
    QUIET = 8.0  # in 连续对话 a result waits until nothing was said for this long: you may be about to answer
    WAIT_FOR_ANSWER = 60.0  # a question that is listened to keeps a reminder waiting no longer than this

    def _init_tasks(self) -> None:
        self.reminders: dict[str, dict] = {}  # task -> its card, until 知道了
        self.tasks, self.next_task = dict.fromkeys(("all", "on", "bad", "closed", "ask_closed"), 0), 0.0  # Runs.state(); when the next is due
        self._to_say: list[News] = []  # reminders first; a result until its last sentence is with the voice
        self._saying: list[News] = []  # whose sentences are with the voice now, once for each
        self._unheard: set[str] = set()  # reminders nothing has been heard of yet
        self._heard_last: News | None = None  # what was read out last, when a task said it
        self._said_all, self._pause_until, self._busy_at = False, 0.0, 0.0
        self._read_live = ""  # the turn whose answer was read out as it came

    def _show_reminders(self) -> None:
        """The cards have changed."""

    def _voice_coming(self) -> bool:
        """The voice is still being loaded: what is to be said waits for it."""
        return False

    def _on_task(self, kind: str, data: dict) -> None:
        task = str(data.get("task") or "")
        with self.lock:
            if kind == "tasks_changed":
                self.tasks, self.next_task = {k: int(data.get(k) or 0) for k in self.tasks}, float(data.get("next") or 0)
                return
            if kind == "task_over":
                name, turn, words = str(data.get("line_name") or ""), data.get("turn"), str(data.get("text") or "").strip()
                words = f"{name}没做成：{data.get('why')}" if data.get("how") == "failed" else f"{name}：{words}" if words else f"{name}做完了。"
                if data.get("how") != "stopped" and (not turn or turn != self._read_live):
                    self._to_say.append(News(sentences(words)))
                    self._note(f"定时任务 · {words}")
                return
            self._to_say = [x for x in self._to_say if x.card is None or x.task != task]
            if kind == "remind_over":
                self.reminders.pop(task, None)
            else:
                self.reminders[task] = data
                self._unheard.add(task)
                x = News(sentences(f"提醒你：{str(data.get('text')).rstrip('。.')}。"), card=data)
                self._to_say.insert(sum(y.card is not None for y in self._to_say), x)
                self._note(f"提醒：{data.get('text')}（{data.get('time')}）。看到了就说「知道了」")
        self._show_reminders()

    # ---------- when it is read out ----------

    def _tick_tasks(self, now: float) -> None:
        with self.lock:
            if not self.ready or self.speaker is None:
                return
            self._news_on(now)  # (it looks at the clock when the last word was said)
            if (self.turn_open or self.queued or self.held or not self.speaker.idle() or self.state != IDLE
                    and not (self.state == LISTENING and self.conversation and not self.endpointer.active)):
                self._busy_at = now
            if not self._to_say or self._voice_coming():
                return
            if not self._heard_aloud():
                self._to_say.clear()
                self._unheard.clear()
                return
            x = self._to_say[0]
            if x in self._saying:  # a result: one sentence ahead of what is heard, so that something else can come in between
                if (len(self._saying) < 2 and self._free_to_ask(now) and self.approval is None and not self.turn_open and not self.queued
                        and all(a.heard for a in self.asks.values())):
                    self._hand_over(x)
            elif self._may_begin(x, now):
                self._begin(x)

    def _may_begin(self, x: News, now: float) -> bool:
        """Lock held. A result waits until nothing goes on. A reminder waits for the end of your sentence, and a while for your
        answer to the question you have just been asked."""
        if self._news_on(now):
            return False
        if x.card is None:
            return now - self._busy_at >= (self.QUIET if self.conversation else self.PAUSE)
        if not self._free_to_ask(now) or self._listen_when_quiet or self._wake_listen_until:  # (you have called it to say something)
            return False
        if self.approval is not None and self.approval.listening:
            x.since = x.since or now
            return now - x.since >= self.WAIT_FOR_ANSWER
        return True

    def _news_on(self, now: float) -> bool:
        """Lock held: a task's words are being read out, or were until a moment ago."""
        if self._said_all:
            self._said_all, self._pause_until = False, now + self.PAUSE
        return bool(self._saying) or now < self._pause_until

    def _reminder_next(self, now: float) -> bool:
        """Lock held: a question that is to be read out lets the reminders go first."""
        return (self.ready and bool(self._to_say) and self._to_say[0].card is not None and self._heard_aloud() and not self._voice_coming()
                and self._may_begin(self._to_say[0], now))

    def _begin(self, x: News) -> None:
        """Lock held. It is read out like an answer: the same keys and words end it, and on speakers it is not taken for your voice."""
        x.tries, x.began, x.cut, x.alone = x.tries + 1, 0.0, False, self.speaker.idle()
        self._held_up = 0.0
        a = self.approval
        if a is not None:  # what you say after a reminder is not for the question before it: that is asked again
            self._stop_listening(a)
            a.heard = a.begun = False
        elif self.state == IDLE or self.state == LISTENING and self.conversation:
            self.state = BUSY
            self._status("在说…")
        self._hand_over(x)
        if self.state == BUSY and self.speaker.idle():  # it would not say it
            self._check_turn_finished()

    def _hand_over(self, x: News) -> None:
        """Lock held: a reminder's sentences go to the voice, or a result's next two."""
        n = 2 - len(self._saying) if x.card is None else len(x.rest)
        now, x.rest = x.rest[:n], x.rest[n:]
        if not x.rest:
            self._to_say.remove(x)
        for s in now:
            self._saying.append(x)
            self.speaker.say(s, unless=(lambda: self.reminders.get(x.task) is not x.card) if x.card is not None else None,
                             how=lambda how: self._how_it_goes(x, how))

    def _how_it_goes(self, x: News, how: str) -> None:
        """The voice's threads: a sentence of it begins to be heard, is over, or is cut."""
        if how == "begins":
            x.began, self._heard_last = x.began or time.monotonic(), x
            self._unheard.discard(x.task)
            return
        with self.lock:
            self._saying.remove(x)
            x.cut = x.cut or how == "cut"
            if x.cut and x.card is None and x in self._to_say:
                self._to_say.remove(x)
            if x in self._saying:
                return
            self._said_all = self._said_all or not x.cut
            if x.cut and x.card is not None and self.reminders.get(x.task) is x.card:
                x.cuts += bool(x.began)
                if x.cuts < 2 and x.tries < 6:  # you began to speak, or stopped what was read before it: once more later
                    x.rest, x.since = list(x.words), 0.0
                    self._to_say.insert(0, x)

    def _no_news(self) -> None:
        """Lock held: 停, 别念了 and 打断 are for the tasks as well. Their results stay in the list; a reminder you have not heard a word
        of comes after a moment."""
        self._said_all = bool(self._saying or self._to_say)
        self._to_say = [x for x in self._to_say if x.card is not None]
        for x in self._saying:
            x.cuts += 2 * bool(x.began)

    def _end_news(self) -> bool:
        """Lock held: the talk key or ■, while nothing but a task is at it (or an answer that is all there): ends the reading only."""
        if not self._saying or self.turn_open or self.state != BUSY or self.transcribing:
            return False
        x = self._saying[0]
        if x.alone and not self.conversation and (not x.began or time.monotonic() - x.began < 0.7):
            self.speaker.stop()  # it began to talk in the moment you pressed the key to do so
            if x.card is None:
                self._to_say.insert(sum(y.card is not None for y in self._to_say), News(x.words))
            self._start_recording()
            return True
        self._no_news()
        self.speaker.stop()
        self._note("（打断）")
        self._after_turn()
        return True

    # ---------- 知道了 ----------

    def _for_reminder(self, text: str, typed: bool = False) -> bool:
        """Lock held: 知道了, to a reminder you have heard (typed: to one that is up), or to what a task has just said. To that
        also 好的 and 谢谢. No answer to a question that waits as well."""
        said, x = textmod.acknowledges(text), self._heard_last
        if said and not typed and x is not None and (x.card is None or self.reminders.get(x.task) is x.card):
            return True
        return said == "知道了" and any(typed or task not in self._unheard for task in self.reminders)

    def _got_it(self, typed: bool = False) -> None:
        """Lock held: puts away the reminders you have heard; typed before anything was read out, all that are up. A result that is still
        being read has been heard enough."""
        for task in [t for t in self.reminders if t not in self._unheard] or (list(self.reminders) if typed else []):
            threading.Thread(target=self._safe, args=(self.client.task, task, "seen"), daemon=True, name="got-it").start()
        x = self._heard_last
        if x is not None and x.card is None and x in self._saying:
            if x in self._to_say:
                self._to_say.remove(x)
            self.speaker.stop()
