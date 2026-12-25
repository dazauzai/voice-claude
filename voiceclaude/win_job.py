"""A Windows job object around a child process: everything it starts can be ended with it, and all of it ends with us when we are
killed. Without one, npx would be ended and the node it has started would go on."""
from __future__ import annotations

import ctypes
import logging
import os
from ctypes import wintypes

log = logging.getLogger(__name__)


class _Limit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _Limit), ("IoInfo", ctypes.c_ulonglong * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def bind(proc) -> int | None:
    """The job this process is in from now on. Whoever holds the number keeps the process alive: closed by end(), or by our own end."""
    handle = getattr(proc, "_handle", None)
    if handle is None or os.name != "nt":
        return None
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info))
        k32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(handle)))
        return job
    except Exception:
        log.debug("could not bind a process to a job object", exc_info=True)
        return None


def end(job: int | None, kill: bool = True) -> None:
    """Everything in it, at once. kill False: what is still in it goes on without us."""
    if job and os.name == "nt":
        k32 = ctypes.windll.kernel32
        if not kill:
            info = _Extended()  # no limit at all
            k32.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info))
        k32.CloseHandle(ctypes.c_void_p(job))
