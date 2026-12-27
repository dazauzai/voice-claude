"""The sound of a recording or a video, read with what Windows brings along (Media Foundation): there is nothing to install. The file is only
read, a little at a time: three hours of it take no more memory than three minutes."""
from __future__ import annotations

import ctypes
import errno
import mmap
import os
import re
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Iterator

import numpy as np

from .audio import SAMPLE_RATE
from .moves import long

BLOCK = 0.5  # seconds that are handed on at once, about
JUMP = 0.25  # the file's own times go to and fro by up to a tenth of a second (AMR); from here on it is a jump
HOLE = 3.0  # seconds: a jump that is worth telling
SHORT = 0.03  # of the length that the file gives: not all of them are exact


class Unreadable(Exception):
    """Why there is nothing to be had from a file, in a sentence for the user."""


class Sound:
    """with Sound(path) as s: for at, x in s: ...   at: seconds from the beginning of the file. x: SAMPLE_RATE, one channel, from -1 to 1."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.seconds = 0.0  # as the file says; 0: it does not
        self.tracks = 0  # of sound. The first one is read
        self.end = 0.0  # so far has been read
        self.holes: list[tuple[float, float]] = []  # there the file has nothing: from, to
        self.lost = 0.0  # seconds of an mp3 or aac file that are damaged
        self.broken = False  # it could not be read to its end
        self._steady = False  # all of it is there: its times need not be asked

    def __enter__(self) -> Sound:
        self._look()
        self._com = _Windows()
        try:
            self._open()
        except BaseException:
            self._com.close()
            raise
        return self

    def __exit__(self, *_) -> None:
        self._com.close()

    @property
    def short(self) -> bool:
        """It ends well before the time that it gives itself: half of a download, or a damaged one."""
        return self.broken or self.end < self.seconds * (1 - SHORT) - HOLE

    def _look(self) -> None:
        """What can be said without Windows' decoders."""
        self.head = b""
        try:
            if self.path.is_dir():
                raise Unreadable("这是文件夹，不是录音。")
            with open(long(self.path), "rb") as f:
                self.head, self.size = f.read(64), os.fstat(f.fileno()).st_size
        except PermissionError:
            return  # Windows will say which of the two it is
        except OSError as e:
            raise Unreadable("没有这个文件。" if e.errno in (errno.ENOENT, errno.EINVAL) else f"读不了这个文件：{e.strerror or e}。") from None  # (EINVAL: a?.mp3, https://…)
        if not self.head:
            raise Unreadable("这个文件是空的。")

    def _open(self) -> None:
        com = self._com
        try:
            self._reader = com.reader(long(self.path))
        except OSError as e:
            raise Unreadable(self._why(e)) from None
        com.call(self._reader, SELECT, ALL, 0, types=(_DWORD, wintypes.BOOL))
        try:
            com.call(self._reader, SELECT, FIRST_SOUND, 1, types=(_DWORD, wintypes.BOOL))
        except OSError:
            raise Unreadable("这个视频没有声音。") from None
        self.tracks = com.tracks(self._reader)
        self.seconds, self.lost = _counted(self.path, self.head)
        self._steady = self.seconds > 0 and self.lost < 1
        if not self.seconds:
            self.seconds = com.length(self._reader)
        if self.head[4:8] == b"ftyp":
            first, sound = _begin(_index(self.path) or b"")
            if sound < self.seconds:
                self.seconds, self.end = self.seconds - first, sound - first
        told = int.from_bytes(self.head[4:8], "little")
        whole = told + 8 if told & 0x7FFFFF00 != 0x7FFFFF00 else 0  # (all ones: it was written before anybody knew)
        if self.head[:4] == b"RIFF" and self.size + 1 < whole:  # half of a wav or avi: Windows goes by what is there
            pictures = int.from_bytes(self.head[48:52], "little") * int.from_bytes(self.head[32:36], "little") if self.head[24:28] == b"avih" else 0
            self.seconds = pictures / 1e6 or self.seconds * whole / self.size
        try:
            com.as_wanted(self._reader)
        except OSError as e:
            raise Unreadable(f"Windows 解不开里面的声音{_code(e)}。{OTHER_FORMAT}") from None

    def _why(self, e: OSError) -> str:
        """It was not opened."""
        if said := {0x80070020: "别的程序正占着这个文件。", 0x80070005: "没有权限读这个文件。"}.get(_number(e)):  # (still being recorded, or downloaded, it is held too)
            return said
        if self.head[4:8] == b"ftyp" and _index(self.path) is None:
            return "这个文件没有录完整，或者没有下载完，打不开。"
        if self.head[:10].lstrip(b"\x02").startswith(b"#!SILK"):
            return "这是微信里的语音，Windows 读不了。"
        if re.match(STRANGE, self.head, re.S):
            return f"Windows 读不了这种格式。{OTHER_FORMAT}"
        if re.match(KNOWN, self.head, re.S):
            return f"Windows 打不开这个文件，可能已经损坏{_code(e)}。能播放的话，{OTHER_FORMAT}"
        return f"不是录音，也不是视频，或者已经损坏{_code(e)}。"

    def __iter__(self) -> Iterator[tuple[float, np.ndarray]]:
        parts: list[np.ndarray] = []
        have, began = 0, None  # samples in parts; the time of the first of them
        while True:
            try:
                there = self._com.read(self._reader)
            except OSError:
                self.broken, there = True, None
            if there is not None and not len(there[1]):
                continue
            jumped = there is not None and self._believed(there[0])
            if have and (there is None or jumped or have >= BLOCK * SAMPLE_RATE):
                yield began, np.concatenate(parts)
                parts, have = [], 0
            if there is None:
                return
            at, x = there
            if jumped:
                if began is not None and at - self.end >= HOLE:
                    self.holes.append((self.end, at))
                self.end = at
            if not have:
                began = self.end
            parts.append(x)
            have += len(x)
            self.end += len(x) / SAMPLE_RATE

    def _believed(self, at: float) -> bool:
        """Is this a jump? A time that lies back is none: two files put together begin at 0 again. Nor is one after the end: a single damaged one would move
        all the rest. And nothing is missing where all the frames are there: Windows takes a picture in an mp3 for sound."""
        return at > self.end + JUMP and not self._steady and not 0 < self.seconds + self.lost < at - HOLE


