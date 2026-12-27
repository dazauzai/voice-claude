"""Whose change is it? While a command runs you may save a table, a Word file or slides in Excel or WPS yourself. As long as they have a file open
nobody else can write to it, and a small file beside it says that they have it. Windows tells what is done to files in the order in which it is
done: a change before that small file goes is what you saved as you closed it, one that comes later is the command's. Programs that do only one
of the two are looked after as well: then it is asked who has the file open."""
from __future__ import annotations

import ctypes
import functools
import logging
import os
import struct
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Iterable

from . import moves, native_files
from .undo import snapshot

log = logging.getLogger(__name__)

ITS, YOURS, PERHAPS = "its", "yours", "perhaps"  # who has changed it: the command, you, or it cannot be told
OFFICE = frozenset(("excel.exe", "winword.exe", "powerpnt.exe", "et.exe", "wps.exe", "wpp.exe", "wpsoffice.exe", "soffice.bin", "soffice.exe"))
PLAIN = (".csv", ".tsv")  # with these there need not be a small file: Windows is asked who has it open, now and then
EVERY = 0.7  # seconds between two such questions: one takes up to 20 ms
TRIES = (0.0, 0.1, 0.3, 1.0, 3.0)  # seconds after the small file came: is the file itself taken by now?
AFTER = 1.0  # so long after they let go of it a change may still be theirs
GONE, WAS_CALLED = 2, 4  # what happened to a name (FILE_ACTION_REMOVED, FILE_ACTION_RENAMED_OLD_NAME)


class _Overlapped(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]


@functools.cache
def _windows() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    H, D, B, P = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
    for f, back, *takes in ((k.CreateFileW, H, wintypes.LPCWSTR, D, D, P, D, D, H), (k.CloseHandle, B, H), (k.CancelIoEx, B, H, P), (k.ReadDirectoryChangesW, B, H, P, D, B, D, P, P, P),
                            (k.GetOverlappedResult, B, H, P, P, B), (k.OpenProcess, H, D, B, D), (k.QueryFullProcessImageNameW, B, H, D, wintypes.LPWSTR, P)):
        f.restype, f.argtypes = back, takes
    return k


def _open(path: str | os.PathLike, how: int, flags: int) -> int:
    k = _windows()
    h = k.CreateFileW(moves.long(path), how, 7, None, 3, flags, None)  # beside whatever others do with it
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def used_by(path: str | os.PathLike) -> set[str]:
    """The programs that have this file open, by the names of their own files. It is not opened for that, so nobody finds it taken."""
    out: set[str] = set()
    try:
        k, h = _windows(), _open(path, 0x80, 0x02000000)
    except (OSError, AttributeError):
        return out
    try:
        done, ids = (ctypes.c_size_t * 2)(), (ctypes.c_size_t * 257)()
        if ctypes.WinDLL("ntdll").NtQueryInformationFile(wintypes.HANDLE(h), done, ids, wintypes.ULONG(ctypes.sizeof(ids)), 47):  # FileProcessIdsUsingFileInformation
            return out
    finally:
        k.CloseHandle(h)
    for pid in ids[1:1 + (ids[0] & 0xffffffff)]:
        if p := k.OpenProcess(0x1000, False, pid):
            name, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if k.QueryFullProcessImageNameW(p, 0, name, ctypes.byref(n)):
                out.add(os.path.basename(name.value).lower())
            k.CloseHandle(p)
    return out


