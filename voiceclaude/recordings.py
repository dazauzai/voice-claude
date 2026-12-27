"""A recording or a video as text with times, made on this computer (录音、视频转成文字):

    python -m voiceclaude.recordings 周会.m4a

The text comes into the folder where you are, or the one of --out. The recording is only read. What is said is cut in the pauses, and each piece
becomes a line with its time. Until it is whole the file is called 周会（没转完）.txt: however it ends, what is in it by then stays."""
from __future__ import annotations

import argparse
import collections
import contextlib
import ctypes
import errno
import itertools
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, Iterator, TextIO

import numpy as np

from . import config, files, media, paths, testing, words
from .audio import BLOCK, SAMPLE_RATE
from .live_text import a_noise
from .moves import long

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
    """It ended before the end. path: what there is by then, None when there is nothing. over: another file would fare no better, or is not wanted."""

    def __init__(self, why: str, at: float, path: Path | None, over: bool = True):
        super().__init__(why)
        self.at, self.path, self.over = at, path, over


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


def clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02}:{s % 60:02}" if s >= 3600 else f"{s // 60:02}:{s % 60:02}"


def to_text(path: Path, folder: Path, detector, read: Callable[[np.ndarray], str], right: Callable[[str], str] = str,
            tell: Callable[[float, float], None] = lambda at, whole: None) -> tuple[Path, list[str]]:
    """The text file, and what is to be said about it. tell: (seconds that are done, seconds in all; 0: the file does not say).
    Raises media.Unreadable when there is nothing to be had from it, and Halfway."""
    with media.Sound(path) as sound:
        def told() -> Iterator[tuple[float, np.ndarray]]:
            for at, x in sound:
                tell(at, max(sound.seconds, at))
                yield at, x
        paper = _Paper(folder, path.stem.encode("utf-16-le", "surrogatepass")[:400].decode("utf-16-le", "ignore"))  # (Windows takes 255 of these at most)
        try:
            for at, said in lines(told(), detector, read, right):
                paper.add(f"[{clock(at)}] {said}")
            notes = about(sound)
            if not paper.lines:
                raise media.Unreadable("".join(["没有听到有人说话。", *notes]) if sound.end else "里面没有声音：可能没有录完整，或者坏了。")
            tell(sound.end, sound.end)
            made = paper.whole([f"{path.name}（{clock(max(sound.end, sound.seconds if sound.short else 0))}）", *notes])
            return made, notes + ([f"{Path(paper.f.name).name} 正被别的程序打开，没有删掉，里面的 {made.name} 都有。"] if paper.close() else [])
        except media.Unreadable:
            raise
        except KeyboardInterrupt:
            raise Halfway("停下了", sound.end, paper.kept()) from None
        except _NotStored as e:
            raise Halfway(f"文字存不进去：{e}", sound.end, paper.kept()) from e
        except Exception as e:
            raise Halfway(f"出错了（{e}）", sound.end, paper.kept(), over=False) from e
        finally:
            paper.close()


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
    """The text file. Every line is on the disk as soon as it is there."""

    def __init__(self, folder: Path, name: str) -> None:
        self.folder, self.name, self.lines = folder, name, []
        try:
            self.f = _new(folder, name + "（没转完）")
        except OSError as e:
            raise media.Unreadable(f"文字存不进 {folder.absolute()}：{_cannot(e) if os.path.isdir(long(folder)) else '没有这个文件夹'}。用 --out 换一个文件夹。") from None

    def add(self, line: str) -> None:
        try:
            self.f.write(line + "\n")
            self.f.flush()
        except OSError as e:
            raise _NotStored(_cannot(e)) from e
        self.lines.append(line)

    def whole(self, head: list[str]) -> Path:
        """Written anew under its own name, with what is only known at the end. The other one goes."""
        f = None
        try:
            f = _new(self.folder, self.name)
            with f:
                f.write("\n".join([*head, "", *self.lines, ""]))
        except BaseException as e:
            if f:
                with contextlib.suppress(OSError):
                    files.remove(Path(f.name))
            if isinstance(e, OSError):
                raise _NotStored(_cannot(e)) from e
            raise
        self.lines = []
        return Path(paths.plain(f.name))

    def kept(self) -> Path | None:
        """Where the unfinished one is, when there is something in it."""
        return self.close() if self.lines else None

    def close(self) -> Path | None:
        """It does not stay when it is empty, or there is a whole one. Where it is when it is there all the same."""
        with contextlib.suppress(OSError):
            self.f.close()
        if not self.lines:
            with contextlib.suppress(OSError):
                files.remove(Path(self.f.name))
        return Path(paths.plain(self.f.name)) if os.path.exists(self.f.name) else None


def _cannot(e: OSError) -> str:
    return "没有权限" if isinstance(e, PermissionError) else "磁盘满了" if e.errno == errno.ENOSPC else str(e.strerror or e)


def _new(folder: Path, name: str) -> TextIO:
    """A file that was not there before: 周会.txt, 周会 (2).txt ..."""
    for n in itertools.count(1):
        path = long(folder / (f"{name}.txt" if n == 1 else f"{name} ({n}).txt"))
        with contextlib.suppress(FileExistsError):
            if not os.path.isdir(path):
                return open(path, "x", encoding="utf-8", errors="replace")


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
        self.shown = False

    def __call__(self, at: float, whole: float) -> None:
        now = time.monotonic()
        if now - self.told < (0.3 if self.console else 30):
            return
        self.told = now
        left = (now - self.began) * (whole - at) / at if at > 0 and now - self.began > 3 else 0
        text = f"正在转文字 {clock(at)}" + (f" / {clock(whole)}" if whole > at else "") + (
            f"，还要约 {round(left / 60)} 分钟" if left >= 90 else f"，还要约 {max(1, round(left / 10)) * 10} 秒" if left else "")
        _say("\r" + text + " " * 24 if self.console else text, end="" if self.console else "\n")  # (as much as may have stood there and does not any more)
        self.shown = self.console

    def over(self) -> None:
        if self.shown:
            _say("")


def _aside() -> None:
    """What the user does meanwhile goes first: talking to voice-claude stays as quick as ever."""
    if not testing.under_test_runner():
        k = ctypes.WinDLL("kernel32")
        k.SetPriorityClass(ctypes.c_void_p(-1), 0x4000)  # this process; BELOW_NORMAL_PRIORITY_CLASS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voiceclaude.recordings", description="录音、视频转成带时间的文字，在这台电脑上转。")
    parser.add_argument("files", nargs="+", metavar="录音或视频", type=Path)
    parser.add_argument("--out", metavar="文件夹", type=Path, default=Path("."), help="文字文件放在哪里（默认：当前文件夹）")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # a console with an old code page
    from . import asr, audio
    if missing := [p.name for p in (asr.ASR_DIR, audio.VAD_MODEL) if not p.exists()]:
        _say(f"缺少语音模型：{'、'.join(missing)}。{paths.repair_hint()}，下载模型。", error=True)
        return 1
    try:
        given = config.load().replacements
    except Exception as e:  # edited by hand
        _say(f"配置文件有错误：{e}\n文件：{config.user_config_path()}", error=True)
        return 1
    _aside()
    ears = asr.Recognizer()
    all_of_them, failed = [p for given_one in args.files for p in _meant(given_one)], 0
    for n, path in enumerate(all_of_them, 1):
        _say(path.name)
        progress = _Progress()
        try:
            made, notes = to_text(path, args.out, audio.detector(QUIET, NO_PAUSE), ears.transcribe, lambda said: words.right(said, given), progress)
            progress.over()
            _say("\n".join([*notes, f"转好了：{made.absolute()}"]))
        except media.Unreadable as e:
            progress.over()
            failed += 1
            _say(f"没有转成：{e}", error=True)
        except Halfway as e:
            progress.over()
            failed += 1
            _say(f"{e}，转到 {clock(e.at)}。" + (f"已经转好的在：{e.path.absolute()}" if e.path else ""), error=True)
            if e.over:
                if rest := all_of_them[n:]:
                    _say(f"没有开始转的：{'、'.join(p.name for p in rest)}", error=True)
                break
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