OTHER_FORMAT = "先转成 mp3 或 mp4 再试。"
NO_MEDIA = "这台 Windows 没有媒体功能，读不了录音和视频。到 设置 → 系统 → 可选功能，添加「媒体功能包」。"
STRANGE = rb"OggS|RF64|BW64|FLV|MAC |wvPK|TTA1|caff|DSD |\.RMF|FORM....AIF|\x00\x00\x01[\xb3\xba]"  # how files begin that Windows as it comes has no decoder for, or not always
KNOWN = rb"....ftyp|ID3|\xff[\xe0-\xff]|fLaC|#!AMR|\x1aE\xdf\xa3|0&\xb2u|RIFF....(WAVE|AVI )"  # ... and those that it does read


def _index(path: Path) -> bytes | None:
    """An mp4 has its table (moov) at the end, as a rule: a recording that was cut off has none, and cannot be read."""
    try:
        with open(long(path), "rb") as f:
            size, at = os.fstat(f.fileno()).st_size, 0
            while at + 8 <= size:
                f.seek(at)
                head = f.read(16)
                n = int.from_bytes(head[:4], "big")
                if head[4:8] == b"moov":
                    f.seek(at + 8)
                    return f.read(min(max(0, n - 8), 1 << 26))
                n = int.from_bytes(head[8:16], "big") if n == 1 else n
                if n < 8:  # 0: up to the end of the file
                    return None
                at += n
    except OSError:
        pass
    return None


def _boxes(b: bytes) -> Iterator[tuple[bytes, bytes]]:
    """What an mp4 consists of: (kind, what is in it)."""
    at = 0
    while at + 8 <= len(b) and (n := int.from_bytes(b[at:at + 4], "big")) >= 8:
        yield b[at + 4:at + 8], b[at + 8:at + n]
        at += n


