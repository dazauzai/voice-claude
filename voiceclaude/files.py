"""voice-claude's own files (settings, keys, conversations, jobs): written whole or not at all.

Windows refuses to replace a file that anyone has open (our own window reading it, a virus scanner, an editor), and to
open one that is just being replaced. Both pass in a moment, so both are tried again: for about three seconds, as a
moment is long on a busy computer.
"""
from __future__ import annotations

import contextlib
import json
import logging
import msvcrt
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Callable, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")
WAITS = (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8)  # seconds between the tries


def _patiently(do: Callable[[], T]) -> T:
    for wait in WAITS:
        try:
            return do()
        except PermissionError:
            time.sleep(wait)
    return do()


def read_text(path: Path, encoding: str = "utf-8") -> str:
    return _patiently(lambda: Path(path).read_text(encoding))


def read_bytes(path: Path) -> bytes:
    return _patiently(lambda: Path(path).read_bytes())


def remove(path: Path) -> None:
    _patiently(lambda: Path(path).unlink(missing_ok=True))


def remove_if(path: Path, ours: Callable[[bytes], bool]) -> bool:
    """A file of ours that the user may have open, and write in just now: what is in it is looked at anew before every try. False: it stays, it is theirs."""
    def do() -> bool:
        if not ours(Path(path).read_bytes()):
            return False
        Path(path).unlink()
        return True
    return _patiently(do)


def remove_folder(folder: Path) -> None:
    """A folder of ours, with all that is in it."""
    _patiently(lambda: shutil.rmtree(folder))


def lock(f: BinaryIO) -> bool:
    """For whoever works on this file alone, until it is closed or the process ends. False: somebody else does."""
    f.seek(0x7FFF0000)  # (far behind all that is in it: that byte nobody else can read or write)
    try:
        _patiently(lambda: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1))  # (the lock of a process that was killed may last a moment longer)
    except PermissionError:
        return False
    except OSError:  # a drive that knows no locks
        pass
    f.seek(0)
    return True


def move(folder: Path, to: Path) -> None:
    """A folder of ours, or a file, to another place on the same drive."""
    _patiently(lambda: os.replace(folder, to))


def write(path: Path, data: str | bytes) -> None:
    """A temp file in the same folder, then swapped in: a reader never sees half a file. Text gets the system's line ends."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # two writers never share one
    try:
        if isinstance(data, bytes):
            tmp.write_bytes(data)
        else:
            tmp.write_text(data, "utf-8")
        _patiently(lambda: os.replace(tmp, path))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def overwrite(path: Path, data: bytes, old: bytes | None) -> None:
    """Somebody else's file, written in place: its links, attributes and permissions stay. When that fails half way (a full
    disk), what was in it goes back. old: what was in it, None when it was not there or is too large to keep."""
    path = Path(path)
    there = path.exists()
    try:
        path.write_bytes(data)
    except OSError:
        with contextlib.suppress(OSError):
            if not there:
                path.unlink(missing_ok=True)
            elif old is not None:
                path.write_bytes(old)
        raise


def read_rows(path: Path) -> list[dict]:
    """A list of ours that the user may have edited by hand. One that cannot be read is put aside, not written over."""
    try:
        data = json.loads(read_text(path, "utf-8-sig"))
    except OSError:
        return []
    except ValueError:
        log.warning("%s cannot be read; put aside", path)
        with contextlib.suppress(OSError):
            Path(path).replace(Path(path).with_suffix(".bad"))
        return []
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def json_line(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def write_json(path: Path, data: Any) -> None:
    """Half an emoji (a window title cut in the middle of one) is written as "?": there is no UTF-8 for it."""
    write(path, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8", "replace"))
