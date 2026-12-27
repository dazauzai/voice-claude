"""A recording or a video as text with times, made on this computer (录音、视频转成文字):

    python -m voiceclaude.recordings 周会.m4a 采访.mp4 培训\\*.mp3

One after the other; one that cannot be read does not keep the others waiting. The text comes into the folder where you are, or the one of --out. The
recording is only read. What is said is cut in the pauses, and each piece becomes a line with its time. Until it is whole the file is called
周会（没转完）.txt: however it ends, what is in it by then stays, and the same command once more goes on from there (heard.py).

With --worker the service gives it the work, one recording at a time, and hears how far it is (transcripts.py)."""
from __future__ import annotations

import signal
if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl+C right after Enter: it ends without a word, and not in the middle of an import with fifty lines

import argparse
import collections
import contextlib
import ctypes
import dataclasses
import errno
import glob
import itertools
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
from ctypes import wintypes
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable, Iterator

import numpy as np

from . import config, files, heard, media, paths, testing, words
from .audio import BLOCK, SAMPLE_RATE
from .live_text import a_noise
from .moves import long
from .transcripts import DONE, FAILED, HALF, MADE_BEFORE, NOT_BEGUN, STOPPED, Became, clock

LONGEST = 12.0  # seconds in a line, about: with 10 to 20 as many characters are wrong, and it takes as long
NO_PAUSE = 20.0  # as long as this without a pause: cut where it is quietest
BREAK = 0.8  # seconds of silence: a new line
QUIET = 0.3  # seconds without a voice until the detector says so ...
ONSET = 0.16  # ... and with one
LEAD = 0.3  # seconds that are heard before the first word
VOICE = 0.1  # as loud as this (the mean of a block) every voice is made for the detector, which does not hear those at the far end of the room: with one
MOST = 200.0  # near and two far away 3 characters in 10 were missing, and now 4 to 9 in 100 are wrong. (Fan, keyboard, music: still no words come of them.)
FADES = 0.3  # seconds until a louder voice is forgotten, more or less: with one, somebody far away who answers at once lost the first words
AGAIN = 1.0  # seconds that the detector hears again when it had to begin anew: until then it is deaf for up to half a second

_blocks = lambda seconds: round(seconds * SAMPLE_RATE / BLOCK)


class Halfway(Exception):
    """It ended before the end. at: so far it is done, in seconds. path: what there is of the text, None: nothing. again: another time it goes on from
    there. over: another file would fare no better, or is not wanted."""

    def __init__(self, why: str, at: float, path: Path | None, again: bool = False, over: bool = True):
        super().__init__(why)
        self.at, self.path, self.again, self.over = at, path, again, over


ANOTHER = "用 --out 换一个文件夹。"


class Hopeless(media.Unreadable):
    """The folder takes no text, or the speech model is damaged: another file would fare no better. so: what is to be done about it, at the command."""

    def __init__(self, why: str, so: str = ""):
        super().__init__(why)
        self.so = so


