"""The questions that wait for you, on the window's voice side (voice_loop.VoiceLoop): a step to allow, options to choose
from, a question in words. Each has its card from the moment it comes until it is answered or the service takes it back.
One at a time has the voice: it is read out, then listened to for ASK_SECONDS.

The question of the conversation in front keeps the voice after that, for that conversation can do nothing else. A key
then reads it out again instead of answering: pressed an hour later, it must not allow a step you have forgotten. A
question of another conversation gives the voice back, and its card waits.

You answer what you have heard last. A yes that you begin to say before the question is read out is none (nor a key pressed
then); when something else was read out after it, it is asked again; and it waits for what a 定时任务 has to say to be over
(voice_tasks.py).

Nothing here waits on a thread: the service's events and the window's tick (_tick_asks) move it along. A window provides,
each called with the lock held: _asked(ask), a question has come; _ask_heard(ask, text), what you said was neither yes
nor no; _ask_over(ask, given), it is answered, or (None) the service no longer waits."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import NamedTuple

import numpy as np

from . import audio, text as textmod
from .app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING
from .risk import LISTS

log = logging.getLogger("voiceclaude.app")  # the window's logger
ORDINALS = "一二三四五六七八九十"


@dataclass(eq=False)
class Ask:
    id: str  # the service's request
    question: str
    detail: str = ""
    kind: str = "approve"  # approve (yes or no) / choose (one of the options, or words) / question (words)
    line: str = ""  # the conversation that asks
    line_name: str = ""
    action: str = ""
    always: str = ""  # the words of 都允许 on this card; "" = not offered
    options: list[str] = field(default_factory=list)
    many: bool = False  # several options can be picked
    seconds: float = 0.0  # the service waits this long; 0 = until you answer
    expires: float = 0.0  # time.time() when it stops waiting
    heard: bool = False  # its turn to be read out has come
    begun: bool = False  # you hear it, or have heard it (or nothing is read out): from now on you answer it
    passed: float = 0.0  # time.monotonic() when something else began to be heard after it
    early: bool = False  # what you are saying was begun before you heard it, or after you heard something else
    front: bool = True  # its conversation was the one in front, when last looked at
    listening: bool = False  # it is being read out, or your answer is listened for
    until: float = 0.0  # time.monotonic() when that ends
    since: float = 0.0  # time.monotonic() when it got the voice
    unclear: int = 0  # answers in a row that were neither yes nor no

    @property
    def in_words(self) -> bool:
        """Your own words are an answer to it, and not only yes and no."""
        return self.kind != "approve" or self.action in LISTS

    @classmethod
    def of(cls, d: dict) -> Ask:
        """From the service's "ask" event (docs/protocol.md)."""
        seconds = float(d.get("seconds") or 0)
        words = {k: str(d.get(k) or "") for k in ("question", "detail", "line", "line_name", "action", "always")}
        return cls(id=str(d.get("request") or ""), kind=str(d.get("kind") or "approve"), many=bool(d.get("many")), seconds=seconds,
                   options=[str(o) for o in d.get("options") or []], expires=time.time() + seconds if seconds else 0.0, **words)

    def aloud(self) -> str:
        """As it is read out: of an option only its name, the card has the rest."""
        said = self.question if self.front else f"后台的{self.line_name}{'申请' if self.kind == 'approve' else '问你'}：{self.question}"
        if self.options:
            names = [re.split(r"[：:（(]", o, maxsplit=1)[0].strip() or o for o in self.options]
            said += ("" if said[-1:] in "？?。！!：:" else "：") + "；".join(f"第{ORDINALS[i]}，{n}" for i, n in enumerate(names[:len(ORDINALS)])) + "。"
        return said + ("可以多选。" if self.many else "")


class Given(NamedTuple):
    """Your answer."""
    yes: bool
    text: str = ""  # what goes along with it: your words, or what a no adds
    always: bool = False
    picked: tuple[int, ...] = ()
    via: str = "voice"  # voice / key / button / typed / stop (you stopped the conversation that asked)
    said: str = ""  # as it was heard or typed