def _begin(index: bytes) -> tuple[float, float]:
    """The seconds at which an mp4 begins, and its first sound: that may come later than the picture, and Windows does not say so."""
    scale, begins, sound = 1, [], None
    for kind, b in _boxes(index):
        if kind == b"mvhd":
            scale = int.from_bytes(b[20:24] if b[:1] == b"\1" else b[12:16], "big") or 1
        elif kind == b"trak":
            track = dict(_boxes(b))
            table = dict(_boxes(track.get(b"edts", b""))).get(b"elst", b"")
            n = 8 if table[:1] == b"\1" else 4  # bytes in a number
            begins.append(int.from_bytes(table[8:8 + n], "big") if table[8 + n:8 + 2 * n] == b"\xff" * n else 0)  # so long there is nothing yet
            if sound is None and dict(_boxes(track.get(b"mdia", b""))).get(b"hdlr", b"")[8:12] == b"soun":
                sound = begins[-1]
    return min(begins, default=0) / scale, (sound or min(begins, default=0)) / scale


def _counted(path: Path, head: bytes) -> tuple[float, float]:
    """The seconds of an mp3 or aac file, frame by frame, and those that are damaged in it. Windows guesses from how it begins: with two quiet minutes there,
    seven are an hour. (0, 0): it is none."""
    if not re.match(rb"ID3|\xff[\xe0-\xff]", head):
        return 0.0, 0.0
    at, seconds, used, lost, sure = 0, 0.0, 0, 0, False
    try:
        with open(long(path), "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as b:
            while at < len(b):
                size, lasts = _frame(b, at)
                if size and (sure or _frame(b, at + size)[0]):  # after something else: only where there are two in a row
                    seconds, used, at, sure = seconds + lasts, used + size, at + size, True
                elif size := _tag(b, at):
                    at += size
                else:
                    found = re.compile(FRAME + rb"|ID3|APETAGEX").search(b, at + 1)
                    to = found.start() if found else len(b)
                    lost, at, sure = lost + to - at, to, False
    except (OSError, ValueError):
        return 0.0, 0.0
    return (seconds, lost / used * seconds) if used > lost else (0.0, 0.0)


def _tag(b: mmap.mmap, at: int) -> int:
    """The bytes of what is told about a song, its picture too, when that stands there."""
    if b[at:at + 3] == b"ID3":
        size = 0
        for seven in b[at + 6:at + 10]:
            size = size << 7 | seven & 127
        return 10 + size + (10 if b[at + 5:at + 6] and b[at + 5] & 16 else 0)
    return 32 + int.from_bytes(b[at + 12:at + 16], "little") if b[at:at + 8] == b"APETAGEX" else 0


def _frame(b: mmap.mmap, at: int) -> tuple[int, float]:
    """(bytes, seconds) of the frame that begins there; (0, 0): none does."""
    if at + 7 > len(b) or b[at] != 0xFF:
        return 0, 0.0
    kind, much = b[at + 1], b[at + 2]
    if kind & 0xF6 == 0xF0 and (much >> 2 & 15) < len(AAC_RATES):
        size = (b[at + 3] & 3) << 11 | b[at + 4] << 3 | b[at + 5] >> 5
        return (size, 1024 * ((b[at + 6] & 3) + 1) / AAC_RATES[much >> 2 & 15]) if size > 7 else (0, 0.0)
    version = kind >> 3 & 3  # of mp3. 3: the first one; 2: with half the rate; 0: a quarter
    if kind & 0xE6 == 0xE2 and version != 1 and (much >> 2 & 3) < 3 and 0 < much >> 4 < 15:
        rate, parts = MP3_RATES[much >> 2 & 3] >> {3: 0, 2: 1, 0: 2}[version], 2 if version == 3 else 1
        return 72 * parts * 1000 * MP3_BITS[parts - 1][much >> 4] // rate + (much >> 1 & 1), 576 * parts / rate
    return 0, 0.0


FRAME = rb"\xff[\xe2\xe3\xf0-\xf3\xf8-\xfb]"  # how one begins
AAC_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
MP3_RATES = (44100, 48000, 32000)
MP3_BITS = ((0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160), (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320))  # thousand in a second


def _number(e: OSError) -> int:
    return (e.winerror or 0) & 0xFFFFFFFF


def _code(e: OSError) -> str:
    """Windows' number, unless it says no more than the sentence does (MF_E_UNSUPPORTED_BYTESTREAM_TYPE, _INVALIDMEDIATYPE, _TOPO_CODEC_NOT_FOUND)."""
    return "" if _number(e) in (0xC00D36C4, 0xC00D36B4, 0xC00D5212) else f"（0x{_number(e):08X}）"


# ---------- Media Foundation (mfreadwrite.h, mfobjects.h, mfapi.h of the Windows SDK) ----------

_P, _DWORD = ctypes.c_void_p, wintypes.DWORD
_guid = lambda s: (ctypes.c_ubyte * 16)(*uuid.UUID(s).bytes_le)
_TYPE, _SUBTYPE = _guid("48eba18e-f8c9-4687-bf11-0a74c9f96a8f"), _guid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5")
_AUDIO, _PCM = _guid("73647561-0000-0010-8000-00aa00389b71"), _guid("00000001-0000-0010-8000-00aa00389b71")
_WANTED = {"37e48bf5-645e-4c5b-89de-ada9e29b696a": 2, "5faeeae7-0290-4c31-9e8a-c534f68d9dba": SAMPLE_RATE, "f2deb57f-40fa-4764-aa33-ed4f2d1ff669": 16,  # channels, samples in a second, bits
           "322de230-9eeb-43bd-ab7a-ff412251541d": 4, "1aab75c8-cfef-451c-ab95-ac034b8e1731": 4 * SAMPLE_RATE}  # bytes in a sample of both, in a second
_LENGTH = _guid("6c990d33-bb8e-477a-8598-0d5d96fcd88a")
RELEASE = 2  # the places of the functions in their tables
SELECT, NATIVE_TYPE, SET_TYPE, READ, ATTRIBUTE = 4, 5, 7, 9, 12  # IMFSourceReader
GET_GUID, SET_NUMBER, SET_GUID = 10, 21, 24  # IMFAttributes
WHOLE_BUFFER = 41  # IMFSample
LOCK, UNLOCK = 3, 4  # IMFMediaBuffer
ALL, FIRST_SOUND, THE_FILE = 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
FAILED, OVER = 1, 2  # flags of a read


class _Windows:
    """One file at a time, in one thread. Every call that fails raises an OSError with Windows' number."""

    stays = False

    def __init__(self) -> None:
        try:
            self.mf, self.rw = ctypes.WinDLL("mfplat"), ctypes.WinDLL("mfreadwrite")
        except (OSError, AttributeError):
            raise Unreadable(NO_MEDIA) from None
        self.ole = ctypes.WinDLL("ole32")
        self.apart = self.ole.CoInitializeEx(None, 0) >= 0  # (it may have been done in this thread, in the other way: that is fine too)
        self.given: list[_P] = []
        self.kinds: dict = {}
        if self.mf.MFStartup(0x20070, 1) < 0:  # 1: without its network part
            if self.apart:
                self.ole.CoUninitialize()
            raise Unreadable(NO_MEDIA)
        if not _Windows.stays:  # when the last one goes it leaves a dozen handles behind, each time: so it does not go
            _Windows.stays = self.mf.MFStartup(0x20070, 1) >= 0

    def close(self) -> None:
        while self.given:
            self.call(self.given.pop(), RELEASE)
        self.mf.MFShutdown()
        if self.apart:
            self.ole.CoUninitialize()

    def call(self, thing: _P, n: int, *args, types: tuple = ()) -> int:
        """The n-th function of a COM object."""
        kind = self.kinds.get(types) or self.kinds.setdefault(types, ctypes.WINFUNCTYPE(ctypes.c_long, _P, *types))
        table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(_P)))[0]
        return _check(kind(table[n])(thing, *args)) if n != RELEASE else kind(table[n])(thing)

    def reader(self, path: str) -> _P:
        """As a file, not as an address: that takes no path of 260 characters. (Without a flag it does not open what somebody else is writing.)"""
        f, r = _P(), _P()
        _check(self.mf.MFCreateFile(1, 0, 0, ctypes.c_wchar_p(path), ctypes.byref(f)))  # to read; one that is there
        self.given.append(f)
        _check(self.rw.MFCreateSourceReaderFromByteStream(f, None, ctypes.byref(r)))
        self.given.append(r)
        return r

    def tracks(self, reader: _P) -> int:
        n = 0
        for i in range(64):
            t, kind = _P(), (ctypes.c_ubyte * 16)()
            try:
                self.call(reader, NATIVE_TYPE, i, 0, ctypes.byref(t), types=(_DWORD, _DWORD, _P))
            except OSError:
                break
            try:
                self.call(t, GET_GUID, _TYPE, kind, types=(_P, _P))
            finally:
                self.call(t, RELEASE)
            n += bytes(kind) == bytes(_AUDIO)
        return n

    def length(self, reader: _P) -> float:
        value = (ctypes.c_uint64 * 3)()  # a PROPVARIANT; the number stands in the second place
        try:
            self.call(reader, ATTRIBUTE, THE_FILE, _LENGTH, value, types=(_DWORD, _P, _P))
        except OSError:
            return 0.0
        return value[1] / 1e7

    def as_wanted(self, reader: _P) -> None:
        """Windows decodes it and makes it 16 kHz, with two channels."""
        t = _P()
        _check(self.mf.MFCreateMediaType(ctypes.byref(t)))
        try:
            for key, value in ((_TYPE, _AUDIO), (_SUBTYPE, _PCM)):
                self.call(t, SET_GUID, key, value, types=(_P, _P))
            for key, value in _WANTED.items():
                self.call(t, SET_NUMBER, _guid(key), value, types=(_P, _DWORD))
            self.call(reader, SET_TYPE, FIRST_SOUND, None, t, types=(_DWORD, _P, _P))
        finally:
            self.call(t, RELEASE)

    def read(self, reader: _P) -> tuple[float, np.ndarray] | None:
        """(when, some sound), or None: that was all."""
        flags, sample, at = _DWORD(), _P(), ctypes.c_int64()
        self.call(reader, READ, FIRST_SOUND, 0, None, ctypes.byref(flags), ctypes.byref(at), ctypes.byref(sample), types=(_DWORD, _DWORD, _P, _P, _P, _P))
        if not sample:
            if flags.value & FAILED:
                raise OSError("damaged")
            return None if flags.value & OVER else (0.0, np.zeros(0, np.float32))
        buffer, data, size = _P(), _P(), _DWORD()
        try:
            self.call(sample, WHOLE_BUFFER, ctypes.byref(buffer), types=(_P,))
            try:
                self.call(buffer, LOCK, ctypes.byref(data), None, ctypes.byref(size), types=(_P, _P, _P))
                x = np.frombuffer(ctypes.string_at(data, size.value), "<i2").reshape(-1, 2).astype(np.float32) / 32768
                self.call(buffer, UNLOCK)
            finally:
                self.call(buffer, RELEASE)
        finally:
            self.call(sample, RELEASE)
        return at.value / 1e7, _together(x)


def _together(x: np.ndarray) -> np.ndarray:
    """Two channels as one. When they are opposite to each other, nothing is left of the two: then the louder one."""
    both, each = x.mean(1), [float(np.dot(x[:, i], x[:, i])) for i in (0, 1)]
    return both if float(np.dot(both, both)) >= 0.02 * max(each) else x[:, each.index(max(each))]


def _check(result: int) -> int:
    if result < 0:
        raise OSError(None, "Windows", None, result)
    return result