class Cutter:
    """What is said, in pieces of up to LONGEST seconds: (when, sound)."""

    def __init__(self, detector) -> None:
        self.detector = detector  # audio.detector
        self.rest = np.zeros(0, np.float32)  # less than a block
        self.blocks: list[np.ndarray] = []  # the piece that is being said, or the last moment before one
        self.times: list[float] = []
        self.voiced: list[bool] = []
        self.last = -1  # the last block with a voice in it
        self.loud = 0.0  # the loudest of the last seconds
        self.middle = 0.0  # what they swing around
        self.heard: collections.deque[np.ndarray] = collections.deque(maxlen=_blocks(AGAIN))  # by the detector

    def add(self, at: float, x: np.ndarray) -> Iterator[tuple[float, np.ndarray]]:
        if self.times and at - self.times[-1] > BREAK:  # the file has nothing in between
            yield from self.end()
        x, at = np.concatenate((self.rest, x)), at - len(self.rest) / SAMPLE_RATE
        whole = len(x) // BLOCK * BLOCK
        self.rest = x[whole:]
        for i in range(0, whole, BLOCK):
            yield from self._block(at + i / SAMPLE_RATE, x[i:i + BLOCK])

    def end(self) -> Iterator[tuple[float, np.ndarray]]:
        if self.last >= 0:
            yield self._cut(len(self.blocks))
        self.rest = self.rest[:0]
        self._forget(len(self.blocks))
        self.detector.reset()

    def _block(self, at: float, block: np.ndarray) -> Iterator[tuple[float, np.ndarray]]:
        self.middle += (float(block.mean()) - self.middle) * (BLOCK / SAMPLE_RATE / FADES if self.voiced else 1)  # (some recorders add a constant)
        wave = block - self.middle
        self.loud = max(float(np.sqrt(np.mean(wave * wave))), self.loud * (1 - BLOCK / SAMPLE_RATE / FADES))
        self.heard.append(np.clip(wave * min(MOST, VOICE / (self.loud or 1.0)), -1, 1))  # what is much too loud it does not hear either. (The recognizer minds neither)
        self.detector.accept_waveform(self.heard[-1])
        while not self.detector.empty():  # only what it says of this moment is wanted
            self.detector.pop()
        self.blocks.append(block)
        self.times.append(at)
        self.voiced.append(self.detector.is_speech_detected())
        n = len(self.blocks)
        if self.voiced[-1]:
            self.last = n - 1
        if self.last < 0:
            self._forget(n - _blocks(LEAD))
        elif n - 1 - self.last >= _blocks(BREAK - QUIET):
            yield self._cut(self.last + 1)
        elif n >= _blocks(LONGEST):
            if where := self._pause():
                yield self._cut(where)
            elif n >= _blocks(NO_PAUSE):
                yield self._cut(self._quietest())
                self.detector.reset()  # it would go on collecting until there is a pause
                for wave in self.heard:
                    self.detector.accept_waveform(wave)

    def _cut(self, where: int) -> tuple[float, np.ndarray]:
        first = self.voiced.index(True)
        piece = self.times[max(0, first - _blocks(ONSET))], np.concatenate(self.blocks[max(0, first - _blocks(LEAD)):where])
        self._forget(where)
        return piece

    def _forget(self, n: int) -> None:
        for each in (self.blocks, self.times, self.voiced):
            del each[:max(0, n)]
        self.last = max((i for i, voice in enumerate(self.voiced) if voice), default=-1)

    def _pause(self) -> int:
        """The middle of the longest pause in the second half; 0: there is none."""
        n, best = len(self.blocks), (0, 0)
        for voice, run in itertools.groupby(range(n // 2, n), self.voiced.__getitem__):
            if not voice:
                run = list(run)
                best = max(best, (len(run), run[0]))
        if not best[0]:
            return 0
        size, first = best
        where = first + (size - _blocks(QUIET) - _blocks(ONSET)) // 2  # (it began QUIET before the detector said so, and ended ONSET before)
        self.voiced[where:first] = [False] * (first - where)
        return where

    def _quietest(self) -> int:
        low, high = len(self.blocks) * 2 // 3, len(self.blocks) - _blocks(0.5)
        loud = np.convolve([float(np.dot(b, b)) for b in self.blocks[low:high]], np.ones(6), "valid")
        return low + int(np.argmin(loud)) + 3


def lines(sound: Iterable[tuple[float, np.ndarray]], detector, read: Callable[[np.ndarray], str], right: Callable[[str], str] = str) -> Iterator[tuple[float, str]]:
    """What is said, with the seconds at which it begins."""
    cutter = Cutter(detector)

    def pieces() -> Iterator[tuple[float, np.ndarray]]:
        for at, x in sound:
            yield from cutter.add(at, x)
        yield from cutter.end()
    for at, x in pieces():
        said = right(read(x)).strip()
        if not a_noise(said) or re.fullmatch("(okay|yeah)[.。]?", said, re.I):  # (somebody agrees. Live it comes back with the next look)
            yield at, said


def to_text(path: Path, folder: Path, detector, read: Callable[[np.ndarray], str], right: Callable[[str], str] = str,
            tell: Callable[[float, float, float], None] = lambda at, whole, before: None) -> tuple[Path, list[str] | None]:
    """The text file, and what is to be said about it; None: it was made before, and nothing was done now. tell: (seconds that are read, seconds in all, 0:
    the file does not say; seconds that were done the last time: up to there nothing is heard again). Raises media.Unreadable when there is nothing to be
    had from it, and Halfway."""
    with heard.Heard(path) as before:
        if text := before.made_before(folder):
            return text, None
        with media.Sound(path) as sound:
            def told() -> Iterator[tuple[float, np.ndarray]]:
                for at, x in sound:
                    tell(at, max(sound.seconds, at), before.at)
                    yield at, x
                if sound.short and not _ends_there(path, sound.end, lambda: tell(sound.end, max(sound.seconds, sound.end), before.at)):  # (what was being said just then is not taken for a whole sentence)
                    raise halfway("读不到这个文件了", over=False)

            def halfway(why: str, over: bool = True) -> Halfway:
                return Halfway(why, before.done, paper.kept(), before.kept, over)
            paper = _Paper(folder, path.stem.encode("utf-16-le", "surrogatepass")[:400].decode("utf-16-le", "ignore"), before)  # (Windows takes 255 of these at most)
            try:
                for at, said in lines(told(), detector, lambda x: before.hear(x, sound.end, read), right):
                    paper.add(f"[{clock(at)}] {said}")
                notes = about(sound)
                if not paper.lines:
                    before.through(None)
                    raise media.Unreadable("".join(["没有听到有人说话。", *notes]) if sound.end else "里面没有声音：可能没有录完整，或者坏了。")
                tell(sound.end, sound.end, before.at)
                made = paper.whole([f"{path.name}（{clock(max(sound.end, sound.seconds if sound.short else 0))}）", *notes])
                notes += paper.left()
                before.through(made)  # (the last thing: killed before it, the next time all of this is found as it is)
                return made, notes
            except (media.Unreadable, Halfway):
                raise
            except KeyboardInterrupt:
                raise halfway("停下了") from None
            except _NotStored as e:
                raise halfway(f"文字存不进去：{e}") from e
            except Exception as e:
                raise halfway(f"出错了（{e}）", over=False) from e
            finally:
                paper.close()


def _ends_there(path: Path, end: float, still: Callable[[], None]) -> bool:
    """It broke off. Half a recording does that at the same place every time; one on a stick that was pulled out, or on a network that was away for a moment,
    is gone now or goes on. still: called all the while (it may be stopped)."""
    with contextlib.suppress(media.Unreadable), media.Sound(path) as again:
        return not any(still() or again.end > end + 1 for _ in again) and again.end > end - 1
    return False


def about(sound: media.Sound) -> list[str]:
    """What somebody who reads the text has to know of the file."""
    out = [f"文件里有 {sound.tracks} 条声音，转的是第 1 条。"] if sound.tracks > 1 else []
    out += [f"{clock(a)} 到 {clock(b)} 没有声音，文件这里可能坏了。" for a, b in sound.holes[:5]]
    if len(sound.holes) > 5:
        out.append(f"这样的地方还有 {len(sound.holes) - 5} 处。")
    if sound.lost >= media.HOLE and not sound.holes:
        out.append(f"文件里约有 {round(sound.lost)} 秒坏了，那以后的时间会偏早。")
    if sound.short:
        out.append(f"只读到 {clock(sound.end)}" + (f"，文件标着 {clock(sound.seconds)}" if sound.seconds > sound.end else "") + "：可能没有下载完，或者坏了。")
    return out


class _NotStored(Exception):
    """Why the text could not be saved."""


class _Paper:
    """The text file. Every line is on the disk as soon as it is there. While what was heard the last time comes again, the text of the last time is the best
    there is: nothing is written until there is something new. That goes into the same file, unless somebody has changed it: then into another one."""

    def __init__(self, folder: Path, name: str, before: heard.Heard) -> None:
        self.folder, self.name, self.before = folder, name, before
        self.lines: list[str] = []
        self.old = next((p for p in reversed(before.texts) if os.path.isfile(long(p))), None)  # that of the last time. It may lie in another folder
        self.begun = False  # self.lines is what is in the file
        self.made: Path | None = None  # the whole one
        try:
            self.f = self._old() or self._new()  # (at once: a folder that takes none is told before the work)
        except OSError as e:
            raise Hopeless(f"文字存不进 {folder.absolute()}：{_cannot(e) if os.path.isdir(long(folder)) else '没有这个文件夹'}。", ANOTHER) from None

    def _old(self) -> BinaryIO | None:
        with contextlib.suppress(OSError):  # it is open in Word
            if self.old and paths.real(self.old.parent) == paths.real(self.folder):
                return open(long(self.old), "r+b", opener=_at_its_end)
        return None

    def _new(self) -> BinaryIO:
        f = _new(self.folder, self.name + "（没转完）")
        self.before.text_in(Path(paths.plain(f.name)))
        return f

    def add(self, line: str) -> None:
        self.lines.append(line)
        if self.before.again:
            return
        try:
            if self.begun:
                self.f.write(_bytes([line]))
            else:
                self._begin(_bytes(self.lines))
            self.f.flush()
        except OSError as e:
            raise _NotStored(_cannot(e)) from e

    def _begin(self, text: bytes) -> None:
        there = self.f.read().rstrip(b"\0")  # (zeros: the power went)
        if not text.startswith(there):  # not what we have written
            self.f.close()
            self.f, there = self._new(), b""
        self.f.truncate(len(there))
        self.f.write(text[len(there):])
        self.begun = True

    def whole(self, head: list[str]) -> Path:
        """Written anew under its own name, with what is only known at the end."""
        text, f = _bytes([*head, "", *self.lines]), None
        if self.before.again and (there := _there(self.folder, self.name, text)):  # all of it was heard the last time: killed before its text was noted
            self.made = there
            return there
        try:
            f = _new(self.folder, self.name)
            with f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())  # it is really there before the others go
        except BaseException as e:
            if f:
                with contextlib.suppress(OSError):
                    files.remove(Path(f.name))
            if isinstance(e, OSError):
                raise _NotStored(_cannot(e)) from e
            raise
        self.made = Path(paths.plain(f.name))
        return self.made

    def left(self) -> list[str]:
        """The unfinished ones go when all that is in them is in the whole one. What is to be said of one that stays."""
        self.close()
        text, said = _bytes(self.lines), []
        for p in dict.fromkeys(self.before.texts):
            try:
                if not files.remove_if(Path(long(p)), lambda there: text.startswith(there.rstrip(b"\0"))):
                    said.append(f"{p} 和这次的不一样，没有删掉。")
            except FileNotFoundError:
                pass
            except OSError:
                said.append(f"{p} 没能删掉，可能正被别的程序打开。")
        for p in Path(long(self.folder, always=True)).glob(glob.escape(self.name) + "（没转完）*.txt"):  # of a time that is forgotten by now
            with contextlib.suppress(OSError):
                if heard.UNFINISHED.fullmatch(p.name) and (there := p.read_bytes().rstrip(b"\0")) and text.startswith(there):
                    p.unlink()
        return said

    def kept(self) -> Path | None:
        """Where there is something of the text."""
        self.close()
        return next((p for p in (self.made, Path(paths.plain(self.f.name)), self.old) if p and os.path.isfile(long(p))), None)

    def close(self) -> None:
        """An empty one does not stay."""
        with contextlib.suppress(OSError):
            self.f.close()
        with contextlib.suppress(OSError):
            if not os.path.getsize(self.f.name):
                files.remove_if(Path(self.f.name), lambda there: not there)


def _bytes(lines: list[str]) -> bytes:
    return "".join(line + os.linesep for line in lines).encode("utf-8", "replace")


def _at_its_end(path: str, flags: int) -> int:
    """For open(): somebody may put something right in the unfinished text and save it. What comes then is added to that, and not written into it."""
    return os.open(path, flags | os.O_APPEND, 0o666)


def _cannot(e: OSError) -> str:
    return "没有权限" if isinstance(e, PermissionError) else "磁盘满了" if e.errno == errno.ENOSPC else str(e.strerror or e)


def _names(folder: Path, name: str) -> Iterator[str]:
    """周会.txt, 周会 (2).txt ..."""
    for n in itertools.count(1):
        yield long(folder / (f"{name}.txt" if n == 1 else f"{name} ({n}).txt"))


def _there(folder: Path, name: str, text: bytes) -> Path | None:
    """The very same."""
    for path in itertools.takewhile(os.path.exists, _names(folder, name)):
        with contextlib.suppress(OSError):
            if os.path.getsize(path) == len(text) and Path(path).read_bytes() == text:
                return Path(paths.plain(path))
    return None


def _new(folder: Path, name: str) -> BinaryIO:
    """A file that was not there before."""
    for path in _names(folder, name):
        with contextlib.suppress(FileExistsError):
            if not os.path.isdir(path):
                return open(path, "x+b", opener=_at_its_end)


# ---------- one after the other ----------

class Work:
    """The speech model stays from one recording to the next."""

    def __init__(self) -> None:
        self.ears = None

    def missing(self) -> str:
        """The models that are not there, and what to do about it."""
        from . import asr, audio
        some = [p.name for p in (asr.ASR_DIR, audio.VAD_MODEL) if not p.exists()]
        return f"缺少语音模型：{'、'.join(some)}。{paths.repair_hint()}，下载模型。" if some else ""

    def do(self, path: Path, folder: Path, replacements: dict[str, str], tell: Callable[[float, float, float], None], look: Callable[[], None] = lambda: None) -> Became:
        """look: called before a piece is heard. It and tell may raise KeyboardInterrupt: then this one is stopped."""
        from . import asr, audio
        self.ears = self.ears or asr.Recognizer()

        def read(x: np.ndarray) -> str:
            look()
            _model(asr.ASR_DIR, self.ears.get)
            return self.ears.transcribe(x)
        try:
            detector = _model(audio.VAD_MODEL, lambda: audio.detector(QUIET, NO_PAUSE))
            text, notes = to_text(path, folder, detector, read, lambda said: words.right(said, replacements), tell)
            return Became(MADE_BEFORE, str(text)) if notes is None else Became(DONE, str(text.absolute()), notes=notes)
        except Hopeless as e:
            return Became(FAILED, why=str(e), so=e.so, over=True)
        except media.Unreadable as e:
            return Became(FAILED, why=str(e))
        except Halfway as e:
            return Became(HALF, str(e.path.absolute()) if e.path else "", str(e), at=e.at, again=e.again, over=e.over)
        except KeyboardInterrupt:  # before it had begun
            return Became(HALF, why=STOPPED, over=True)


# ---------- for the service ----------

class _Orders:
    """What the service says, a line each. (Nobody waits for it in a thread of its own: while one reads from the pipe, some of the libraries that are loaded here
    would wait for that to end.)"""

    def __init__(self, fd: int) -> None:
        import msvcrt
        self.fd, self.rest, self.pipe = fd, b"", msvcrt.get_osfhandle(fd)
        self.peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        self.peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]

    def next(self) -> dict[str, Any] | None:
        """Waits for it. None: the service is gone."""
        while b"\n" not in self.rest:
            if not (more := os.read(self.fd, 1 << 16)):
                return None
            self.rest += more
        line, _, self.rest = self.rest.partition(b"\n")
        return json.loads(line)

    def look(self) -> None:
        """Raises KeyboardInterrupt when it says something in the middle of a recording, or is gone: this one is to be stopped."""
        there = wintypes.DWORD()
        if self.rest or not self.peek(self.pipe, None, 0, None, ctypes.byref(there), None) or there.value:
            self.next()
            raise KeyboardInterrupt


