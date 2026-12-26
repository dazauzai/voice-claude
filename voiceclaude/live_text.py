"""What you say, shown while you are saying it (边说边出字): the sound so far is recognized again every moment. That is only to be seen. What
is sent is the whole of it, recognized once more when you have finished, as ever (voice_loop.py).

The more sound, the longer a look takes: 0.08 s for twelve seconds of it on a fast computer, several times as long on a small one. So the
looks keep a distance that grows with what they cost, a slow computer is given less sound at once, what came before a pause is not looked at
again, and a long silence not at all."""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable

import numpy as np

from . import text as textmod
from .audio import BLOCK, SAMPLE_RATE, Said

log = logging.getLogger(__name__)

TICK = 0.1  # seconds between two glances at whether there is something new
EVERY = 0.4  # from the end of one look to the next, at least ...
REST = 3.0  # ... and this many times as long as the look took: about a quarter of the time goes into it, at most
TOO_LONG = 0.5  # seconds: a look that takes longer gets less sound the next time
LONGEST, SHORTEST = 12.0, 4.0  # seconds of sound that are looked at at once, at most
PAUSE = 0.5  # seconds of quiet: what was said before them stays as it was read then ...
SETTLES = 3.0  # ... when there is this much of it (a word or two are read better together with what follows) ...
OVER = 2.0  # ... or when it has been quiet for as long as this
ENOUGH = 0.2  # seconds of voice before there is anything to see: not for a cough
FAINT = 0.0008  # fainter than this is never a voice
GIVEN_UP = 15.0  # the whole sentence is still not recognized: what is shown does not stay for good
SHOWN = 200  # characters, the last ones

_blocks = lambda seconds: round(seconds * SAMPLE_RATE / BLOCK)
_seconds = lambda blocks: blocks * BLOCK / SAMPLE_RATE


