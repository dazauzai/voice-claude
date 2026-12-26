"""While there is work the computer does not go to sleep by itself; the screen goes off as always. The service asks Windows for it (a power
request: nothing in the power plan is changed) and takes it back once nobody is at work. Windows drops it with the process as well, however
that ends.

The lid, the power button and 睡眠 in the Start menu put the computer to sleep all the same, and a newer laptop on its battery goes five
minutes after its time (learn.microsoft.com, PowerSetRequest)."""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Callable

from . import jobs, testing

log = logging.getLogger(__name__)

LOOK = 5.0  # seconds between two looks at who is at work
LINGER = 40.0  # it is kept up this long after the work: what follows from it begins within that time (the timetable is looked at every 30)
SLEPT = 7.0  # two looks further apart than this: it may have been asleep (the lid), and then what we had asked for is gone
RENEW = 60.0  # so often at most it is asked for anew because somebody is at the keyboard
UNHEARD = 600.0  # a turn that waits for your answer counts this long after its last sign of life
WHY = "voice-claude 正在干活"  # what `powercfg /requests` shows


class _Reason(ctypes.Structure):  # REASON_CONTEXT with a plain text; its union is three words long
    _fields_ = [("version", wintypes.ULONG), ("flags", wintypes.DWORD), ("text", wintypes.LPWSTR), ("rest", ctypes.c_void_p * 2)]


class _Input(ctypes.Structure):  # LASTINPUTINFO
    _fields_ = [("size", wintypes.UINT), ("at", wintypes.DWORD)]


class Request:
    """What we ask of Windows. It holds until off(), or until this process is gone."""

    SYSTEM = 1  # PowerRequestSystemRequired. The screen is another one (0), never asked for
    INVALID = ctypes.c_void_p(-1).value

    def __init__(self) -> None:
        self.handle: int | None = None
        if os.name == "nt":
            self.k32 = k = ctypes.WinDLL("kernel32", use_last_error=True)  # our own copy: the argument types are set for nobody else
            k.PowerCreateRequest.argtypes, k.PowerCreateRequest.restype = [ctypes.c_void_p], ctypes.c_void_p
            k.PowerSetRequest.argtypes = k.PowerClearRequest.argtypes = [ctypes.c_void_p, ctypes.c_int]
            k.CloseHandle.argtypes = [ctypes.c_void_p]

    def on(self) -> bool:
        """Asked anew when it is on already."""
        if os.name != "nt" or testing.under_test_runner():
            return True
        new = self.k32.PowerCreateRequest(ctypes.byref(_Reason(0, 1, WHY)))
        if new in (None, self.INVALID):
            return False
        if not self.k32.PowerSetRequest(new, self.SYSTEM):
            self.k32.CloseHandle(new)
            return False
        self.off()
        self.handle = new
        return True

    def off(self) -> None:
        old, self.handle = self.handle, None
        if old:
            self.k32.PowerClearRequest(old, self.SYSTEM)
            self.k32.CloseHandle(old)

    @staticmethod
    def touched() -> int:
        """When a key or the mouse was used last, in Windows' own count."""
        last = _Input(ctypes.sizeof(_Input), 0)
        return last.at if os.name == "nt" and ctypes.WinDLL("user32").GetLastInputInfo(ctypes.byref(last)) else 0


class Awake:
    def __init__(self, work: Callable[[], list[str]], wanted: Callable[[], bool], request: Request | None = None,
                 clock: Callable[[], float] = time.time, changed: Callable[[], None] = lambda: None) -> None:
        """work: what is being done, in the user's words. wanted: the switch in the settings. changed: told() says something else now."""
        self.work, self.wanted, self.request, self.clock, self.changed = work, wanted, request or Request(), clock, changed
        self.why: list[str] = []  # what the computer is kept awake for just now
        self.held = False
        self.refused = False  # Windows said no: told to the log once
        self.last = 0.0  # when somebody was at work last
        self.looked, self.asked, self.touched, self.said = clock(), 0.0, 0, ""
        self.lock = threading.Lock()

    def look(self) -> None:
        with self.lock:
            now, before, wanted = self.clock(), self.looked, self.wanted()
            self.looked, self.why = now, self.work() if wanted else []
            if self.why:
                self.last = now
                if not self.held or self.refused or self._dropped(now, before):
                    self._hold(now)
            elif not (self.held and wanted and 0 <= now - self.last < LINGER):
                self._let_go()
            told = self.told()
            news, self.said = told != self.said, told
        if news:
            self.changed()

    def _dropped(self, now: float, before: float) -> bool:
        """May Windows have dropped it? It does when the user puts the computer to sleep. There is a gap between two looks then; or the lid was
        shut for a moment only, the programs ran on, and somebody is at the keyboard again. (Not simply anew every minute: with the lid shut
        the computer is to sleep.)"""
        return abs(now - before) > SLEPT or not 0 <= now - self.asked < RENEW and self.request.touched() != self.touched

    def _hold(self, now: float) -> None:
        self.asked, self.touched = now, self.request.touched()
        took, first = self.request.on(), not self.held
        if took and first:
            log.info("the computer stays awake: %d at work", len(self.why))
        elif not took and not self.refused:
            log.warning("Windows does not keep the computer awake for us (error %d)", ctypes.get_last_error() if os.name == "nt" else 0)
        self.held, self.refused = took or self.held, not took

    def _let_go(self) -> None:
        if self.held:
            self.request.off()
            self.held = False
            log.info("the computer may go to sleep again")

    def let_go(self) -> None:
        with self.lock:
            self.why = []
            self._let_go()

    def run(self, stopped: threading.Event) -> None:
        """Until the service ends."""
        try:
            while not stopped.wait(LOOK):
                try:
                    self.look()
                except Exception:
                    log.exception("could not see who is at work")
                    self.let_go()
        finally:
            self.let_go()

    def told(self, why: list[str] | None = None) -> str:
        """Why it is awake, for the user; "" = it may sleep. why: the same in other words."""
        why = self.why if why is None else why
        if not why:
            return ""
        what = f"{'、'.join(why[:2])}{f'等 {len(why)} 件' if len(why) > 2 else ''}还没做完"
        return f"{what}，电脑先不睡" if self.held else f"{what}，可是 Windows 没有答应，电脑到点还是会睡"