class AsksMixin:
    ASK_SECONDS = 60  # a question is listened to for this long after it was read out, and after each unclear answer
    TOO_SOON = 0.6  # seconds: a click on 可以 that comes so soon after the question was meant for what was there before, as the second of two
    SENTENCE_SECONDS = 30  # what has gone on for longer is no sentence of yours but the room: it holds no question up

    def _init_asks(self) -> None:
        from .desktop_notice import DesktopNotice
        self.desktop_notice = DesktopNotice(self._desktop_answer)
        self.asks: dict[str, Ask] = {}  # every question that waits, oldest first
        self.approval: Ask | None = None  # the one that has the voice
        self._held_up = 0.0  # since when a question waits for the end of your sentence

    # ---------- from the service ----------

    def _desktop_answer(self, request: str, yes: bool) -> None:
        with self.lock:
            a = self.asks.get(request)
            if a and a.action == "background_desktop":
                self._settle(a, yes, via="popup")

    def _on_ask(self, data: dict) -> None:
        a = Ask.of(data)
        with self.lock:
            if not a.id or a.id in self.asks or self.daemon_gone:
                return
            a.front = self._in_front(a)
            a.heard = bool(data.get("again")) and not a.front  # it has waited since before this window: read out when you go there
            self.asks[a.id] = a
            self._asked(a)
            if a.action == "background_desktop":
                self.desktop_notice.post("ask", a)
        self._tick_asks()

    def _withdraw_ask(self, request: str) -> None:
        """The service no longer waits for this answer: its time ran out, or what asked was stopped."""
        with self.lock:
            a = self.asks.get(request)
            if a is not None:
                log.info("request %s withdrawn", request)
                self._close_ask(a, None)
                if self.approval is a:
                    self._let_go()

    # ---------- who has the voice ----------

    def _in_front(self, a: Ask) -> bool:
        return a.line in ("", self.client.active)

    def _ear(self, a: Ask) -> audio.Endpointer:
        """可以 / 不行 ends after a shorter silence than a sentence."""
        return self.answer_endpointer if a.kind == "approve" else self.endpointer

    def _tick_asks(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self.lock:
            a = self.approval
            if not self.ready or self.daemon_gone or not self.asks:
                return
            was_front = a is not None and a.front
            for x in self.asks.values():
                x.front = self._in_front(x)
            if a is not None:
                if not a.begun and a.listening and self.speaker.idle():  # it could not be read out
                    a.begun, a.passed = True, 0.0
                if was_front and not a.front:  # you went to another conversation
                    self._let_go()
                elif a.listening and (not self.speaker.idle() or self._ear(a).active):
                    a.until = now + self.ASK_SECONDS
                elif a.listening and now >= a.until:
                    self._stop_listening(a)
            nxt = self._next_ask()
            if nxt is None:
                self._let_go()
            elif ((nxt is not self.approval or not nxt.heard) and self._free_to_ask(now) and not self._news_on(now)
                    and not self._reminder_next(now)):
                self._give_voice(nxt, now)

    def _next_ask(self) -> Ask | None:
        """Lock held: the question that should have the voice. The one that is listened to keeps it, unless you have just
        asked for something yourself that asks back (it has a time limit). Then those you have not heard, the
        conversation in front's first; then the one that conversation waits with."""
        now = self.approval if self.approval is not None and self.approval.listening else None
        new = [a for a in self.asks.values() if not a.heard]
        limited = next((a for a in new if a.seconds), None)
        if now is not None and (now.seconds or limited is None):
            return now
        return (limited or next((a for a in new if self._in_front(a)), None) or next(iter(new), None)
                or next((a for a in self.asks.values() if self._in_front(a)), None))

    def _free_to_ask(self, now: float) -> bool:
        """Lock held: not in the middle of a sentence of yours: its first half would be lost, the rest taken for the answer."""
        talking = (self.transcribing or self.state in (BUSY, LISTENING) and self.endpointer.active
                   or self.approval is not None and self._ear(self.approval).active)
        if self.state == RECORDING or not talking:
            self._held_up = 0.0
            return self.state != RECORDING
        self._held_up = self._held_up or now
        return now - self._held_up > self.SENTENCE_SECONDS

    def _give_voice(self, a: Ask, now: float) -> None:
        """Lock held: this question is the one your keys and your voice answer from now on."""
        if a is not self.approval:
            self._hush()
            a.since = time.monotonic()
        self.approval, self.state = a, APPROVING
        self._held_up, self._listen_when_quiet, self.cut = 0.0, False, False
        self.player.duck(False)
        self._status("等你回答")
        if not a.heard:
            a.heard, a.begun, a.passed, a.unclear = True, not self._heard_aloud(), 0.0, 0
            self._listen_to_answer(a, now)
            self._read_out(a)

    def _read_out(self, a: Ask, text: str = "") -> None:
        self.speaker.say(text or a.aloud(), unless=lambda: not a.listening, how=self._heard(a))  # answered, or left: no word more of it

    @staticmethod
    def _heard(a: Ask) -> Callable[[str], None]:
        """For the voice: these words are about it."""
        def how(it_goes: str) -> None:
            if it_goes == "begins":
                a.begun, a.passed = True, 0.0
        return how

    def _too_early(self, a: Ask) -> bool:
        """Lock held: what you begin to say now is no answer to it: you have not heard it yet, or you have heard something else since,
        to its end or for a while."""
        return not a.begun or bool(a.passed) and (self.speaker.idle() or time.monotonic() - a.passed > 2)

    def _listen_to_answer(self, a: Ask, now: float) -> None:
        a.listening, a.until = True, now + self.ASK_SECONDS
        self._ear(a).reset()

    def _stop_listening(self, a: Ask) -> None:
        a.listening = False
        self._ear(a).reset()

    def _hush(self) -> None:
        """Lock held: no question has the voice. What the window does next is the caller's to say."""
        a, self.approval = self.approval, None
        if a is not None:
            self._stop_listening(a)
            self.endpointer.reset()  # an answer must not count as the start of a sentence

    def _let_go(self) -> None:
        """Lock held: the voice goes back to what was going on before the question."""
        self._hush()
        if self.state != APPROVING:
            return
        if self.turn_open or self.queued or not self.speaker.idle():
            self.state = BUSY
            self._status("思考中…" if self.turn_open else "在说…")
            self._send_queued()
            self._check_turn_finished()
        elif self.conversation:
            self._listen()
        else:
            self.state = IDLE
            self._status("空闲")

    # ---------- your answer ----------

    def _settle(self, a: Ask, yes: bool, text: str = "", *, always: bool = False, picked: Iterable[int] = (), via: str = "voice",
                said: str = "") -> None:
        """Lock held: you have answered. The card goes, the service hears it, and what was going on goes on."""
        self._close_ask(a, Given(yes, text, always and bool(a.always), tuple(picked), via, said))
        if self.approval is a:
            self._let_go()

    def _close_ask(self, a: Ask, given: Given | None) -> None:
        """Lock held."""
        if self.asks.pop(a.id, None) is None:
            return
        if a.action == "background_desktop":
            self.desktop_notice.post("close", a.id)
        self._ask_over(a, given)
        if given is not None:
            log.info("ask %s: yes=%s via=%s", a.action, given.yes, given.via)
            threading.Thread(target=self._send_answer, args=(a, given), daemon=True, name="answer").start()

    def _send_answer(self, a: Ask, given: Given) -> None:
        try:
            r = self.client.answer(a.id, given.yes, given.text, always=given.always, picked=list(given.picked))
        except Exception as e:
            log.warning("answer failed: %s", e)
            return
        if r.get("ok") is False and given.via != "stop":
            self._note(f"（{r.get('message')}）")

    def _refuse_asks(self) -> None:
        """Lock held: the turn in front is being stopped, and what it asked with it. The questions of other conversations
        wait on, without the voice."""
        for a in [a for a in self.asks.values() if self._in_front(a)]:
            self._close_ask(a, Given(False, via="stop"))
        self._hush()

    def _forget_asks(self) -> None:
        """Lock held: the service is gone, and nobody waits for an answer any more."""
        for a in list(self.asks.values()):
            self._close_ask(a, None)
        self._hush()

    def _press(self, yes: bool, via: str) -> bool:
        """Lock held: a key, or a button that stands for one, while a question has the voice. False: it says nothing to
        this question and does what it always does."""
        a = self.approval
        if a is None or yes and a.kind != "approve" and a.action != "plan":
            return False
        if yes and via == "button" and time.monotonic() - a.since < self.TOO_SOON:
            return True
        if a.action == "plan" and yes:  # …这样做吗？ is a question the yes key answers
            if via == "button" or a.listening and a.begun:
                self._answer_in_words(a, "就这么做", via)
            else:
                self._ask_again(a)
        elif a.kind != "approve":  # words: the talk key ends the sentence, or starts one
            utt = self._ear(a).finish()
            if utt is not None:
                threading.Thread(target=self._answer, args=(a, utt, a.early), daemon=True, name="hear-answer").start()
            elif self._too_early(a):
                self._ask_again(a)
            else:
                self.speaker.stop()
                self._listen_to_answer(a, time.monotonic())
                audio.tone("listen")
        elif via == "button" or a.listening and (a.begun or not yes):
            self._settle(a, yes, via=via)
        else:
            self._ask_again(a)
        return True

    def _ask_again(self, a: Ask) -> None:
        """Lock held: read out once more, and listened to; at once, whatever is being said."""
        self.speaker.stop()
        a.heard = False
        self._give_voice(a, time.monotonic())
        if self.speaker.quiet:  # 朗读 is off: it can be answered now all the same
            audio.tone("listen")

    def _answer(self, a: Ask, samples: np.ndarray, early: bool = False) -> None:
        """What you said to this question. By now another one may have the voice: that one was not meant."""
        try:
            raw = self.recognizer.transcribe(samples)
        except Exception:
            log.exception("asr failed")
            return
        text, plain = self._put_right(raw), self._put_right(raw, learned=False)
        if text != plain and (self._verdict(a, text) != self._verdict(a, plain) or a.options and textmod.choice(plain, a.options, a.many)):
            text = plain  # no remembered word makes a yes of a no, or another of the options of the one that was named
        log.info("spoken answer: %d chars", len(text))
        with self.lock:
            self._was_said(text, raw)  # (it may turn out to be a message)
            out = self._take_answer(a, text, early) if self.approval is a and text and not textmod.is_filler(text) else None
        if out:
            self._say(out)

    def _verdict(self, a: Ask, text: str) -> tuple:
        """What the program itself reads in an answer."""
        w = self._to_the_question(a, text)
        return textmod.yes_or_no(w), textmod.typed_answer(w), textmod.always(text), textmod.plan_words(text), textmod.plan_answer(text), \
            textmod.list_answer(w, deletes=a.action == "delete_files") if a.action in LISTS else None

    def _take_answer(self, a: Ask, text: str, early: bool = False):
        """Lock held. Returns a message to send, when it was no answer but one. early (_too_early): then it can only be a no (别删！, and
        of a list 合同留着: it is on the screen already), and the question is read out once more."""
        words = self._to_the_question(a, text)
        no = (textmod.list_answer(words, deletes=a.action == "delete_files") if a.action in LISTS else textmod.yes_or_no(words)) is False
        if self._for_reminder(text):
            return self._route(text)
        if early and a.kind == "approve" and not a.listening and textmod.typed_answer(words) is None:
            return self._route(text)
        if early and (a.kind != "approve" or not a.listening or not no):
            self._ask_heard(a, text)
            if a.begun:
                a.begun = False
                self._listen_to_answer(a, time.monotonic())
                self._read_out(a)
            return None
        if a.kind != "approve":
            self._answer_in_words(a, text, "voice")
            return None
        if textmod.fixed_phrase(text) == "progress":  # 做完了没: a question, and no 没
            return self._route(text)
        # long after the question, only a plain yes or no is one: the rest is a message, for the turn's end (连续对话)
        yes = textmod.list_answer(words, not a.listening, a.action == "delete_files") if a.action in LISTS else textmod.typed_answer(words) if not a.listening else \
            True if textmod.always(text) else False if textmod.plan_words(text) == "first" else textmod.yes_or_no(words)
        if yes == "wait":  # it takes a minute to read
            self._ask_heard(a, text)
            return None
        if yes is not None:
            self._settle(a, yes, "" if yes else textmod.beyond_no(text), always=yes and textmod.always(text), said=text)
            return None
        if not a.listening:
            return self._route(text)
        self._ask_heard(a, text)
        a.unclear += 1
        if a.unclear < 2:
            self._read_out(a, "可以，还是改哪里？" if a.action in LISTS else "可以，还是不行？")
            self._listen_to_answer(a, time.monotonic())
        else:
            self._stop_listening(a)
            self.speaker.say("没听清，先放着。", how=self._heard(a))
            self._tick_asks()
        return None

    @staticmethod
    def _to_the_question(a: Ask, text: str) -> str:
        """放回去吧 is a yes to 要把 a.txt 放回原处吗？"""
        return textmod.goes_back(text) if a.kind == "approve" and re.search("(?:放回原处|改回去|恢复原样)吗", a.question) else text

    def _answer_in_words(self, a: Ask, text: str, via: str) -> None:
        """Lock held: an option, by its number or its name, or an answer of your own."""
        if a.action == "plan" and textmod.plan_answer(text, late=via == "voice" and not a.listening) == "wait":
            self._ask_heard(a, text)  # 等一下，我看看: it takes a minute to read. Long after the question, 对对对 may be said to somebody else
            return
        self._settle(a, True, text, picked=textmod.choice(text, a.options, a.many) if a.options else (), via=via, said=text)

    def _type_answer(self, a: Ask, text: str) -> bool:
        """Lock held: typed to this question. False: it is no answer to it, but a message."""
        if self._for_reminder(text, typed=True):
            return False
        if a.kind != "approve":
            self._answer_in_words(a, text, "typed")
            return True
        words = self._to_the_question(a, text)
        yes = textmod.list_answer(words, deletes=a.action == "delete_files") if a.action in LISTS else textmod.typed_answer(words)
        if a.action in LISTS and yes in ("wait", None):
            self._ask_heard(a, text)
            return True
        if yes is None:
            return False
        self._settle(a, yes, "" if yes else textmod.beyond_no(text), always=yes and textmod.always(text), via="typed", said=text)
        return True