def work() -> int:
    """Orders come in as {"path", "out", "again"}, one at a time, and {} for: stop. To each it says {"key"}, how far it is, and {"became"}."""
    out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)  # whatever else is said in here is no answer
    say = lambda **what: out.write(json.dumps(what, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
    orders, its = _Orders(0), Work()
    _aside()
    while (order := orders.next()) is not None:
        if not order:  # it was done before that came
            continue
        path, folder, far = Path(order["path"]), Path(order["out"]), _Far(orders.look, say)
        try:
            with contextlib.suppress(OSError):  # (media.Sound says what is the matter)
                say(key=heard.key(path))
            if why := its.missing():
                raise Hopeless(why)
            replacements = _settings().replacements
            if order.get("again"):
                heard.forget(path, folder)
            became = its.do(path, folder, replacements, far, orders.look)
        except Hopeless as e:
            became = Became(FAILED, why=str(e), over=True)
        except Exception as e:
            say(trace=traceback.format_exc()[-3000:])
            became = Became(FAILED, why=f"出错了（{e}）。")
        say(became={k: v for k, v in dataclasses.asdict(became).items() if k not in ("path", "key")} | {"whole": far.whole})
    return 0


class _Far:
    """How far it is, twice a second."""

    def __init__(self, look: Callable[[], None], say: Callable[..., Any]) -> None:
        self.look, self.say, self.told, self.whole = look, say, 0.0, 0.0

    def __call__(self, at: float, whole: float, before: float) -> None:
        self.look()
        self.whole = whole
        if time.monotonic() - self.told >= 0.5:
            self.told = time.monotonic()
            self.say(at=at, whole=whole, before=before)


# ---------- the command ----------

def _say(text: str, error: bool = False, end: str = "\n") -> None:
    """It goes on when nobody reads this any more (| head), and where there is no console at all: what counts is the text file."""
    stream = sys.stderr if error else sys.stdout
    try:
        print(text, end=end, file=stream, flush=True)
    except OSError:
        with open(os.devnull, "w") as nowhere:
            os.dup2(nowhere.fileno(), stream.fileno())  # (Python tries again at the end, and would complain)


def _meant(path: Path) -> list[Path]:
    """Windows leaves *.m4a to the program."""
    if "*" not in path.name and "?" not in path.name:
        return [path]
    return sorted(Path(paths.plain(p)) for p in Path(long(path.parent, always=True)).glob(path.name.replace("[", "[[]"))) or [path]


class _Progress:
    """正在转文字 12:30 / 58:12，还要约 40 秒: in one line of a console; elsewhere a line every half minute."""

    def __init__(self) -> None:
        self.console = bool(sys.stdout and sys.stdout.isatty())
        self.began = self.told = time.monotonic()
        self.first = 0.0  # seconds that were done when it began
        self.shown = self.goes_on = False
        self.width = 0  # of the line that stands there

    def __call__(self, at: float, whole: float, before: float) -> None:
        now = time.monotonic()
        if before and not self.goes_on:
            _say(f"上次转到 {clock(before)}，接着转。")
            self.goes_on = True
        if at < before:  # much quicker than what comes then
            self.began, self.first = now, before
        if now - self.told < (0.3 if self.console else 30):
            return
        self.told = now
        done = at - self.first
        left = (now - self.began) * (whole - at) / done if done > 0 and now - self.began > 3 else 0
        text = f"正在接上 {clock(at)} / {clock(before)}" if at < before else f"正在转文字 {clock(at)}" + (f" / {clock(whole)}" if whole > at else "") + (
            f"，还要约 {round(left / 60)} 分钟" if left >= 90 else f"，还要约 {max(1, round(left / 10)) * 10} 秒" if left else "")
        width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
        _say("\r" + text + " " * (self.width - width) if self.console else text, end="" if self.console else "\n")
        self.shown, self.width = self.console, width

    def over(self) -> None:
        if self.shown:
            _say("")


def _aside() -> None:
    """What the user does meanwhile goes first: talking to voice-claude stays as quick as ever."""
    if not testing.under_test_runner():
        k = ctypes.WinDLL("kernel32")
        k.SetPriorityClass(ctypes.c_void_p(-1), 0x4000)  # this process; BELOW_NORMAL_PRIORITY_CLASS


@contextlib.contextmanager
def _staying_awake(wanted: bool) -> Iterator[None]:
    """The computer does not go to sleep by itself before the last one is done."""
    from . import awake
    over = threading.Event()
    threading.Thread(target=awake.Awake(lambda: ["转文字"], lambda: wanted).run, args=(over,), daemon=True, name="awake").start()
    try:
        yield
    finally:
        over.set()


def _model(there: Path, load: Callable[[], Any]) -> Any:
    try:
        return load()
    except Exception as e:  # half a download
        raise Hopeless(f"语音模型坏了（{e}）。删掉 {there}，{paths.repair_hint()}，下载模型。") from e


def _settings() -> config.Config:
    try:
        return config.load()
    except Exception as e:  # edited by hand
        raise Hopeless(f"配置文件有错误：{e}\n文件：{config.user_config_path()}") from e


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # a console with an old code page
    parser = argparse.ArgumentParser(prog="python -m voiceclaude.recordings", description="录音、视频转成带时间的文字，在这台电脑上转。中途停下的，再运行一次就接着转。")
    parser.add_argument("files", nargs="*", metavar="录音或视频", type=Path, help="可以给几个，一个一个转")
    parser.add_argument("--out", metavar="文件夹", type=Path, default=Path("."), help="文字文件放在哪里（默认：当前文件夹）")
    parser.add_argument("--again", action="store_true", help="以前转过的也重新转")
    args = parser.parse_intermixed_args(argv)  # (one more file after --out)
    if any('"' in str(p) for p in (*args.files, args.out)):  # "D:\我的 录音\": Windows takes \" for a quotation mark in the name, and all that follows too
        _say("引号没有配上：文件夹名最后的 \\ 去掉再试。", error=True)
        return 2
    if not args.files:
        _say("没有写要转哪个文件。例如：python -m voiceclaude.recordings 周会.m4a", error=True)
        return 2
    its = Work()
    if missing := its.missing():
        _say(missing, error=True)
        return 1
    try:
        settings = _settings()
    except Hopeless as e:
        _say(str(e), error=True)
        return 1
    _aside()
    real = paths.Real()
    each: dict[str, Path] = {}
    for path in (p for given in args.files for p in _meant(given)):
        each.setdefault(real.at(path), path)
    queue, called = list(each.values()), collections.Counter(p.name for p in each.values())
    name = lambda p: p.name if called[p.name] == 1 else str(p)  # two folders, and 001.wav in both
    became = {kind: [] for kind in (DONE, MADE_BEFORE, HALF, FAILED, NOT_BEGUN)}  # which, and what was said of it
    if args.again:  # (from here on it is a job like any other: stopped, it goes on without --again)
        for path in queue:
            heard.forget(path, args.out)

    def one(path: Path) -> tuple[str, str, bool]:
        """What became of it, what there is to say, and whether the next one may come."""
        progress = _Progress()
        try:
            its_ = its.do(path, args.out, settings.replacements, progress)
        finally:
            progress.over()
        said = "\n".join([its_.text, *its_.notes]) if its_.kind in (DONE, MADE_BEFORE) else its_.why + its_.so
        if its_.kind == HALF:
            said += (f"，转到 {clock(its_.at)}" if its_.at is not None else "") + "。" + ("去掉 --again " * args.again + "再运行一次，从这里接着转。" if its_.again else "")
            said += f"\n已经转好的在：{its_.text}" if its_.text else ""
        return its_.kind, said, not its_.over
    with _staying_awake(settings.keep_awake):
        for n, path in enumerate(queue, 1):
            _say(path.name if len(queue) == 1 else f"{n}/{len(queue)} {name(path)}")
            kind, said, on = one(path)
            became[kind].append((name(path), said))
            _say(f"{kind}：{said}", error=kind.startswith("没"))
            if not on:
                became[NOT_BEGUN] = [(name(p), "") for p in queue[n:]]
                break
    heard.clear()  # (now, and not before: who comes back on the eighth day finds it all the same)
    if len(queue) > 1:
        _say("")
        for kind, ones in became.items():
            if kind in (HALF, FAILED):
                for which, said in ones:
                    _say(f"{kind}：{which}。{said.splitlines()[0]}")
            elif ones:
                _say(f"{kind} {len(ones)} 个：{'、'.join(which for which, _ in ones)}")
                for which, said in ones:
                    for note in said.splitlines()[1:]:  # half a download is among them
                        _say(f"注意：{which}。{note}")
    return 1 if any(ones for kind, ones in became.items() if kind.startswith("没")) else 0


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.default_int_handler)
    logging.getLogger("voiceclaude").addHandler(logging.NullHandler())  # on the screen there is only what is meant for the user
    try:
        code = work() if sys.argv[1:] == ["--worker"] else main()
    except KeyboardInterrupt:  # between two of them
        _say("停下了。", error=True)
        code = 1
    sys.exit(code)
