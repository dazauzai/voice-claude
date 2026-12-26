"""The recycle bin of Windows, filled by hand: a file goes into it by a new name in the bin's folder on its own drive, beside a
note of where it was, just as Windows does it. So the place it gets there is known before it goes and can be written down
first (session_store.record_moves), nothing older is pushed out of the bin to make room, and nothing is ever deleted for good:
what the bin cannot take stays where it is. Windows shows these files like any others in it, and can restore them itself."""
from __future__ import annotations

import contextlib
import ctypes
import functools
import logging
import os
import re
import secrets
import string
import struct
import time
import uuid
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from . import files, paths, testing

log = logging.getLogger(__name__)

FOLDER = "$recycle.bin"
_EXPLORER = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume"
_POLICIES = r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer"
_LETTERS = string.ascii_uppercase + string.digits


@dataclass
class Bin:
    drive: str  # as the user calls it: C 盘
    folder: str  # where the things lie that this user has deleted
    most: int  # bytes it takes in all
    held: int  # and those that are in it


def holds(p: str) -> bool:
    """Is this something that was deleted, by where it is?"""
    parts = os.path.normcase(os.path.abspath(p)).split(os.sep)
    return FOLDER in parts[:-1] and parts[-1].startswith("$r")


def inside(p: str) -> bool:
    """Is it anywhere in a recycle bin?"""
    return FOLDER in os.path.normcase(os.path.abspath(p)).split(os.sep)


def of(folder: str) -> Bin:
    """The bin that things in this folder go to (by where it really is). ValueError: why there is none."""
    root = ctypes.create_unicode_buffer(1024)
    if folder.startswith("\\\\"):
        raise ValueError("网络上的文件夹没有回收站")
    kind = paths.drive_kind(root.value) if ctypes.WinDLL("kernel32").GetVolumePathNameW(folder, root, 1024) else 0
    if kind != 3:
        raise ValueError({2: "U 盘和存储卡没有回收站", 4: "网络上的文件夹没有回收站"}.get(kind, "这个盘没有回收站"))
    drive, (most, off) = f"{root.value[:1].upper()} 盘", _settings(root.value)
    if off:
        raise ValueError(f"{drive}的回收站是关着的")
    place = _mine(root.value)
    if not os.path.isdir(place):
        _made_by_windows(folder, place)
    held = _held(root.value) if os.path.isdir(place) else None
    if held is None:
        raise ValueError(f"{drive}的回收站现在用不了")
    return Bin(drive, place, most, held)


def _mine(root: str) -> str:
    """The user's own folder in the bin of this drive; on a stick or another drive that knows no owners it is one for everybody."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    flags = wintypes.DWORD()
    ctypes.WinDLL("kernel32").GetVolumeInformationW(root, None, 0, None, None, ctypes.byref(flags), None, 0)
    return os.path.join(root, "$Recycle.Bin", *([_who()] if flags.value & 0x8 else []))


@functools.lru_cache(maxsize=1)
def _who() -> str:
    """The user, as Windows writes it: S-1-5-21-…"""
    k32, adv = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes, k32.LocalFree.argtypes = [wintypes.HANDLE], [ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token, size, text, buf = wintypes.HANDLE(), wintypes.DWORD(), ctypes.c_void_p(), ctypes.create_string_buffer(256)
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not adv.GetTokenInformation(token, 1, buf, len(buf), ctypes.byref(size)) or \
                not adv.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(buf).value, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.wstring_at(text.value)
    finally:
        k32.CloseHandle(token)
        k32.LocalFree(text)


def _value(hive: int, key: str, name: str) -> int | None:
    try:
        with winreg.OpenKey(hive, key) as k:
            return int(winreg.QueryValueEx(k, name)[0])
    except (OSError, ValueError, TypeError):
        return None


def _settings(root: str) -> tuple[int, bool]:
    """(how many bytes this drive's bin takes, is it switched off: what is deleted would be gone)"""
    k32, name, total = ctypes.WinDLL("kernel32"), ctypes.create_unicode_buffer(64), ctypes.c_uint64()
    k32.GetVolumeNameForVolumeMountPointW(root, name, 64)
    key = f"{_EXPLORER}\\{name.value[name.value.find('{'):].rstrip(os.sep)}"
    off = _value(winreg.HKEY_CURRENT_USER, key, "NukeOnDelete") == 1 or \
        any(_value(hive, _POLICIES, "NoRecycleFiles") == 1 for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE))
    most = _value(winreg.HKEY_CURRENT_USER, key, "MaxCapacity")
    if most is None:  # as Windows sets it: a tenth of the first 40 GB, a twentieth of the rest
        k32.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), None)
        most = int(min(total.value, 40 << 30) * 0.1 + max(0, total.value - (40 << 30)) * 0.05) >> 20
    return most << 20, off