class LiveText:
    """said() tells what is being said, or None; read() recognizes; right() puts the remembered words right (words.py); show() gets what is to
    be seen, "" when that is nothing any more."""

    def __init__(self, said: Callable[[], Said | None], read: Callable[[np.ndarray], str], show: Callable[[str], None],
                 right: Callable[[str], str] = str, clock: Callable[[], float] = time.monotonic):
        self.said, self.read, self.show, self.right, self.clock = said, read, show, right, clock
        self.shown = ""
        self.pace = 0.0  # seconds that a second of sound takes here
        self.closed = False
        self._lock = threading.Lock()  # never held while the voice side is asked anything
        self._somebody = threading.Event()
        self._until = 0.0  # > 0: you have finished, and the whole of it is being recognized; what is shown stays until then
        self._waiting = 0  # sentences that are being recognized: on a slow computer you may have said the next one by then
        self._begin(None)

    # ---------- told by the voice side ----------

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="live-text").start()

    def stop(self) -> None:
        self.closed = True
        self._somebody.set()

    def listening(self) -> None:
        """A block of sound has come in while you may be saying something."""
        self._somebody.set()

    def ended(self) -> None:
        """You have finished: the whole of it is being recognized now."""
        with self._lock:
            self._waiting += 1
            self._until = self.clock() + GIVEN_UP

    def over(self) -> None:
        """What you said is known, and shown in its own place."""
        with self._lock:
            self._waiting = max(0, self._waiting - 1)
            if self._until and not self._waiting:  # (otherwise you are saying something else by now, or have said it)
                self._clear()

    def dropped(self) -> None:
        """Not to be sent: the words go at once. (Of a sentence that is being recognized over() is told all the same.)"""
        with self._lock:
            self._clear()

    def _clear(self) -> None:
        self._until, self.whose = 0.0, None
        self._show("")

    # ---------- its own thread ----------

    def _run(self) -> None:
        while not self.closed:
            self._somebody.wait()
            self._somebody.clear()
            try:
                while not self.closed and self.step():
                    time.sleep(TICK)
            except Exception:
                log.exception("live text")
                with self._lock:
                    self._show("")
                time.sleep(5)
            time.sleep(TICK)

    def step(self) -> bool:
        """A look, when it is time for one. False: nobody is saying anything."""
        said = self.said()
        now = self.clock()
        with self._lock:
            if said is None:
                if now < self._until:
                    return True
                self._until, self._waiting = 0.0, 0
                self._begin(None)
                return False
            if said.whose is not self.whose:
                self._until = 0.0
                self._begin(said.whose)
        self._listen(said)
        news = self.loud > self._loud_then or self.quiet >= _blocks(PAUSE) and not self._to_the_end
        if self.loud - self._loud_before < _blocks(ENOUGH) or not news or now < self._due:
            return True
        if self.quiet >= _blocks(PAUSE / 2) and said.left < self.pace * max(SHORTEST, _seconds(len(said.sound) - self.first)):
            return True  # it would only keep the whole sentence waiting
        text = self._look(said.sound)
        with self._lock:
            if self.whose is said.whose and text is not None:
                self._show(text)
        return True

    def _begin(self, whose: list | None) -> None:
        self.whose = whose
        self.levels: list[float] = []
        self.voiced: list[bool] = []
        self.loud = self.quiet = 0  # blocks with a voice in them; blocks since the last one
        self.first = 0  # the block from which on it is looked at again; the words before it are settled
        self.settled, self._loud_before = "", 0  # and how many loud blocks are in it
        self._words, self._loud_then, self._to_the_end, self._due = "", 0, False, 0.0  # of the last look
        self._show("")

    def _show(self, text: str) -> None:
        if text != self.shown:
            self.shown = text
            self.show(text)

    def _listen(self, said: Said) -> None:
        gate = max(FAINT, said.gate)
        for block in said.sound[len(self.levels):]:
            self.levels.append(float(np.sqrt(np.mean(block * block))) if len(block) else 0.0)
            self.voiced.append(self.levels[-1] >= gate)
            self.loud, self.quiet = (self.loud + 1, 0) if self.voiced[-1] else (self.loud, self.quiet + 1)
        n = len(self.levels)
        if self.quiet >= _blocks(OVER) and self._to_the_end and self.loud == self._loud_then > self._loud_before:
            self._settle(self._words, n)
        if self.loud == self._loud_before:  # nothing but quiet since: with the next words only the last of it is read
            self.first = max(self.first, n - _blocks(PAUSE))

    def _look(self, sound: list[np.ndarray]) -> str | None:
        """What is to be seen now. None: you have finished meanwhile."""
        began = self.clock()
        end = len(sound) - max(0, self.quiet - _blocks(PAUSE))
        most = min(LONGEST, max(SHORTEST, TOO_LONG / self.pace)) if self.pace else LONGEST
        if _seconds(end - self.first) > most:  # no pause in it: cut where it is quietest, not in the last second, which is still being said
            cut = self._quietest(self.first + _blocks(most / 3), min(self.first + _blocks(most), end - _blocks(1.0)))
            self._settle(self._read(sound, self.first, cut).rstrip("。. "), cut)
            if self._until:
                return None
        words, too_much = "", _seconds(end - self.first) > most  # (then the rest is for the next look, which comes sooner)
        if not too_much:
            if self.loud - self._loud_before >= _blocks(ENOUGH):
                words = self._read(sound, self.first, end)
            self._words, self._loud_then, self._to_the_end = words, self.loud, self.quiet >= _blocks(PAUSE)
        text = presentable(self.right(joined(self.settled, words)))
        if not too_much and self._to_the_end and _seconds(end - self.first) >= SETTLES:
            self._settle(words, end)
        now = self.clock()
        self._due = now + max(EVERY, (1 if too_much else REST) * (now - began))
        return text

    def _read(self, sound: list[np.ndarray], first: int, end: int) -> str:
        began = self.clock()
        words = self.read(np.concatenate(sound[first:end]))
        self.pace = (self.clock() - began) / max(_seconds(end - first), SHORTEST)  # (a short piece takes as long as four seconds do, or nearly)
        return "" if a_noise(words) else words

    def _settle(self, words: str, upto: int) -> None:
        self.settled, self.first = joined(self.settled, words)[-2 * SHOWN:], upto
        self._loud_before = self.loud - sum(self.voiced[upto:])

    def _quietest(self, low: int, high: int) -> int:
        """The end of the quietest block in the quietest fifth of a second."""
        at = low + int(np.argmin(np.convolve(self.levels[low:high + 5], np.ones(6), "valid")))
        return at + int(np.argmin(self.levels[at:at + 6])) + 1


def joined(a: str, b: str) -> str:
    return a + (" " if a[-1:].isascii() and a[-1:].isalnum() and b[:1].isascii() and b[:1].isalnum() else "") + b


_NOISE = re.compile(r"[ぁ-ヿ가-힣ㄱ-ㆎ]{1,2}|[我哦]|i|he|oh|the|yeah|okay", re.I)


def a_noise(words: str) -> bool:
    """Is that all, it is what the recognizer makes of a breath, a key or a hum (checked with some hundred of them). A real 我 comes back with the next look."""
    t = words.strip("。.，,、 ")
    return textmod.is_filler(t) or bool(_NOISE.fullmatch(t))


def presentable(words: str) -> str:
    """Without the full stop that it puts after half a sentence, too."""
    return words.strip().rstrip("。.，,、 ")[-SHOWN:]