# ---------- background jobs that never end ----------

class _Process(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t), ("module", wintypes.DWORD),
                ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("exe", ctypes.c_wchar * 260)]


def family(pid: int) -> list[int]:
    """The process and what it has started, as far as it is still there."""
    k32, one, kids = ctypes.WinDLL("kernel32"), _Process(), {}
    one.size = ctypes.sizeof(one)
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    all_ = ctypes.c_void_p(k32.CreateToolhelp32Snapshot(2, 0))  # TH32CS_SNAPPROCESS
    more = k32.Process32FirstW(all_, ctypes.byref(one))
    while more:
        kids.setdefault(one.parent, []).append(one.pid)
        more = k32.Process32NextW(all_, ctypes.byref(one))
    k32.CloseHandle(all_)
    out = [pid]
    for p in out:  # it grows meanwhile. (A number is given again: who is older than its parent is no child of it)
        out += [c for c in kids.get(p, []) if c not in out and jobs.born(c) >= jobs.born(p)]
    return out


def listening() -> set[int]:
    """The processes that wait for somebody to connect to them."""
    out: set[int] = set()
    for family_, row in ((2, 24), (23, 56)):  # IPv4, IPv6: the length of a row, whose last number is the process
        size, table = wintypes.DWORD(0), ctypes.create_string_buffer(4)
        for _ in range(4):  # it may have grown between the two calls
            if ctypes.WinDLL("iphlpapi").GetExtendedTcpTable(table, ctypes.byref(size), False, family_, 3, 0) == 0:  # ..._OWNER_PID_LISTENER
                many = int.from_bytes(table.raw[:4], "little")
                out |= {int.from_bytes(table.raw[at - 4:at], "little") for at in range(4 + row, 5 + row * many, row)}
                break
            size.value += 20 * row
            table = ctypes.create_string_buffer(size.value)
    return out


def spent(pid: int) -> tuple[float, int]:
    """Seconds of the processor it has used, and bytes it has read and written. (Of what goes over the network Windows counts a part only; a
    download is written to the disk.)"""
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    process = ctypes.c_void_p(k32.OpenProcess(0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    times, moved = [ctypes.c_ulonglong() for _ in range(4)], (ctypes.c_ulonglong * 6)()
    if process:
        k32.GetProcessTimes(process, *map(ctypes.byref, times))
        k32.GetProcessIoCounters(process, moved)
        k32.CloseHandle(process)
    return (times[2].value + times[3].value) / 1e7, sum(moved[3:])


@dataclass
class _Seen:
    at: float
    busy: float  # when it did something last
    used: dict[int, tuple[float, int]] = field(default_factory=dict)


class StandsBy:
    """Is a background job one that does not end by itself and has nothing to do: a web server nobody uses, a program that watches files?
    It would keep the computer awake for good. Any other job is at work until it ends, also when it only waits."""

    EVERY, QUIET = 60.0, 300.0  # seconds between two measurements; how long it has to be idle
    CORE, BYTES = 0.05, 10_000.0  # a second. An idle server stays far below both

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.seen: dict[str, _Seen] = {}

    def __call__(self, job: jobs.Job) -> bool:
        now, s = self.clock(), self.seen.get(job.id)
        if s is None or now - s.at >= self.EVERY:
            try:
                s = self.seen[job.id] = self._measure(job, now, s)
            except Exception:
                log.warning("could not see what job %s is doing", job.id, exc_info=True)
                s = self.seen[job.id] = _Seen(now, now)
        return now - s.busy >= self.QUIET

    def _measure(self, job: jobs.Job, now: float, was: _Seen | None) -> _Seen:
        pids = family(job.pid)
        used = {p: spent(p) for p in pids}
        if was is None or not (job.endless or jobs.looks_endless(job.command) or listening() & set(pids)):
            return _Seen(now, now, used)
        new = [(a - b, c - d) for (a, c), (b, d) in ((u, was.used.get(p, (0.0, 0))) for p, u in used.items())]
        busy = sum(x for x, _ in new) >= self.CORE * (now - was.at) or sum(y for _, y in new) >= self.BYTES * (now - was.at)
        return _Seen(now, now if busy else was.busy, used)

    def only(self, running: list[str]) -> None:
        """The others have ended."""
        self.seen = {k: s for k, s in self.seen.items() if k in running}