def _held(root: str) -> int | None:
    """The bytes that are in it; None: Windows does not say."""
    sums = _sums(root)
    return sums[1] if sums else None


def _sums(root: str | None) -> tuple[int, int] | None:
    class Sums(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("size", ctypes.c_int64), ("many", ctypes.c_int64)]
    sums = Sums(ctypes.sizeof(Sums))
    return (sums.many, sums.size) if ctypes.WinDLL("shell32").SHQueryRecycleBinW(root, ctypes.byref(sums)) == 0 else None


def counted(drive: str = "") -> tuple[int, int] | None:
    """(how many things are in it, how many bytes): in that of one drive (D), or in all of them. None: Windows does not say."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    return _sums(f"{drive}:\\" if drive else None)


def _made_by_windows(folder: str, place: str) -> None:
    """Nothing was deleted on this drive yet. Windows makes the bin's folder, with the rights it needs, when the first thing is:
    so an empty file of ours goes that way, and is taken out again."""
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    class Order(ctypes.Structure):
        _fields_ = [("window", wintypes.HWND), ("what", wintypes.UINT), ("which", ctypes.c_void_p), ("to", ctypes.c_void_p), ("how", wintypes.WORD),
                    ("ended", wintypes.BOOL), ("names", ctypes.c_void_p), ("title", ctypes.c_void_p)]
    name = f"~voice-claude {uuid.uuid4().hex[:8]}.tmp"
    ours, silent = Path(folder, name), 0x40 | 0x10 | 0x4 | 0x400  # into the bin, and no window
    with contextlib.suppress(OSError):
        ours.touch(exist_ok=False)
        which = ctypes.create_unicode_buffer(f"{ours}\0")
        ctypes.WinDLL("shell32").SHFileOperationW(ctypes.byref(Order(None, 3, ctypes.addressof(which), None, silent)))
        files.remove(ours)
        for note in Path(place).glob("$I*"):
            if name in note.read_bytes().decode("utf-16-le", "replace"):
                files.remove(Path(thing_of(str(note))))
                files.remove(note)


# ---------- one thing in it ----------

def place_for(folder: str, name: str, given: set[str]) -> str:
    """A free place there for a thing that is called so. It keeps its ending: by that Windows picks the picture it shows. given:
    what was handed out already."""
    ending = m[0] if (m := re.search(r"\.[^.\s]{1,30}$", name)) else ""
    while True:
        p = os.path.join(folder, "$R" + "".join(secrets.choice(_LETTERS) for _ in range(6)) + ending)
        if p not in given and not os.path.lexists(p) and not os.path.lexists(note_of(p)):
            given.add(p)
            return p


def note_of(p: str) -> str:
    return os.path.join(os.path.dirname(p), "$I" + os.path.basename(p)[2:])


def thing_of(note: str) -> str:
    return os.path.join(os.path.dirname(note), "$R" + os.path.basename(note)[2:])


def write_note(p: str, was: str, size: int) -> None:
    """What Windows wants to know of the thing at p: where it was, how large it is, that it was deleted now. Without it nobody
    would see the thing in the bin, so it is there before the thing."""
    path = (was + "\0").encode("utf-16-le", "surrogatepass")
    f = open(note_of(p), "xb")  # never over one that is there: that would be somebody else's
    try:
        with f:
            f.write(struct.pack("<qqqi", 2, size, int(time.time() * 10_000_000) + 116444736000000000, len(path) // 2) + path)
    except OSError:
        drop_note(p)
        raise


def drop_note(p: str) -> None:
    """The thing is not there (any more)."""
    if holds(p):
        with contextlib.suppress(OSError):
            files.remove(Path(note_of(p)))


def show() -> None:
    """The picture of the bin on the desktop: is there something in it?"""
    if not testing.under_test_runner():
        ctypes.WinDLL("shell32").SHUpdateRecycleBinIcon()
