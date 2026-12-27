"""What was heard of a recording, for as long as its text is not whole: after a stop, a crash or a power cut only the rest is heard (接着转).

Nobody has to find the place again. The sound is read and cut from the beginning once more, which takes a fifth of the time or less, and what is known
is not heard again: known by the very sound of a piece, so that nothing can be missing or be there twice, and the text is the one that comes out in one go.

In ~/.voice-claude/recordings: <key>.jsonl, what was heard of a recording; once its text is there, <key>-….json, only where that is, so that nobody waits
for the same recording twice."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import files, paths
from .moves import long

if TYPE_CHECKING:  # (the service clears up in here too, and has no use for numpy)
    import numpy as np

DAYS = 7  # what was heard of one that was never finished goes after this ...
MADE = 365  # ... and where the text of a finished one is
UNFINISHED = re.compile(r".+（没转完）( \(\d+\))?\.txt")  # what such a text is called
_OURS = re.compile(r"[0-9a-f]{24}(-[0-9a-f]{24})?(\.jsonl|\.json|\.json\.\d+\.\d+\.tmp)")


def folder() -> Path:
    return paths.HOME_DIR / "recordings"


def key(path: Path) -> str:
    """The same for the same recording, wherever it lies and whatever it is called. Another one as soon as it has changed."""
    with open(long(path), "rb") as f:
        s = os.fstat(f.fileno())
        return _sum(b"%d %d " % (s.st_size, s.st_mtime_ns) + f.read(1 << 16))


def _sum(b: bytes) -> str:
    return hashlib.blake2b(b, digest_size=12).hexdigest()


class Heard:
    """with Heard(recording) as before: said = before.hear(...). Without a place to keep it (no permission, a full disk) it is a matter of one go."""

    def __init__(self, recording: Path) -> None:
        self.recording = recording
        self.at = 0.0  # so many seconds of it were done the last time ...
        self.done = 0.0  # ... and are by now
        self.again = False  # nothing new has come yet
        self.texts: list[Path] = []  # the files that were begun for its text, the latest last. They may be gone
        self._known: dict[str, str] = {}  # the last time
        self._some = False  # is there anything in the file that was heard?
        self._f = self._file = None
        try:
            folder().mkdir(parents=True, exist_ok=True)
            self._file = folder() / f"{key(recording)}.jsonl"
            self._f = open(self._file, "a+b")
        except OSError:
            return
        if not files.lock(self._f):
            self._f.close()
            from .media import Unreadable
            raise Unreadable("另一个窗口正在转这个文件。")
        rows = self._f.read()
        for row in rows.split(b"\n"):
            with contextlib.suppress(ValueError, TypeError, KeyError):  # the power went while it was written
                self._load(json.loads(row))
        self.again, self._some, self.done = bool(self._known), bool(self._known), self.at
        if rows and not rows.endswith(b"\n"):
            self._write(b"\n")

    def _load(self, row: dict) -> None:
        if "text" in row:
            if UNFINISHED.fullmatch((text := Path(row["text"])).name):
                self.texts.append(text)
        else:
            self._known[row["sound"]] = str(row["said"])
            self.at = max(self.at, float(row["at"]))

    def __enter__(self) -> Heard:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    @property
    def kept(self) -> bool:
        """Is there something from which it can go on another time?"""
        return self._f is not None and self._some

    def hear(self, x: np.ndarray, at: float, read: Callable[[np.ndarray], str]) -> str:
        """at: so many seconds of the recording have been read."""
        sound = _sum(x.tobytes())
        known = self._known.get(sound)
        said = read(x) if known is None else known
        if known is None or at > self.at:  # (a loop: known, and new all the same)
            self.again, self._some, self.done = False, True, max(self.done, at)
            self._write(json.dumps({"sound": sound, "at": at, "said": said}, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
        return said

    def text_in(self, path: Path) -> None:
        self.texts.append(path)
        self._write(json.dumps({"text": str(path)}).encode() + b"\n")

    def _write(self, b: bytes) -> None:
        if self._f:
            try:
                self._f.write(b)
                self._f.flush()
            except OSError:  # a full disk: what is in it is still good
                self.close()

    def made_before(self, where: Path) -> Path | None:
        """The text of this very recording, when it lies in this folder already and nothing has changed in the recording since."""
        if not self._file:
            return None
        note = _note(self._file.stem, self.recording, where)
        if (text := _text(note)) and os.path.isfile(long(text)):
            return text
        if os.path.isdir(long(where)):  # it has been put away: the next one of this name is not to be taken for it before it is noted itself
            with contextlib.suppress(OSError):
                files.remove(note)
        return None

    def through(self, text: Path | None) -> None:
        """All of it has been heard. text: where it is now; None: nobody says anything in it."""
        if text and self._file:  # (before the other window, which waits for the lock, may look for it)
            with contextlib.suppress(OSError):
                _forget(text)
                files.write_json(_note(self._file.stem, self.recording, text.parent), {"text": os.path.abspath(text)})
        self.close()
        if self._file:
            with contextlib.suppress(OSError):
                files.remove(self._file)

    def close(self) -> None:
        f, self._f = self._f, None
        if f:
            with contextlib.suppress(OSError):
                f.close()
            if not self._some:
                with contextlib.suppress(OSError):
                    files.remove(self._file)


def begun(key: str) -> list[Path]:
    """The files that were begun for the text of this recording, the latest last. They may be gone."""
    some = []
    with contextlib.suppress(OSError):
        for row in (folder() / f"{key}.jsonl").read_bytes().split(b"\n") if key else []:
            with contextlib.suppress(ValueError, TypeError, KeyError):
                some.append(Path(json.loads(row)["text"]))
    return some


def forget(recording: Path, where: Path) -> None:
    """Its text is to be made once more."""
    with contextlib.suppress(OSError):
        files.remove(_note(key(recording), recording, where))


def drop(key: str) -> None:
    """The conversation it was wanted in is deleted."""
    if _OURS.fullmatch(name := f"{key}.jsonl"):
        with contextlib.suppress(OSError):  # (it is still being written: it goes when nobody has come back to it)
            files.remove(folder() / name)


def _note(key: str, recording: Path, where: Path) -> Path:
    """One for every recording and every folder its text is wanted in: a copy has a text of its own."""
    return folder() / f"{key}-{_sum(f'{paths.real(recording)}|{paths.real(where)}'.encode('utf-8', 'surrogatepass'))}.json"


def _text(note: Path) -> Path | None:
    with contextlib.suppress(OSError, ValueError, TypeError, KeyError):
        return Path(json.loads(files.read_text(note))["text"])
    return None


def _forget(text: Path) -> None:
    """The text of another recording had this name, and has been put away since. (Nothing is looked up on the disk: some lie on a drive that is not there now.)"""
    same = lambda p: os.path.normcase(os.path.abspath(p))
    for note in folder().glob("*.json"):
        if _OURS.fullmatch(note.name) and (there := _text(note)) and same(there) == same(text):
            files.remove(note)


def clear() -> None:
    """What nobody has come back to."""
    with contextlib.suppress(OSError), os.scandir(folder()) as there:
        for f in there:
            with contextlib.suppress(OSError):
                if _OURS.fullmatch(f.name) and time.time() - f.stat().st_mtime > (MADE if f.name.endswith(".json") else DAYS) * 86400:
                    os.unlink(f.path)