class _Drive:
    """What is done to the files on a drive, in the order in which it is done. (A folder that is watched by itself could not be cleared away and made anew.)"""

    def __init__(self, root: str):
        self.root, self.k, self.ov = root, _windows(), _Overlapped()
        self.h = _open(root, 1, 0x42000000)
        try:
            for size in (1 << 19, 1 << 16):  # (no more than that from another computer)
                self.buf = (wintypes.DWORD * (size // 4))()
                try:
                    return self._ask()
                except OSError:
                    if size == 1 << 16:
                        raise
        except OSError:
            self.k.CloseHandle(self.h)
            raise

    def _ask(self) -> None:
        if not self.k.ReadDirectoryChangesW(self.h, self.buf, ctypes.sizeof(self.buf), True, 0x19, None, ctypes.byref(self.ov), None):  # names, sizes, times of writing
            raise ctypes.WinError(ctypes.get_last_error())

    def take(self) -> list[tuple[int, str]]:
        """[(what happened, to which file)] since the last time. OSError: some of it is lost."""
        n = wintypes.DWORD()
        if not self.k.GetOverlappedResult(self.h, ctypes.byref(self.ov), ctypes.byref(n), False):
            if ctypes.get_last_error() == 996:  # nothing yet
                return []
            raise ctypes.WinError(ctypes.get_last_error())
        raw, at, out = ctypes.string_at(self.buf, n.value), 0, []
        self._ask()
        if not raw:
            raise OSError("too much at once")
        while True:
            more, what, size = struct.unpack_from("<III", raw, at)
            out.append((what, os.path.normcase(self.root + raw[at + 12:at + 12 + size].decode("utf-16-le", "surrogatepass"))))
            if not more:
                return out
            at += more

    def close(self) -> None:
        if self.k.CancelIoEx(self.h, ctypes.byref(self.ov)):
            self.k.GetOverlappedResult(self.h, ctypes.byref(self.ov), ctypes.byref(wintypes.DWORD()), True)  # (until then Windows may write into the buffer)
        self.k.CloseHandle(self.h)


class _File:
    def __init__(self, path: Path, raw: bytes):
        self.path, self.raw, self.real = path, raw, os.path.realpath(path)
        self.plain = path.suffix.lower() in PLAIN
        self.small = self.taken = False  # the small file is there; Excel or WPS has the file
        self.came, self.tries, self.let_go = 0.0, 0, -AFTER
        self.steps: list[list] = []  # [who has changed it, what it was after that (None: not seen)], one after the other
        self.settled = False  # that was read, and nothing had happened by then
        self.times = 0
        self.lost = False  # not all that happened is known

    def begin(self, since: float) -> None:
        self.small = native_files.open_in_office(self.path)
        self.taken_first = self.taken = self.small or _locked(self.path) and _office(self.path)
        self.plain = self.plain or self.taken and not self.small  # (so there are others without a small file)
        self.small = self.small or _small(self.path)  # (it may be opened just now)
        self.came = self.asked = time.monotonic()
        try:
            self.lost = self.lost or os.stat(self.path).st_mtime >= since  # it was changed while it was read
        except OSError:
            self.lost = True

    def ask(self) -> bool:
        """No small file tells whether Excel or WPS has it. Have they opened it since the last time?"""
        was, self.taken, self.asked = self.taken, _office(self.path), time.monotonic()
        if was and not self.taken:
            self.let_go = self.asked
        return self.taken and not was


def _small(p: Path) -> bool:
    return any(moves.there(p.with_name(n)) for n in native_files.beside(p.name))


def _in_use(p: Path) -> bool:
    """Others can write to it, but Excel or WPS has it open all the same, or the small file beside it. (Nobody: that was left behind, or is another file's.)"""
    return any(_office(q) for q in (p, *(p.with_name(n) for n in native_files.beside(p.name))) if moves.there(q))


def _locked(p: Path) -> bool:
    """Does somebody keep the others from writing to it? One that is read-only is not locked."""
    try:
        _windows().CloseHandle(_open(p, 0x40000000, 0))  # GENERIC_WRITE; nothing is written
    except (OSError, AttributeError) as e:
        return getattr(e, "winerror", 0) == 32  # ERROR_SHARING_VIOLATION
    return False


def _office(p: Path) -> bool:
    return bool(used_by(p) & OFFICE)


class Watch:
    """files: [(path, what it holds)], read since that moment, before the command runs. look() while it runs, whose() afterwards."""

    def __init__(self, files: Iterable[tuple[Path, bytes]], since: float):
        self.files = {moves.key(p): _File(p, raw) for p, raw in files}
        self.at = {os.path.normcase(f.real): f for f in self.files.values()}
        self.beside: dict[str, list[_File]] = {}
        for f in self.files.values():
            for name in native_files.beside(os.path.basename(f.real)):
                self.beside.setdefault(os.path.normcase(os.path.join(os.path.dirname(f.real), name)), []).append(f)
        self.drives: list[_Drive] = []
        self.read: list[_File] = []
        for root in dict.fromkeys(os.path.splitdrive(f.real)[0] + "\\" for f in self.files.values()):
            try:
                self.drives.append(_Drive(root))
            except (OSError, AttributeError) as e:  # not every drive tells; (no Windows). See whose()
                log.info("not watched: %s", e)
        for f in self.files.values():  # (only now: whatever happens from here on is seen)
            f.begin(since)
        self.plain, self.asked, self.next = [f for f in self.files.values() if f.plain], time.monotonic(), 0

    def __enter__(self) -> Watch:
        return self

    def __exit__(self, *exc) -> None:
        for d in self.drives:
            d.close()
        self.drives = []

    def _lose(self, root: str) -> None:
        for k, f in self.at.items():
            f.lost = f.lost or k.startswith(os.path.normcase(root))

    def look(self) -> None:
        """What has happened since the last time."""
        try:
            self._take()  # with what was known before of who has it open
            if self._ask_around():
                self._take()
        except Exception:
            log.exception("watching")
            for f in self.files.values():
                f.lost = True

    def _take(self) -> None:
        for d in self.drives:
            for _ in range(50):
                try:
                    some = d.take()
                except OSError as e:
                    log.info("not all of it was seen: %s", e)
                    self._lose(d.root)
                    break
                if not some:
                    break
                self._happened(some)
        for f in self.read:
            f.settled = True
        self.read = []

    def _happened(self, some: list[tuple[int, str]]) -> None:
        to_read = []
        for what, k in some:
            for f in self.beside.get(k, ()):
                f.small = what not in (GONE, WAS_CALLED)
                if f.small:
                    f.came, f.tries = time.monotonic(), 0
                    to_read.append(f)  # what it is as you open it
                elif f.taken:
                    f.taken, f.let_go = False, time.monotonic()
            if f := self.at.get(k):
                who = self._who(f)
                if not f.steps or f.steps[-1][0] != who:
                    if f.steps and not f.settled:
                        f.steps[-1][1] = None  # one right after the other: what was between them is not known
                    f.steps.append([who, None])
                f.settled, f.times = False, f.times + 1
                if who != ITS:
                    to_read.append(f)
        for f in dict.fromkeys(to_read):
            self._read(f)

    def _read(self, f: _File) -> None:
        if f.steps:
            f.steps[-1][1], f.settled = snapshot(f.path)[1], False
            self.read.append(f)

    def _who(self, f: _File) -> str:
        now = time.monotonic()
        if f.small:
            f.taken = f.taken or native_files.open_in_office(f.path)
            return YOURS if f.taken else ITS if _small(f.path) and not _in_use(f.path) else PERHAPS
        if f.plain and (f.taken or now - f.asked > 0.3) and f.ask():
            return PERHAPS  # opened since then: before this change, or after it?
        return YOURS if f.taken else PERHAPS if now - f.let_go < AFTER else ITS

    def _ask_around(self) -> bool:
        """Who has them open by now. Was one read?"""
        now = time.monotonic()
        for f in self.files.values():
            while f.tries < len(TRIES) and now - f.came >= TRIES[f.tries]:
                f.tries += 1
                if f.small and (f.taken or native_files.open_in_office(f.path)):
                    f.taken, f.tries = True, len(TRIES)
        if self.plain and now - self.asked >= EVERY:
            self.asked, self.next = now, (self.next + 1) % len(self.plain)
            f = self.plain[self.next]
            if not f.small and f.ask():
                self._read(f)
                return True
        return False

    def whose(self, p: Path) -> tuple[str, bytes | None, bytes | None, bytes | None]:
        """After the command: (who has changed it, what it was before the command's own change, what that has made of it, what it is now)."""
        f = self.files[moves.key(p)]
        for _ in range(5):
            times, now = f.times, snapshot(p)[1]
            self.look()
            if f.times == times:
                break
        steps: list[list] = []
        for n, (who, raw) in enumerate(f.steps):
            raw = now if n == len(f.steps) - 1 else raw
            if steps and steps[-1][0] == who:
                steps[-1][1] = raw
            elif raw is None or raw != (steps[-1][1] if steps else f.raw):  # (opened and closed again, or written as it was)
                steps.append([who, raw])
        by = [who for who, _ in steps]
        if f.lost or not by:
            taken = native_files.open_in_office(p) or f.plain and _office(p) or _small(p) and _in_use(p)
            return YOURS if f.taken_first and taken else PERHAPS if f.taken_first or taken or {YOURS, PERHAPS} & {*by} else ITS, f.raw, now, now
        if by in ([YOURS], [ITS]):
            return by[0], f.raw, now, now
        if by == [YOURS, ITS] and steps[0][1] is not None:
            return ITS, steps[0][1], now, now
        if by == [ITS, YOURS] and steps[0][1] is not None:
            return ITS, f.raw, steps[0][1], now
        return PERHAPS, f.raw, now, now
