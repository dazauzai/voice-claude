"""Moving and renaming files by month, kind or name (the tool move_files, native_tools.py). First the whole list is worked
out, every file with its new place: the user sees it and says yes to it, and then that list is carried out and nothing else.
No file is ever written over. The steps are on disk before the first of them is taken (SessionStore.record_moves), so all of
it can be taken back (undo.py)."""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import itertools
import json
import msvcrt
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import files, paths, recycle

MOST = 5000  # files in one list
LOOK_SECONDS = 20.0  # for what is in the folder
LONGEST = 259  # characters of a path: with more, many programs cannot open the file
KINDS = {kind: frozenset(endings.split()) for kind, endings in {
    "图片": "jpg jpeg jfif png gif bmp webp heic heif avif tif tiff svg ico psd raw dng cr2 cr3 nef arw",
    "视频": "mp4 mov avi mkv wmv flv f4v webm m4v mpg mpeg 3gp rmvb rm vob mts m2ts",
    "音乐": "mp3 wav flac m4a aac ogg wma ape amr aiff mid",
    "文档": "doc docx docm dotx wps pdf ofd txt rtf md odt pages caj",
    "表格": "xls xlsx xlsm xlsb et csv tsv ods numbers",
    "PPT": "ppt pptx pptm pps ppsx potx dps odp",
    "电子书": "epub mobi azw azw3",
    "压缩包": "zip rar 7z tar gz tgz bz2 xz zst cab",
    "安装包": "exe msi msix appx apk dmg pkg iso",
    "字体": "ttf otf ttc woff woff2",
    "快捷方式": "lnk url",
}.items()}
OTHER = "其他"
SCREENSHOTS = "截图"
AS_IT_IS = "本来就是这样的"  # among what stays: it is there already, and called that
ODD = "不能动的"  # and this too
_KIND = {ending: kind for kind, endings in KINDS.items() for ending in endings}
_KNOWN = {*_KIND, *"html htm json xml yaml yml toml ini log py js ts css java c cpp h r sh bat ps1 sql ipynb tex bib srt ass vcf bed bam fasta fastq fa fq".split()}
_ONE_FORMAT = ({"jpg", "jpeg", "jfif"}, {"tif", "tiff"}, {"heic", "heif"}, {"htm", "html"}, {"yml", "yaml"}, {"mpg", "mpeg"}, {"mp4", "m4v"})
_PLAIN = frozenset("txt md log csv tsv json ini toml yml yaml xml html htm srt ass tex bib py js ts css java c cpp h r sh bat ps1 sql ipynb vcf bed fasta fastq fa fq".split())
_KIND_WORDS = {**{k.lower(): k for k in (*KINDS, OTHER, SCREENSHOTS)}, "照片": "图片", "相片": "图片", "图像": "图片", "影片": "视频", "录像": "视频", "音频": "音乐",
               "歌曲": "音乐", "电子表格": "表格", "演示文稿": "PPT", "幻灯片": "PPT", "压缩文件": "压缩包", "安装程序": "安装包", "软件": "安装包",
               "其它": OTHER, "截屏": SCREENSHOTS, "屏幕截图": SCREENSHOTS, "images": "图片", "image": "图片", "pictures": "图片", "photos": "图片", "videos": "视频", "video": "视频",
               "audio": "音乐", "music": "音乐", "documents": "文档", "spreadsheets": "表格", "archives": "压缩包", "installers": "安装包", "screenshots": SCREENSHOTS}
_SOME = {"word": "*.{doc,docx,docm,dotx,wps}", "excel": "*.{xls,xlsx,xlsm,xlsb,et}"}  # who says Word means no PDF
_EMPTY = {"空文件夹", "空的文件夹", "空目录", "empty folders", "empty folder"}
_IS_SCREENSHOT = re.compile(r"截图|截屏|屏幕快照|screen ?shot|snipaste", re.I)
_HALF_DONE = {"crdownload", "part", "partial", "download", "td", "xltd", "aria2", "opdownload", "downloading", "!ut", "!qb", "bc!", "tmp"}  # still being downloaded or written
_OF_THE_SYSTEM = {"desktop.ini", "thumbs.db", ".ds_store"}  # notes of Windows and of a Mac about a folder: not worth a word
_CLOSED = {"venv", "node_modules", "__pycache__"}  # and what begins with a dot: it only works as it is
_PROJECT = (".git", ".svn", ".hg", ".idea", ".vscode", ".venv", "package.json", "pyproject.toml", *sorted(_CLOSED))  # who writes a program has these in its folder
_OF_PROGRAMS = {"wechat files", "xwechat_files", "tencent files", "wxwork", "outlook files", "outlook 文件", "onenote notebooks", "onenote 笔记本", "my games", "virtual machines",
                "windowspowershell", "powershell", "custom office templates", "自定义 office 模板", "my data sources", "我的数据源", "program files",
                "program files (x86)"}  # most of them in 文档. WeChat finds none of its chats when its folder is gone
HIDDEN = 0x2 | 0x4  # hidden, system
READ_ONLY = 0x1
CLOUD = 0x1000 | 0x400000  # not on this computer: to read it would download it
_LINKS = {0xA000000C, 0xA0000003}  # a symbolic link, a junction. (A OneDrive folder is a reparse point too, but none of these)


def key(p: str | Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def within(p: str, folder: str) -> bool:
    """Both as key() gives them."""
    return p == folder or p.startswith(folder.rstrip("\\/") + os.sep)


def long(p: str | Path, always: bool = False) -> str:
    """For Windows' own calls, which take a path of 260 characters and more only like this. always: for a folder that is
    walked, as what is in it may be longer."""
    s = os.path.abspath(p)
    if os.name != "nt" or s.startswith("\\\\?\\") or len(s.encode("utf-16-le", "surrogatepass")) < 480 and not always:  # (to it an emoji is two characters)
        return s
    return "\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else "\\\\?\\" + s


def there(p: str | Path) -> bool:
    return os.path.lexists(long(p))


def upward(p: str) -> Iterator[str]:
    """p itself, and then every folder it lies in."""
    while True:
        yield p
        up = os.path.dirname(p)
        if up == p:
            return
        p = up


def which(p: str | Path, looks: bool = False) -> int:
    """The number a file or folder has on its drive, whatever it is called and wherever it lies there; 0 when there is none.
    looks: for a drive where that changes. A number below 0 made of its size and date then, or of the names in a folder."""
    try:
        st = os.lstat(long(p))
        if not looks:
            return st.st_ino
        seen = sorted(os.listdir(long(p))) if stat.S_ISDIR(st.st_mode) else [st.st_size, st.st_mtime_ns]
    except OSError:
        return 0
    return -int.from_bytes(hashlib.sha256(repr(seen).encode()).digest()[:6], "big") if seen else 0


class _ById(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("kind", ctypes.c_uint32), ("number", ctypes.c_uint64), ("rest", ctypes.c_uint64)]


def found(number: int, near: str) -> str:
    """Where the file that had this number (see which) on the drive of `near` is by now, whoever renamed or moved it. "": it is gone or
    in the recycle bin, or that drive does not keep numbers."""
    if os.name != "nt" or not 0 < number < 1 << 64 or not _keeps_numbers(drive := os.path.splitdrive(os.path.abspath(near))[0] + "\\"):
        return ""
    k32, buf, open_ = ctypes.WinDLL("kernel32"), ctypes.create_unicode_buffer(32768), []
    for f in (k32.CreateFileW, k32.OpenFileById):
        f.restype = ctypes.c_void_p
    k32.GetFinalPathNameByHandleW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
    try:
        for f, *args in ((k32.CreateFileW, drive, 0, 7, None, 3, 0x02000000, None),
                         (k32.OpenFileById, None, ctypes.byref(_ById(ctypes.sizeof(_ById), 0, number, 0)), 0, 7, None, 0x02000000)):
            h = f(*((ctypes.c_void_p(open_[0]), *args[1:]) if open_ else args))
            if h in (None, ctypes.c_void_p(-1).value):
                return ""
            open_.append(h)
        there = buf.value if k32.GetFinalPathNameByHandleW(ctypes.c_void_p(open_[1]), buf, 32768, 0) else ""
    finally:
        for h in open_:
            k32.CloseHandle(ctypes.c_void_p(h))
    there = re.sub(r"^\\\\\?\\(UNC\\)?", lambda m: "\\\\" if m[1] else "", there)
    return "" if "$recycle.bin" in there.lower() else there


def _keeps_numbers(folder: str) -> bool:
    """Does that number stay when a file is moved or renamed on this drive? On a stick (FAT, exFAT) it does not."""
    k32, root, flags = ctypes.WinDLL("kernel32"), ctypes.create_unicode_buffer(1024), ctypes.c_uint32()
    return bool(k32.GetVolumePathNameW(long(folder), root, 1024) and k32.GetVolumeInformationW(root, None, 0, None, None, ctypes.byref(flags), None, 0)
                and flags.value & 0x01000000)  # files can be opened by it


def places(steps: Iterable[tuple[str, str]]) -> Callable[[str], str]:
    """Where something is after these moves, by where it was before them."""
    at: dict[str, str] = {}  # the key of where it was -> where it is
    was: dict[str, str] = {}  # the key of where it is -> the key of where it was
    for a, b in steps:
        k = was.pop(key(a), key(a))
        at[k], was[key(b)] = b, k

    def now(p: str) -> str:
        p = os.path.abspath(p)
        up = next((up for up in upward(key(p)) if up in at), None)
        return p if up is None else at[up] + p[len(up):]
    return now


_PARTS = re.compile(rf"(.+?)(\.part\d+\.rar|\.(?:7z|zip|rar)\.\d{{3}}|\.(?:{'|'.join(sorted(_KNOWN))})\.(?:gz|bz2|xz|zst)|\.(?:[^.\s]{{1,12}}|[a-z][a-z0-9_-]{{12,19}}))", re.I | re.S)


def apart(name: str) -> tuple[str, str]:
    """A file's name and its ending, the dot with it. .tar.gz is one ending, and so is what tells the parts of an archive apart."""
    m = _PARTS.fullmatch(name)
    return (m[1], m[2]) if m else (name, "")


def kind_of(name: str) -> str:
    return next((_KIND[e] for e in reversed(apart(name)[1].lower().split(".")) if e in _KIND), OTHER)


def _one_format(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return a == b or any({a[1:], b[1:]} <= same for same in _ONE_FORMAT)


def _converts(was: str, now: str) -> bool:
    """Is the new ending that of another format? A file is not made into it by its name."""
    a, b = (e.lower().rpartition(".")[2] for e in (was, now))
    return {a, b} <= _KNOWN and not _one_format("." + a, "." + b) and not {a, b} <= _PLAIN


def counted(files: int, folders: int) -> str:
    return "和 ".join([f"{n} 个{what}" for n, what in ((files, "文件"), (folders, "文件夹")) if n] or ["0 个文件"])


# ---------- which day a file is from ----------

_TAKEN = re.compile(rb"((?:19|20)\d\d):([01]\d):([0-3]\d) ([0-2]\d):([0-5]\d):([0-5]\d)\0")  # as a camera writes it into a picture
_YEAR = r"(?<!\d)(?P<y>(?:19|20)\d\d)"
_IN_NAME = [re.compile(p) for p in (
    _YEAR + r"(?P<m>[01]\d)(?P<d>[0-3]\d)(?P<t>[-_ T]?[0-2]\d[0-5]\d[0-5]\d)?",  # IMG_20260312_101112; 2026031201 is one too
    _YEAR + r"(?P<gap>[-_.])(?P<m>\d{1,2})(?P=gap)(?P<d>\d{1,2})(?!\d)(?P<t>[ _T-]+[0-2]\d[-_.：]?[0-5]\d[-_.：]?[0-5]\d(?!\d))?",
    _YEAR + r" ?年 ?(?P<m>\d{1,2}) ?月(?: ?(?P<d>\d{1,2}) ?日)?",
    _YEAR + r"[-_.](?P<m>0[1-9]|1[0-2])(?!\d)",
    r"(?<!\d)(?P<y>20(?:1[3-9]|[2-9]\d))(?P<m>0[1-9]|1[0-2])(?!\d)")]  # 工资202603. 201203 may as well be the 3rd of December 2020
_MONTH_OR_COUNT = re.compile(_YEAR + r"[-_.](?P<m>[1-9])(?!\d)")  # 2026-3 is a month on a bill, and the third picture of 2026 among pictures
_EPOCH = re.compile(r"mmexport(1\d{12})(?!\d)")  # a picture saved out of WeChat on a phone


def _day(*numbers: Any) -> datetime | None:
    try:
        d = datetime(*(int(n) for n in numbers))
    except (TypeError, ValueError, OverflowError):
        return None
    return d if d <= datetime.now() + timedelta(days=1) else None


def _in_name(name: str, counts: bool = False) -> datetime | None:
    """The day a name says: phones, WeChat and people write it there. counts: a single figure after the year is no month."""
    if m := _EPOCH.search(name):
        return datetime.fromtimestamp(int(m[1]) // 1000)
    for rx in _IN_NAME + ([] if counts else [_MONTH_OR_COUNT]):
        if m := rx.search(name):
            g = m.groupdict()
            if d := _day(g["y"], g["m"], g.get("d") or 1, *re.findall(r"\d\d", g.get("t") or "")):
                return d
    return None


def _taken(path: str) -> datetime | None:
    """When a picture was taken: the earliest of the times in its head (the others say when it was worked on)."""
    try:
        with open(long(path), "rb") as f:
            head = f.read(128 * 1024)
    except OSError:
        return None
    return min(filter(None, (_day(*m.groups()) for m in _TAKEN.finditer(head))), default=None)


@dataclass
class _File:
    path: str
    inside: str  # the folder it is in, from the one that is tidied; "" directly in it
    folder: bool
    size: int
    changed: float
    attributes: int
    link: bool
    closed: str = ""  # why this folder was not gone into
    guard: str = ""  # the folder it lies in that is only gone into because a rule names it: what is in there is for that rule

    @cached_property
    def name(self) -> str:
        return os.path.basename(self.path)

    @cached_property
    def when(self) -> datetime:
        try:
            changed = datetime.fromtimestamp(self.changed)
        except (OSError, ValueError, OverflowError):
            changed = datetime(1980, 1, 1)
        kind = "" if self.folder else kind_of(self.name)
        if kind == "图片" and not self.attributes & CLOUD and (taken := _taken(self.path)):
            return taken
        named = _in_name(apart(self.name)[0], kind in ("图片", "视频", "音乐")) if kind not in ("", "安装包") else None  # pycharm-2024.3.1.exe: no day
        return changed if named is None or named == datetime.combine(changed, datetime.min.time()) else named  # that one knows the time too

    @cached_property
    def order(self) -> tuple:
        """By name, and 报告 before 报告 (2), as it is shown where no endings are."""
        return _natural(self.name if self.folder else apart(self.name)[0]), _natural(self.name), self.name


def _entry(path: str, inside: str, st: os.stat_result, guard: str = "") -> _File:
    attributes = getattr(st, "st_file_attributes", 0)
    return _File(path, inside, stat.S_ISDIR(st.st_mode) or bool(attributes & 0x10), st.st_size, st.st_mtime, attributes, getattr(st, "st_reparse_tag", 0) in _LINKS, guard=guard)


def entry(path: str) -> _File:
    return _entry(path, "", os.lstat(long(path)))


# ---------- what the rules say ----------

FIELDS = ("year", "month", "day", "date", "time", "type", "ext", "name", "n", "folder")
_FIELD_WORDS = {**{f: f for f in FIELDS}, "年": "year", "月": "month", "日": "day", "日期": "date", "时间": "time", "类型": "type", "扩展名": "ext", "名字": "name", "文件名": "name",
                "原名": "name", "序号": "n", "编号": "n", "文件夹": "folder", "filename": "name", "stem": "name", "index": "n", "num": "n", "number": "n", "extension": "ext",
                "kind": "type"}
_FIELD = re.compile(r"\{(\w+?)(?: ?\+ ?(\d{1,5}))?(?::([^{}]*))?\}")  # {n+4:03}: the numbers begin with 005
_ELSEWHERE = re.compile(rf"\$\{{\w*\}}?|%[Yy]|%[md](?![A-Za-z])|[Yy]{{4}}|<(?:{'|'.join(_FIELD_WORDS)})>", re.I)  # how fields are written in other programs
_OF_A_DAY = ("year", "month", "day", "date", "time")
_IN_A_DATE = re.compile(r"%[YymdHMS]|([YyMmDdHhSs])\1*")
_NOT_IN_NAMES = str.maketrans({"<": "＜", ">": "＞", ":": "：", '"': "＂", "|": "｜", "?": "？", "*": "＊", "/": "-", "\\": "-", **{chr(i): None for i in range(32)}})
_MEANT = str.maketrans({"\n": "\\n", "\t": "\\t", "\r": "\\r", "\b": "\\b", "\f": "\\f"})  # "D:\new" with one backslash in JSON: no name has these
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)
_ANY, _NUMBER = "\ue000", "\ue001"  # stand for what differs from file to file, and for the number


def _fields(template: str) -> list[str]:
    """What stands in braces. ValueError for what would be written into the names as it is."""
    out = []
    for m in _FIELD.finditer(template):
        what, how = _FIELD_WORDS.get(m[1].lower()), m[3] or ""
        if what is None or m[2] and what != "n":
            raise ValueError(f"不认识 {m[0]}。能用的有 {' '.join('{%s}' % f for f in FIELDS)}")
        if what in _OF_A_DAY:
            _as_a_date(m, datetime(2026, 1, 2))
        elif what == "n" and re.fullmatch(r"[5-9]|[1-9]\d+", how):
            raise ValueError(f"{m[0]} 说不清：从 {how} 开始编写 {{n+{int(how) - 1}}}，要几位数写 {{n:03}}")
        elif how and not (what == "n" and re.fullmatch(r"0?\dd?|d", how)):
            raise ValueError(f"看不懂 {m[0]}。" + ("编号写 {n}，要三位数写 {n:03}，从 5 开始编写 {n+4}" if what == "n" else f"{{{m[1]}}} 只能整个写。要按名字里的字分开，一种写一条规则，"
                                                 '像 {"files": "张三*", "to": "张三"}'))
        out.append(what)
    rest = _FIELD.sub("", template)
    if odd := re.search(r"\{[^{}]*\}?|\}", rest) or _ELSEWHERE.search(template if "${" in template else rest):
        raise ValueError(f"不认识 {odd[0]}。能用的有 {' '.join('{%s}' % f for f in FIELDS)}")
    return out


def _as_a_date(field: re.Match, t: datetime) -> str:
    """{date:YYYYMMDD}, {date:yyyy年M月}, {date:%Y-%m}; "" for {month:02d}, which is how a month is written anyway."""
    how, clock = field[3] or "", _FIELD_WORDS[field[1].lower()] == "time"
    if re.fullmatch(r"\d*d?", how):
        return ""
    unclear = ValueError(f"看不懂 {field[0]}。日期写成 {{date:YYYY-MM}}、{{date:YYYYMMDD}}、{{date:YYYY年M月}}，或者用 {{year}} {{month}} {{day}}")
    if re.search(r"[A-Za-z%]", _IN_A_DATE.sub("", how)):
        raise unclear

    def part(m: re.Match) -> str:
        nonlocal clock
        if m[0][0] == "%":
            return t.strftime(m[0])
        what, many = m[0][0].lower(), len(m[0])
        if many not in ((2, 4) if what == "y" else (1, 2)):
            raise unclear
        clock |= what == "h"  # after the hours, MM and mm are the minutes
        value = {"y": t.year % 10 ** many, "m": t.minute if clock else t.month, "d": t.day, "h": t.hour, "s": t.second}[what]
        return f"{value:0{many}}"
    return _IN_A_DATE.sub(part, how)


def _unseen(text: str) -> list[int]:
    """The places of characters that nobody sees, or that turn the writing round: with one of them run.exe can look like a PDF."""
    if text.isprintable():
        return []
    return [i for i, c in enumerate(text) if unicodedata.category(c) in ("Cf", "Cc", "Zl", "Zp") and not (c == "\u200d" and i and unicodedata.category(text[i - 1]) in ("So", "Sk", "Mn"))]


def _shown(text: str) -> str:
    """With a box for each of them."""
    return "".join("□" if i in odd else c for i, c in enumerate(text)) if (odd := set(_unseen(text))) else text


def _brief(name: str, most: int = 40) -> str:
    """A name in the question, which is read out: it is not to sound like a part of the sentence."""
    name = _shown(name).replace("「", "『").replace("」", "』")
    return name if len(name) <= most else name[:most - 12] + "…" + name[-10:]


def _where(folder: str, most: int = 30) -> str:
    """The same for a folder with those it lies in: of a long one the last of them, …\\Programs\\Startup."""
    parts = folder.split(os.sep)
    while len(parts) > 1 and len(os.sep.join(parts)) > most:
        parts = ["…", *parts[2:]] if parts[0] == "…" else ["…", *parts[1:]]
    return _brief(os.sep.join(parts), most)


def _clean(name: str) -> str:
    """As Windows takes it for a name."""
    odd = set(_unseen(name))
    return ("".join(c for i, c in enumerate(name) if i not in odd) if odd else name).translate(_NOT_IN_NAMES).strip().rstrip(". ")


def _filled(template: str, f: _File, stem: str, n: str = "") -> str:
    def value(m: re.Match) -> str:
        what, t = _FIELD_WORDS[m[1].lower()], f.when
        if what in _OF_A_DAY and (said := _as_a_date(m, t)):
            return said
        return {"year": f"{t.year}", "month": f"{t.month:02}", "day": f"{t.day:02}", "date": f"{t:%Y-%m-%d}", "time": f"{t:%H%M%S}", "name": stem, "n": n,
                "type": "文件夹" if f.folder else kind_of(f.name), "ext": apart(f.name)[1][1:].lower() or "没有扩展名", "folder": f.inside.replace("\\", "/")}[what]
    return _FIELD.sub(value, template)


def _span(text: str) -> tuple[date, date] | int | None:
    """2025, 2026-03, 2026-01..2026-06, ..2025-12: from which day to which. 90d: not changed for so many days."""
    text = re.sub(r"\s+", "", text)
    if not text:
        return None
    if m := re.fullmatch(r"[>＞]?(0*[1-9]\d{0,4})(?:d|days?|天)(?:前|以前|以上|没动|没改)?", text, re.I):
        return int(m[1])

    def one(piece: str, last: bool) -> date:
        if not piece:
            return date.max if last else date.min
        m = re.fullmatch(r"(\d{4})(?:[-/.年]?(\d{1,2}))?(?:[-/.月]?(\d{1,2}))?[年月日]?", piece)
        try:
            y, mo, d = (int(g) if g else 0 for g in m.groups())
            if d or not last:
                return date(y, mo or 1, d or 1)
            return date(y + (mo or 12) // 12, (mo or 12) % 12 + 1, 1) - timedelta(days=1)
        except (AttributeError, ValueError):
            raise ValueError(f"dates 看不懂 {piece}。写成 2025、2026-03、2026-01..2026-06，或者 90d（九十天没改过）") from None
    a, dots, b = re.sub(r"\.{2,}|[~～]|至|到|to", "..", text).partition("..")
    if not a and not b:
        raise ValueError(f"dates 没有写从哪天到哪天：{text}")
    return one(a, False), one(b if dots else a, True)


def _endless(pattern: str) -> bool:
    """(a+)+ or (a|aa)+ or a dozen .* in a row: Python can sit over one name for hours, and everything waits for it. So what
    is repeated holds no choice of its own, and there are few repeats."""
    choice, repeats, i = [False], 0, 0  # choice: for each group that is open
    while i < len(pattern):
        c, after = pattern[i], pattern[i + 1:i + 2]
        if c == "\\":
            i += 1
        elif c == "[":  # a set of letters, to its end
            i = max(i, pattern.find("]", i + (3 if after == "^" else 2)))
        elif c == "(":
            choice.append(False)
            i += after == "?"  # (?:
        elif c == ")" and len(choice) > 1:
            inside = choice.pop()
            if inside and after and after in "*+{":
                return True
            choice[-1] |= inside
        elif c in "*+?{|":
            choice[-1], repeats = True, repeats + (c in "*+")
        i += 1
    return repeats > 6


# what makes find a pattern: a sign that no name has (\ * ? |), or ^ $ + [a-z] {3} where a pattern has them. Brackets and dots
# alone are what they are: (1), [字幕组] and v1.2 stand in names. It is told by the text and not by the names that are there:
# else the same rule would mean something else once they are changed
_PATTERN = re.compile(r"[\\*?|]|^\^|\$$|\[[^\]]-[^\]]|[\])}.]\+|\{\d+(?:,\d*)?\}")
_SPOTS = {"桌面": "桌面", "desktop": "桌面", "下载": "下载", "downloads": "下载"}  # not 文档 and 图片: a folder for a kind is called so too
_BIN = {"回收站", "recycle bin", "$recycle.bin", "trash", "废纸篓"}


class _Swap:
    """find and replace: this piece of the name, or what fits a pattern."""

    def __init__(self, find: str, replace: str):
        if m := re.fullmatch(r"\\\.(\w{1,20})\$?", find):  # \.jpeg$
            find = "." + m[1]
        self.find, self.plain = find, not (pattern := bool(_PATTERN.search(find)))
        if pattern and (len(find) > 200 or _endless(find)):
            raise ValueError(f"find 这样写可能要算很久：{find[:60]}。写简单一点")
        try:
            self.rx = re.compile(find, re.I) if pattern else re.compile(re.escape(find))
            self.replace = re.sub(r"\$(\d)", r"\\\1", replace) if self.rx.groups else replace  # as others write it
            self.rx.sub(self.replace, "")
        except (re.error, IndexError) as e:
            raise ValueError(f"find 和 replace 写得不对：{find} → {replace}（{e}）") from None

    def hits(self, stem: str, ending: str) -> bool:
        return bool(self.rx.search(stem)) or ending.lstrip(".") == self.find.lstrip(".") != ""

    def done(self, f: _File, stem: str, ending: str) -> tuple[str, str]:
        put = _filled(self.replace, f, stem)
        if ending and ending == self.find:  # .jpeg, to be .jpg
            return apart(stem + put)
        new = put.join(self.rx.sub(put, x) for x in stem.split(put)) if self.plain and self.find in put else self.rx.sub(put, stem)  # 课件 to 课件-高数, and not to 课件-高数-高数 the next time
        return new, "." + put if ending == "." + self.find and _one_format(ending, "." + put) else ending  # JPG, to be jpg


class _Rule:
    KEYS = ("files", "dates", "to", "rename", "find", "replace", "skip")

    def __init__(self, raw: dict[str, Any], folder: str, only: str, recursive: bool = False):
        """only: the one file it is all about."""
        if odd := [k for k in raw if k not in self.KEYS]:
            raise ValueError(f"rules 里没有 {odd[0]} 这一项。能写的有 {'、'.join(self.KEYS)}")

        def text(k: str) -> str:
            v = raw.get(k)
            v = v[0] if isinstance(v, (list, tuple)) and len(v) == 1 else v
            if isinstance(v, (list, tuple, dict)):
                raise ValueError(f"{k} 要写成一段文字：{v}")
            return "" if v is None or v is False else str(v)
        to, rename = (paths.plain(text(k).strip().translate(_MEANT)).replace("\\", "/") for k in ("to", "rename"))
        self.skip = text("skip").lower() not in ("", "false", "0")
        find, replace, self.span = text("find").translate(_MEANT), re.sub(r"\$\{(\d)\}", r"$\1", text("replace")), _span(text("dates"))
        self.swaps = [_Swap(find, replace)] if find else []
        if not (self.skip or to or rename or find):
            raise ValueError("每条规则要写 to（放进哪个文件夹）、rename（新名字）、find 和 replace（换掉名字里的一段），或者 skip（这些不动）")
        if not rename and re.search(r"[^/]\.\{(?:ext|扩展名|extension)\}$", to):  # 图片/{name}.{ext}: the last of it is the file's name
            to, _, rename = to.rpartition("/")
        if "/" in rename:
            up, _, rename = rename.rpartition("/")
            to = f"{to}/{up}" if to and not re.match(r"/|\w:", up) else up
        if "n" in _fields(to) + _fields(replace):
            raise ValueError("{n} 只能写在 rename 里")
        if apart(to.rstrip("/").rpartition("/")[2])[1][1:].lower() in _KIND and not there(os.path.join(folder, to)):
            raise ValueError(f"to 写的是文件夹，{to} 像一个文件的名字。新名字写在 rename 里")
        first, _, more = to.partition("/")
        if first.strip().lower() in (*_SPOTS, *_BIN) and not there(os.path.join(folder, first)):
            if first.strip().lower() in _BIN:
                raise ValueError("要放进回收站，用 delete_files")
            to = f"{paths.known_folders()[_SPOTS[first.strip().lower()]]}/{more}"  # the desktop, and no folder called 桌面
        drive, rest = os.path.splitdrive(os.path.expandvars(os.path.expanduser(to) if re.match(r"~(?:/|$)", to) else to).replace("\\", "/"))
        if rest.startswith("/") and not drive:
            raise ValueError(f"to 写文件夹的名字（放在要整理的文件夹里面），或者带盘符的完整路径：{to}")
        self.drive, self.to = drive, rest.strip("/") or ("." if drive else "")
        self.rename = re.sub(r"\.?\{(?:ext|扩展名|extension)\}$", "", rename)  # the ending stays anyway
        _fields(self.rename)
        self.ends, self.changes = "", False  # the ending the new name brings along; whether files get it who have another
        self.exact: dict[str, tuple[int, str]] = {}  # the files that are called by their names -> (which of them, as it was written)
        self.shapes: list[tuple[re.Pattern, bool, bool]] = []  # (what a name looks like, with its folder, one of a folder)
        self.kinds: set[str] = set()
        self.folders: list[str] = []  # there are folders of these names too, and they are not meant
        self.empties: dict[str, bool] | None = None  # 空文件夹 are asked for -> which ones have nothing in them
        self.named: set[str] = set()  # the folders that its patterns name: 我的网站/*.jpg
        self.anywhere: dict[str, str] = {}  # a name that may be in any folder -> as it was written
        self.pieces = _pieces(raw.get("files"), folder)
        self.about = *map(str.lower, self.pieces), self.span
        self.what = _brief("、".join(self.pieces) or "文件" * (self.span is not None), 60) + (f"（{text('dates')}）" if self.span is not None else "")  # for the user
        self.pieces, self.recursive = ["*" if p in (".", "./") else p for p in self.pieces] or [only or "*"], recursive
        for i, p in enumerate(self.pieces):
            sound(p)
            at = os.path.normpath(os.path.join(folder, p))
            at = at if there(at) else os.path.normpath(os.path.join(folder, os.path.expandvars(os.path.expanduser(p) if re.match(r"~(?:[/\\]|$)", p) else p)))
            is_there, everywhere, bare = there(at), recursive and not re.search(r"[/\\]", p.rstrip("/\\")), p.rstrip("/\\")
            last = re.split(r"[/\\]", bare)[-1]
            wild = bool(re.search(r"[*?]", p) or re.search(r"\{[^{}]*,[^{}]*\}", p) and not is_there)
            if (p[0] == "!" or re.match(r"-[*?]", p) and len(self.pieces) > 1) and not is_there:
                raise ValueError(f"{p}：不认 {p[0]} 这样的写法。要留下的写在 skip 里")
            if not wild and within(key(folder), key(at)):  # ..
                raise ValueError(f"{p}：files 写 path 里面的东西。要动整个文件夹，path 写它外面的那个")
            if self.skip and (not re.search(r"\.\w+$", bare) and re.search(r"[^*?.]", last) if wild else recursive and not re.search(r"[/\\]", bare)):  # and the folders that are called so
                self.shapes.append(_shape(bare + "/"))
            if bare.lower() in _EMPTY and not is_there:
                self.empties = {}
                continue
            sort_of = p.lower() in _KIND_WORDS or p.lower() in _SOME or p.lstrip(".").lower() in _KNOWN
            if sort_of and is_there and os.path.isdir(long(at)):  # 图片 are the pictures, after a folder 图片 was made for them too; that folder is 图片/
                is_there = False
                if self.skip:  # and here both are meant
                    self.exact[key(at)] = i, at
                else:
                    self.folders.append(p)
            if wild:
                self.shapes.append(_shape(p))
                up = folder
                for part in itertools.takewhile(lambda x: not re.search(r"[*?{]", x), re.split(r"[/\\]", p)[:-1]):
                    up = os.path.join(up, part)
                    self.named.add(key(up))
                if self.skip and re.search(r"[^*?{/\\][/\\]\*+(?:[/\\]\*+)?$", p) and key(up) != key(folder):  # 工作/** : 工作 is not to go either
                    self.exact[key(up)] = i, up
            elif sort_of and not is_there and p.lower() in _SOME:
                self.shapes.append(_shape(_SOME[p.lower()]))
            elif sort_of and not is_there and p.lower() in _KIND_WORDS:
                self.kinds.add(_KIND_WORDS[p.lower()])
            elif sort_of and not is_there:
                self.shapes.append(_shape("*." + p.lstrip(".")))
            else:
                if is_there or not everywhere:
                    self.exact[key(at)] = i, at
                if everywhere:  # all that are called so, wherever they are
                    self.shapes.append(_shape(p))
                    self.anywhere[bare.lower()] = p

    def joined(self, r: _Rule) -> bool:
        """Another rule for the very same files: it would never get one, so what it says is done to them too. False: they say two things."""
        if r.about != self.about or self.skip or r.skip or self.to and r.to or self.rename and r.rename:
            return False
        self.drive, self.to, self.rename = self.drive or r.drive, self.to or r.to, self.rename or r.rename
        self.swaps += r.swaps
        return True

    def rivals(self, r: _Rule) -> bool:
        """Do the two say different things about a file they both take: where it goes, what it is called?"""
        return self.skip or r.skip or bool(self.to and r.to or not self.to and not r.to and self.rename and r.rename)

    def comes_before(self, r: _Rule) -> bool:
        """Every file it is for is one of r's too, by what the two say: 截图 after 图片 would never get one. So it is asked first."""
        return self.rivals(r) and r._holds_all(self) and not self._holds_all(r)

    def _holds_all(self, r: _Rule) -> bool:
        a, b = r.span, self.span
        if b is not None and a != b and not (isinstance(a, tuple) and isinstance(b, tuple) and b[0] <= a[0] and a[1] <= b[1] or isinstance(a, int) and isinstance(b, int) and a >= b):
            return False
        words = {p.lower().replace("\\", "/") for p in self.pieces}
        return all(p in words or self._has(p) for p in (p.lower().replace("\\", "/") for p in r.pieces))

    def _has(self, p: str) -> bool:
        """Is all that is called like this among its files? (*合同*.pdf, for 文档)"""
        near = self.recursive or "/" not in p.rstrip("/")  # and not further down than it looks
        if near and any(x in ("*", "**", "*.*") for x in self.pieces):
            return True
        if kind := _KIND_WORDS.get(p):
            return kind in self.kinds or kind == SCREENSHOTS and "图片" in self.kinds
        p = _SOME.get(p) or ("*." + p.lstrip(".") if p.lstrip(".") in _KNOWN else p)
        parts = [x.split(",") if x[:1] != "\0" else [x[1:]] for x in re.sub(r"\{([^{}]*,[^{}]*)\}|([^{]+|\{)", lambda m: "\n" + (m[1] or "\0" + m[2]), p).split("\n")[1:]]
        for one in map("".join, itertools.product(*parts)):
            some = [one.rstrip("/").replace("?", "\1").replace("*", x) for x in ("\2" * 9, "")]  # whatever stands there, long or nothing at all
            if not (any(folder == one.endswith("/") and (with_folder or near) and all(rx.match(n if with_folder else n.rpartition("/")[2]) for n in some) for rx, with_folder, folder in self.shapes)
                    or near and not re.search(r"[*?][^.]*$|/$", one) and kind_of(some[0].rpartition("/")[2]) in self.kinds):
                return False
        return True

    @property
    def deep(self) -> bool:
        return any(with_folder for _, with_folder, _ in self.shapes)

    @cached_property
    def number(self) -> re.Match | None:
        return next((m for m in _FIELD.finditer(self.rename) if _FIELD_WORDS[m[1].lower()] == "n"), None)

    def holds(self, f: _File) -> bool:
        """It is called by its name, or lies in a folder that is."""
        return any(up in self.exact for up in upward(key(f.path)))

    def takes(self, f: _File, recursive: bool) -> bool:
        """It is one of its files, and there is something to be done to it: a rule that only takes a word out of the names leaves
        those without it to the others."""
        return self.fits(f, recursive) and not (self.swaps and not self.to and not self.rename and self._swapped(f) == self._parts(f))

    def fits(self, f: _File, recursive: bool) -> bool:
        if self.skip and self.span is None and self.holds(f):  # a folder that is to be left alone, with all that is in it
            return True
        if f.guard and f.guard not in self.named and key(f.path) not in self.exact:
            return False
        near = recursive or not f.inside
        where = f"{f.inside}/{f.name}".replace("\\", "/").lstrip("/")
        fits = key(f.path) in self.exact or near and self.empties is not None and self._is_empty(f) or any(folder == f.folder and (with_folder or near) and rx.match(where if with_folder else f.name) for rx, with_folder, folder in self.shapes) \
            or near and not f.folder and (kind_of(f.name) in self.kinds or SCREENSHOTS in self.kinds and kind_of(f.name) == "图片" and bool(_IS_SCREENSHOT.search(f.name)))
        if not fits or self.span is None:
            return fits
        if isinstance(self.span, int):
            return f.changed < time.time() - self.span * 86400
        return self.span[0] <= f.when.date() <= self.span[1]

    def names(self, f: _File, recursive: bool) -> bool:
        """Is it called by its name, and not only by what names look like?"""
        return key(f.path) in self.exact or f.name.lower() in self.anywhere and self.fits(f, recursive)

    def _is_empty(self, f: _File) -> bool:
        if not f.folder or f.link or f.closed:
            return False
        if f.path not in self.empties:
            self.empties[f.path] = only_folders(f.path)
        return self.empties[f.path]

    def means(self, ending: str) -> bool:
        """Is this ending asked for by name, and not just by "everything"?"""
        return kind_of("x" + ending) in self.kinds - {OTHER} or any(p.endswith(ending) or ending[1:] in re.findall(r"\w+(?=[,}])", p) for p in map(str.lower, self.pieces))

    def settle(self, files: list[_File]) -> None:
        """What can only be said when it is known which files it is about."""
        endings = {apart(f.name)[1] for f in files if not f.folder}
        ends = apart(_FIELD.sub("x", self.rename))[1]
        if ends and self.rename.endswith(ends) and (ends[1:].lower().rpartition(".")[2] in _KNOWN or any(_one_format(ends, e) for e in endings)):
            self.rename, self.ends = self.rename[:-len(ends)], ends
            self.changes = not any(_one_format(ends, e) for e in endings)  # 旅行-{n}.jpg for a .png among them: it stays one

    @staticmethod
    def _parts(f: _File) -> tuple[str, str]:
        return (f.name, "") if f.folder else apart(f.name)

    def _swapped(self, f: _File) -> tuple[str, str]:
        stem, ending = self._parts(f)
        for s in self.swaps:
            stem, ending = s.done(f, stem, ending)
        return stem, ending

    def misses(self, files: list[_File]) -> list[str]:
        """What it is to replace and none of these names has."""
        return [s.find for s in self.swaps if files and not any(s.hits(*self._parts(f)) for f in files)]

    def called(self, f: _File, n: str = "") -> str:
        """The new name; what it was, when the rule does not change it."""
        was, (stem, ending) = self._parts(f), self._swapped(f)
        if self.rename:
            stem = _filled(self.rename, f, self._at_heart(f, stem), n)
            if self.ends and not f.folder:
                stem = apart(stem)[0] if _one_format(apart(stem)[1], self.ends) else stem  # a.apk.1, to be {name}.apk
                if _one_format(self.ends, ending) or stem == was[0] or self.changes and not _converts(ending, self.ends):
                    ending = self.ends
        if stem == was[0] and _converts(was[1], ending):
            raise ValueError(f"改名不会转换格式：{f.name} 改成 {ending} 就打不开了。只改名就不写扩展名；要转成别的格式，得用能转换的程序（Word 转 PDF 见技能 office-files）")
        if stem + ending == f.name:
            return f.name
        if not _clean(stem):
            raise ValueError(f"{f.name} 改完就没有名字了，换一条规则")
        return _clean(stem) + ending

    def _at_heart(self, f: _File, stem: str) -> str:
        """What {name} stands for. Of a file that is called like that already, only the rest: {date} {name} puts no second date
        before the first, however often it is done."""
        if self.number or _fields(self.rename).count("name") != 1:
            return stem
        like = re.escape(_clean(_filled(self.rename, f, _ANY))).replace(_ANY, "(.+)")
        m = re.fullmatch(like, stem, re.I | re.S)
        return m[1] if m else stem

    def goes_to(self, f: _File, folder: str) -> str:
        if not self.to:
            return os.path.dirname(f.path)
        parts = (x if x in (".", "..") else _clean(x) for x in _filled(self.to, f, f.name if f.folder else apart(f.name)[0]).split("/"))
        return os.path.normpath(os.path.join(self.drive + os.sep if self.drive else folder, *filter(None, parts)))


def sound(p: str) -> None:
    """ValueError when Windows would take it for another one: 报告.docx. for 报告.docx"""
    last = re.split(r"[/\\]", p.rstrip("/\\"))[-1]
    if _DEVICE.fullmatch(last):
        raise ValueError(f"{p}：这个名字 Windows 留着自己用，动不了")
    if last.strip(".") and last != last.rstrip(". "):
        raise ValueError(f"{p}：名字末尾是点的，动不了")


def files_in(folder: str) -> Iterator[str]:
    """The files and the links in it and in the folders in it. OSError: one of these cannot be opened."""
    todo = [folder]
    while todo:
        here = todo.pop()
        with os.scandir(long(here, always=True)) as entries:
            for e in entries:
                f = _entry(os.path.join(here, e.name), "", e.stat(follow_symlinks=False))
                if f.folder and not f.link:
                    todo.append(f.path)
                else:
                    yield f.path


def only_folders(p: str) -> bool:
    """Is that a folder, and no link to one, with no file in it nor in the folders in it?"""
    try:
        f = entry(p)
        return f.folder and not f.link and next(files_in(p), None) is None
    except OSError:
        return False


def _shape(piece: str) -> tuple[re.Pattern, bool, bool]:
    p = piece.replace("\\", "/")
    folder, p = p.endswith("/"), p.rstrip("/")
    out = ""
    for part in re.split(r"(\*\*/|\*+|\?|\{[^{}]*,[^{}]*\})", "*" if p == "*.*" else p):
        out += "(?:.*/)?" if part == "**/" else ".*" if part == "**" else "[^/]*" if part[:1] == "*" else "[^/]" if part == "?" else \
            f"(?:{'|'.join(re.escape(x.strip()) for x in part[1:-1].split(','))})" if part[:1] == "{" and "," in part else re.escape(part)
    return re.compile(out + r"\Z", re.I | re.S), "/" in p or "**" in p, folder


def _pieces(files: Any, folder: str) -> list[str]:
    """One name, one pattern, or several of them."""
    top = folder.rstrip("\\") + "\\"

    def one(x: str) -> str:
        x = x.rstrip()
        if x[:1] != " " or there(os.path.join(folder, x.strip())) or not there(os.path.join(folder, x)):  # a name may begin with a space
            x = x.strip().strip('"').strip()
        x = re.sub(r"^\.[\\/]+(?=.)", "", paths.plain(x))  # ./*.jpg
        return (x[len(top):] or ".") if (x.replace("/", "\\") + "\\").lower().startswith(top.lower()) else x
    if isinstance(files, (list, tuple)):
        return [p for x in files if (p := one(str(x).rstrip("\r\n").translate(_MEANT)))]
    text = str(files or "").replace("\r\n", "\n").translate({k: v for k, v in _MEANT.items() if k != 10})
    text = one(meant if there(os.path.join(folder, meant := text.strip().translate(_MEANT))) else text)  # 工作\new.txt is one file
    if not text or not re.search(r"[*?]", text) and there(os.path.join(folder, text)):
        return [text] if text else []

    def known(p: str) -> bool:
        return p.lower() in _KIND_WORDS or p.lower() in _SOME or p.lstrip(".").lower() in _KNOWN or bool(re.search(r"[*?/\\]", p)) or there(os.path.join(folder, p))
    out, endings = [], re.compile(r"\s*\*\.(?:\w+|\{[\w,]+\})(?:\s+\*\.(?:\w+|\{[\w,]+\}))+\s*")
    for part in re.split(r"[;；|\n]", text):  # a name may have a comma in it, and a space: 屏幕截图 *.png are no two things, only *.jpg *.png are
        small = [p for x in re.split(r"[,，、](?![^{]*\})", part) for y in (x.split() if endings.fullmatch(x) else [x]) if (p := one(y))]
        out += small if len(small) > 1 and not there(os.path.join(folder, part.strip())) and all(map(known, small)) else [p for p in [one(part)] if p]
    return out


def _rules(raw: Any, folder: str, only: str, recursive: bool) -> list[_Rule]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    raw = [raw] if isinstance(raw, dict) else raw
    if not isinstance(raw, list) or not raw or not all(isinstance(r, dict) for r in raw):
        raise ValueError('rules 要写成一个列表，每一条像 {"files": "图片", "to": "图片/{year}-{month}"}')
    out: list[_Rule] = []
    for r in (_Rule(r, folder, only, recursive) for r in raw):
        if not any(before.joined(r) for before in out):
            out.insert(next((i for i, before in enumerate(out) if r.comes_before(before)), len(out)), r)
    return out


# ---------- the list ----------

@dataclass(eq=False)
class Item:
    src: str
    dst: str
    folder: bool = False
    size: int = 0
    across: bool = False  # to another drive: copied there, and then deleted here
    number: int | None = 0  # which() file it is, 0 when that cannot be told; None: of one that goes across, there is a new one there


@dataclass
class Moves:
    folder: str
    items: list[Item] = field(default_factory=list)
    steps: list[tuple[str, str, Item]] = field(default_factory=list)  # from, to: each finds its name free
    made: list[str] = field(default_factory=list)  # the folders that are not there yet, the outer ones first
    emptied: list[str] = field(default_factory=list)  # the folders that go to another drive file by file
    left: dict[str, list[str]] = field(default_factory=dict)  # why files stay -> their names
    missing: list[str] = field(default_factory=list)  # what is called by a name that is not there
    nothing: list[str] = field(default_factory=list)  # what rules are about and nothing is
    covered: list[str] = field(default_factory=list)  # and what another rule has taken from them
    folders: list[str] = field(default_factory=list)  # folders called like a kind of file that the rules name
    still: list[str] = field(default_factory=list)  # folders that are where they are to go
    failed: dict[str, str] = field(default_factory=dict)  # after carry_out: what did not go, and why
    DO, DID, NOTHING = "移", "移动", "没有要动的文件。"  # as they are spoken of (deletes.py has others)
    deleted = False

    def stays(self, why: str, name: str) -> None:
        self.left.setdefault(why, []).append(name)

    # ---------- in words ----------

    def _called(self, folder: str) -> str:
        """A folder as people call it: 下载, or from the one that is tidied."""
        k, top = key(folder), key(self.folder)
        if k != top and within(k, top):
            return os.path.relpath(folder, self.folder)
        return next((n for n, p in paths.known_folders().items() if key(p) == k), "") or os.path.basename(folder) or folder[:1] + " 盘"

    def _at(self, folder: str) -> str:
        """A folder in the question, so that two of one name are told apart: 「资料」, 「桌面」里的「资料」, E 盘的「资料」."""
        k, top, known = key(folder), key(self.folder), paths.known_folders()
        if k != top and within(k, top):
            called = self._called(folder)
            return f"「{_where(called)}」" if called.split(os.sep)[0] not in known else f"「{_where(self._called(self.folder))}」里的「{_where(called)}」"
        for name, p in known.items():
            if within(k, key(p)):
                return f"「{name}」" + ("" if k == key(p) else f"里的「{_where(os.path.relpath(folder, p))}」")
        name, up, (drive, _) = os.path.basename(folder), os.path.dirname(folder), os.path.splitdrive(folder)
        host = f"「{drive.strip(os.sep).split(os.sep)[0]}」上" if drive.startswith("\\\\") else f"{drive[:1].upper()} 盘"
        if not name:
            return host
        if within(top, k):
            return f"「{_where(name)}」"
        return f"{host}的「{_where(name)}」" if os.path.dirname(up) == up or key(drive) != key(os.path.splitdrive(self.folder)[0]) else f"「{_where(os.path.basename(up))}」里的「{_where(name)}」"

    def _from(self, items: list[Item]) -> str:
        """Where they are now: not always in the folder that is tidied, or not only."""
        top, ups = key(self.folder), list({key(up): up for i in items if (up := os.path.dirname(i.src))}.values())
        if len(ups) == 1:
            return self._at(ups[0])
        if not all(within(key(up), top) for up in ups):
            return "几个文件夹"
        return self._at(self.folder) + ("和子文件夹" if any(key(up) == top for up in ups) else "的子文件夹")

    def _into(self, items: list[Item]) -> str:
        top, ups = key(self.folder), list({key(up): up for i in items if (up := os.path.dirname(i.dst))}.values())
        into = [self._at(up) for up in ups]
        if len(self.items) > 1 and all(within(key(up), top) and key(up) != top for up in ups):  # the 图片 in 下载, and not the one that Windows has
            into = [f"「{_where(self._called(up))}」" for up in ups]
            into[0] = ("里面的" if any(self._called(up).split(os.sep)[0] in paths.known_folders() for up in ups) else "") + into[0]
        return f"移到{into[0]}" if len(into) == 1 else f"分进{'、'.join(into)}" if len(into) < 5 and max(map(len, into)) < 14 else f"分进 {len(into)} 个文件夹"

    def _parted(self) -> tuple[list[Item], list[Item]]:
        """What goes to another folder, and what only gets another name."""
        moved, named = [], []
        for i in self.items:
            (moved if key(os.path.dirname(i.src)) != key(os.path.dirname(i.dst)) else named).append(i)
        return moved, named

    @property
    def title(self) -> str:
        """What was done, for a row of the conversation."""
        return "，".join(f"{what} {_brief(os.path.basename(items[0].src)) if len(self.items) == 1 else _many(items)}" for what, items in zip(("移动", "改名"), self._parted()) if items)

    def question(self) -> str:
        name, (moved, named) = os.path.basename, self._parted()
        renamed = sum(name(i.src) != name(i.dst) for i in moved)
        if len(self.items) == 1:
            i = self.items[0]
            what = ([self._into(moved)] if moved else []) + ([f"改名成 {_brief(name(i.dst))}"] if named or renamed else [])
            return f"要把 {_brief(name(i.src))} {'，'.join(what)}，可以吗？"
        if not moved:
            return f"要给{self._from(named)}里的 {_many(named)}改名，可以吗？"
        more = "" if not renamed else "，并且改名" if renamed == len(self.items) else f"，其中 {renamed} 个要改名"
        return f"要把{self._from(moved)}里的 {_many(moved)}{self._into(moved)}{more}{f'，另外给 {len(named)} 个改名' if named else ''}，可以吗？"

    def listing(self, most: int = 200) -> str:
        """Every folder with what comes into it; of more than `most` files, some for each folder. A long list says first how
        many come into which folder, and what stays."""
        groups: dict[tuple[str, bool], list[Item]] = {}
        for i in self.items:
            up = os.path.dirname(i.dst)
            groups.setdefault((up, key(up) == key(os.path.dirname(i.src))), []).append(i)
        room = most if len(self.items) <= most else max(2, most // len(groups))
        new, out, end = {key(p) for p in self.made}, [self.folder], self.staying()
        rows = sorted(((up if not within(key(up), key(self.folder)) else self._called(up), up, stay, items) for (up, stay), items in groups.items()),
                      key=lambda r: (not r[2], _natural(r[0])))
        if len(self.items) > 12:
            if len(rows) > 1:
                into = [f"{where}（{len(items)}）" for where, _, stay, items in rows if not stay]
                renamed = sum(len(items) for _, _, stay, items in rows if stay)
                out.append("，".join(([f"改名 {renamed} 个"] if renamed else []) + (["分进：" + "、".join(into[:40]) + (f"……共 {len(into)} 个文件夹" if len(into) > 40 else "")] if into else [])))
            out, end = [*out, *end], []
        for where, up, stay, items in rows:
            out.append(f"在 {where} 里改名（{len(items)} 个）" if stay else f"→ {where}（{'新建，' if key(up) in new else ''}{len(items)} 个）")
            for i in items[:room]:
                was, now = os.path.relpath(i.src, self.folder) if within(key(i.src), key(self.folder)) else i.src, os.path.basename(i.dst)
                was = os.path.basename(i.src) if stay else was
                out.append(f"  {was}{os.sep if i.folder else ''}" + (f" → {now}" if now != os.path.basename(i.src) else ""))
            if len(items) > room:
                out.append(f"  …还有 {len(items) - room} 个")
        return "\n".join(map(_shown, out + end))

    def staying(self) -> list[str]:
        """What is not moved, and what has to be copied for it."""
        size = sum(i.size for i in self.items if i.across)
        out = [f"要复制到另一个盘：{in_words(size)}"] if size else []
        named = lambda names: f"（{'、'.join(n if len(n) <= 40 else n[:28] + '…' + n[-10:] for n in names)}）" if len(names) <= 5 else ""  # noqa: E731
        out += ["不动：" + "，".join(f"{why} {len(names)} 个{named(names)}" for why, names in self.left.items())] if self.left else []
        for what, names in (("没找到：", self.missing + self.nothing), ("归了别的规则：", self.covered)):
            out += [what + "、".join(names[:20]) + ("……" if len(names) > 20 else "")] if names else []
        return out

    def hints(self) -> list[str]:
        """For the model: what it may have meant."""
        out = [f"{'、'.join(self.folders)} 是按类型算的。要动的是这个名字的文件夹，就写 {self.folders[0]}/"] if self.folders and not self.items else []
        return out + ([f"{'、'.join(self.still[:5])} 是文件夹本身，已经在这里了。要拿出里面的文件，files 写 {self.still[0]}/*，或者 recursive: true"] if self.still else [])

    def kept(self, over: bool) -> bytes:
        """What the way back needs (undo.py). over: it is done, and these are the steps that were taken; else it is about to be."""
        if not over:
            keeps: dict[str, bool] = {}
            for i in self.items:
                if (up := os.path.dirname(i.src)) not in keeps:
                    keeps[up] = _keeps_numbers(up)
                i.number = None if i.across else which(i.src, not keeps[up])
            alike = Counter(i.number for i in self.items)
            for i in self.items:
                if i.number and alike[i.number] > 1:  # they look the same, or are two names of one file
                    i.number = 0
        return json.dumps({"steps": [[a, b, *([1] if i.folder and not i.across else [])] for a, b, i in self.steps], "numbers": [i.number for _, _, i in self.steps],
                           "made": self.made, "emptied": self.emptied, "over": over}, ensure_ascii=False).encode("utf-8", "surrogatepass")


def _many(items: list[Item]) -> str:
    folders = sum(i.folder for i in items)
    return counted(len(items) - folders, folders)


def in_words(size: float) -> str:
    for unit in ("字节", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


_ZH = {**{c: i for i, c in enumerate("零一二三四五六七八九")}, "〇": 0, "两": 2}
_ZH_NUMBER = re.compile(r"(?<=第)[零〇一二两三四五六七八九十百]+|(?!百)[零〇一二两三四五六七八九十百]+(?=[年月周章节讲课回集卷期册级、.．)）】\]])")


def _in_digits(m: re.Match) -> str:
    """第十二讲 comes after 第二讲."""
    if not re.search("[十百]", m[0]):
        return "".join(str(_ZH[c]) for c in m[0])
    total = last = 0
    for c in m[0]:
        total, last = (total + (last or 1) * (10 if c == "十" else 100), 0) if c in "十百" else (total, _ZH[c])
    return str(total + last)


_LANGUAGE: str | None = None  # whose order names are sorted in; None: the one this computer is set to
_turned = ctypes.WinDLL("kernel32").LCMapStringEx
_turned.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ssize_t]


def _natural(name: str) -> bytes:
    """To sort names as the Explorer shows them, for that is the order people number them in: 图2 before 图10, 合同 before 协议."""
    text = _ZH_NUMBER.sub(_in_digits, name)
    how = _LANGUAGE, 0x400 | 0x8 | 0x1, text, len(text.encode("utf-16-le", "surrogatepass")) // 2  # a key to sort by, figures as numbers, A like a
    out = ctypes.create_string_buffer(max(1, _turned(*how, None, 0, None, None, 0)))
    _turned(*how, out, len(out), None, None, 0)
    return out.raw


def _left_alone(name: str, holds: Callable[[str], bool]) -> str:
    """Why no pattern takes this folder or what is in it, "" when it is one like others. holds: is there something called so in it?"""
    name = name.lower()
    if name in _OF_PROGRAMS:
        return "程序放东西的文件夹"
    return "代码项目" if name in _CLOSED or any(map(holds, _PROJECT)) else ""


def _look(folder: str, deep: bool, stop: threading.Event | None = None, named: Iterable[str] = ()) -> tuple[list[_File], dict[str, list[str]]]:
    """What is in the folder (deep: and in the folders in it), and what was not even looked at. named: these are gone into,
    whatever they are."""
    out, left, todo, until = [], {}, [(None, "", folder, "")], time.monotonic() + LOOK_SECONDS
    while todo:
        of, inside, here, guard = todo.pop()
        try:
            entries = list(os.scandir(long(here)))
        except OSError:
            if not inside:
                raise
            left.setdefault("打不开的文件夹", []).append(inside)
            continue
        if stop is not None and stop.is_set():
            raise ValueError("停下了")
        if time.monotonic() > until:
            raise ValueError("里面的东西太多，20 秒还没看完。path 指定到小一点的文件夹")
        why = _left_alone(of.name, {e.name.lower() for e in entries}.__contains__) or "隐藏的" * bool(of.attributes & HIDDEN or of.name.startswith(".")) if of else ""
        if why and key(here) not in named:
            of.closed = why
            continue
        guard = key(here) if why else guard
        for e in entries:
            if e.name != e.name.rstrip(". ") or _DEVICE.fullmatch(e.name):  # Windows takes "a.txt." for a.txt, and the other file would go; and nul for no file at all
                left.setdefault(ODD, []).append(os.path.join(inside, e.name))
                continue
            with contextlib.suppress(OSError):  # gone while it was looked at
                f = _entry(os.path.join(here, e.name), inside, e.stat(follow_symlinks=False), guard)
                out.append(f)
                if deep and f.folder and not f.link:
                    todo.append((f, os.path.join(inside, e.name), f.path, guard))
    return out, left


class _Bounds(paths.Real):
    """What is not touched, by where it really is."""
    NOT = "不能移动，也不能改名"

    def __init__(self, cwd: str):
        super().__init__()

        def of(*names: str) -> list[str]:
            return [p for v in names if (p := os.environ.get(v))]
        self.home, self.cwd = self.at(Path.home()), self.at(cwd) if cwd else ""
        self.windows = [self.at(p) for p in of("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")]
        self.fixed = {k for p in (Path.home(), *paths.known_folders().values(), *of("OneDrive", "APPDATA", "LOCALAPPDATA"), *paths.startup_folders()) for k in (key(p), self.at(p))}

    def of_windows(self, k: str) -> bool:
        """Where Windows and the programs live."""
        return recycle.inside(k) or any(within(k, p) for p in self.windows)

    def too_wide(self, folder: str) -> bool:
        """A drive, the user's own folder: with all that is in it, too much for one list."""
        k = self.at(folder)
        return within(self.home, k) or os.path.dirname(k) == k

    def stays(self, folder: str) -> str:
        """Why this folder stays where it is and is called what it is; "" when it may go."""
        k = self.of(folder)
        if self.cwd and within(self.cwd, k):
            return f"这是这个对话的工作文件夹，{self.NOT}"
        return f"这是 Windows 用的文件夹，{self.NOT}" if any(within(p, k) for p in self.fixed) else ""


def planned(folder: str | Path, rules: Any, *, recursive: bool = False, sort: str = "", refuse: Callable[[str], str] = lambda p: "", cwd: str = "",
            stop: threading.Event | None = None) -> Moves:
    """The whole list. ValueError: why there can be none. refuse: why this file is not to be touched, "" when it may be."""
    folder, only = os.path.abspath(paths.plain(folder)), ""
    if not there(folder):
        raise ValueError(f"没有这个文件夹：{folder}")
    if not os.path.isdir(long(folder)):
        folder, only = os.path.split(folder)
    told, bounds = _rules(rules, folder, only, recursive), _Bounds(cwd)
    m = Moves(folder, folders=[x for r in told for x in r.folders])
    found, m.left = _seen(folder, told, recursive, only, bounds, stop)
    chosen = _chosen(m, told, found, recursive, refuse, bounds, stop)
    if len(chosen) > MOST:
        raise ValueError(f"一次最多动 {MOST} 个，这里有 {len(chosen)} 个。用 files 或 dates 分几次")
    if sort == "date":
        chosen.sort(key=lambda x: (x[0].when, x[0].order))
    else:
        chosen.sort(key=lambda x: (x[1].exact.get(key(x[0].path), (0,))[0] if not sort else 0, _natural(x[0].inside), x[0].order))
    for r in told:
        r.settle([f for f, rule in chosen if rule is r])
    _give_places(m, chosen, stop)
    _check(m, refuse, bounds)
    _in_order(m)
    return m


def _seen(folder: str, told: list[_Rule], recursive: bool, only: str, bounds: _Bounds, stop: threading.Event | None) -> tuple[list[_File], dict[str, list[str]]]:
    """What the rules are to be asked about."""
    deep = recursive or any(r.deep for r in told)
    if bounds.of_windows(bounds.at(folder)):
        raise ValueError(f"{folder} 是 Windows 和程序放东西的地方，里面的不能动")
    if deep and bounds.too_wide(folder):
        raise ValueError(f"{folder} 里什么都有，不能连子文件夹一起动。path 指定到具体的文件夹")
    try:
        found, left = _look(folder, deep, stop, {k for r in told for k in r.named})
    except PermissionError:
        raise ValueError(f"没有权限打开这个文件夹：{folder}") from None
    return [f for f in found if not only or key(f.path) == key(os.path.join(folder, only))], left


def _called_by_name(told: list[_Rule], found: list[_File], m: Moves) -> list[_File]:
    """The files that a rule names and that are not among those in the folder: further down, or somewhere else."""
    have, near, out = {key(f.path) for f in found}, {}, []
    for k, (_, at) in {k: v for r in told for k, v in r.exact.items()}.items():
        if k in have:
            continue
        up = os.path.dirname(at)
        if up not in near:
            near[up] = {key(f.path): f for f in _look(up, False)[0]} if os.path.isdir(long(up)) else {}
        if f := near[up].get(k):
            f.inside = os.path.relpath(up, m.folder) if within(key(up), key(m.folder)) and key(up) != key(m.folder) else ""
            out.append(f)
        else:
            m.missing.append(os.path.relpath(at, m.folder) if within(k, key(m.folder)) else at)
    return out


def _chosen(m: Moves, told: list[_Rule], found: list[_File], recursive: bool, refuse: Callable[[str], str], bounds: _Bounds, stop: threading.Event | None) -> list[tuple[_File, _Rule]]:
    """Which files, each with the rule it goes by."""
    out, rest, by_the_heap = [], [], any(r.shapes or r.kinds or r.empties is not None for r in told if not r.skip)
    used, late = set(), set()  # rules that have a file, rules whose files another one has
    found = found + _called_by_name(told, found, m)
    called = {f.name.lower() for f in found}
    for f in found:
        if stop is not None and stop.is_set():
            raise ValueError("停下了")
        rule, name, ending = next((r for r in told if r.takes(f, recursive)), None), f.name.lower(), apart(f.name)[1].lower()
        rule = rule or next((r for r in told if r.swaps and r.fits(f, recursive)), None)  # its name is right already
        if rule is not None and key(f.path) not in rule.exact:  # who calls it by its name goes before a pattern, and so does who leaves its folder alone
            rule = next((r for r in told if r.skip and r.span is None and r.holds(f) or key(f.path) in r.exact and r.rivals(rule) and r.takes(f, recursive)), rule)
        by_name = rule is not None and rule.names(f, recursive)
        used.add(rule)
        if rule is not None and not rule.skip:
            late.update(r for r in told if r not in used and r not in late and r.takes(f, recursive))
        private = f.attributes & HIDDEN or name.startswith((".", "~$")) or name in _OF_THE_SYSTEM
        if rule is None:
            if f.closed and not private:
                m.stays(f.closed, f.name)
            elif by_the_heap and not private and (recursive or not f.inside) and not (f.folder and recursive):  # of files that are named, nobody asks what else is there
                rest.append(("文件夹" if f.folder else "其余的文件", f.name))
        elif rule.skip:
            if not any(up in rule.exact for up in itertools.islice(upward(key(f.path)), 1, None)):  # else its folder is told of
                m.stays("说了不动的", f.name)
            if f.folder:
                rule.exact.setdefault(key(f.path), (0, f.path))
        elif private and not by_name:
            if name not in _OF_THE_SYSTEM:
                m.stays("隐藏的", f.name)
        elif (ending[1:] in _HALF_DONE or name.endswith((".td.cfg", ".xltd.cfg"))) and not by_name and not rule.means(ending):
            m.stays("没下载完的", f.name)
        elif not by_name and (f.link or kind_of(name) == "快捷方式" and not rule.means(ending)):
            m.stays("快捷方式", f.name)
        elif not by_name and f.folder and (why := f.closed or _left_alone(f.name, lambda x: there(os.path.join(f.path, x)))):
            m.stays(why, f.name)
        elif why := refuse(f.path) or (bounds.stays(f.path) if f.folder else "") or ("这是 Windows 和程序放东西的地方，不能动" if bounds.of_windows(bounds.of(f.path)) else ""):
            if key(f.path) in rule.exact:
                raise ValueError(f"{f.name}：{why}")
            m.stays(ODD, f.name)
        else:
            out.append((f, rule))
    for why, name in sorted(rest, key=lambda x: x[0] == "文件夹"):
        m.stays(why, name)
    for r in told:
        its = [f for f in found if r.fits(f, recursive)] if r.swaps else []
        lost = [p for name, p in r.anywhere.items() if name not in called]
        m.missing += [p for p in lost if p not in m.missing]
        if r.what and r in late - used:
            m.covered.append(r.what)
        elif not its and len(lost) < len(r.pieces) and r.what not in ("", "*") and r not in used and (r.shapes or r.kinds or r.empties is not None or r.span is not None and any(there(at) for _, at in r.exact.values())):
            m.nothing.append(r.what)
        m.nothing += [f"名字里的“{x}”" for x in r.misses(its)]
    return out


class _Places:
    """The names that are given out: no two files get the same, and none gets that of a file that stays."""

    def __init__(self, leaving: Iterable[str]):
        self.leaving, self.given = {key(p) for p in leaving}, set()

    def free(self, p: str) -> bool:
        k = key(p)
        return k not in self.given and (k in self.leaving or not there(p))

    def beside(self, p: str, folder: bool) -> str:
        """That name, or the next one that is free: 名字 (2)."""
        up, name = os.path.split(p)
        stem, ending = (name, "") if folder else apart(name)
        m = re.fullmatch(r"(.+) \((\d{1,3})\)", stem)
        stem, i = (m[1], int(m[2])) if m else (stem, 1)
        while not self.free(p):
            i += 1
            p = os.path.join(up, f"{stem} ({i}){ending}")
        return p

    def highest(self, folder: str, shape: re.Pattern, kinds: set[str]) -> tuple[int, int]:
        """The highest number among the files there that are called like that already and stay, and how it is written. kinds: to
        pictures that get a number in front, 360_setup.exe is not the 360th."""
        try:
            names = os.listdir(long(folder))
        except OSError:
            names = []
        had = [m[1] for n in names if kind_of(n) in kinds and key(os.path.join(folder, n)) not in self.leaving and (m := shape.fullmatch(apart(n)[0])) and int(m[1]) < 1900]
        return max(((int(x), len(x)) for x in had), default=(0, 0))


def _give_places(m: Moves, chosen: list[tuple[_File, _Rule]], stop: threading.Event | None) -> None:
    places = _Places(f.path for f, _ in chosen)
    todo: list[tuple[_File, _Rule, str, str]] = []  # with the folder it goes to, and the name; "" for one that is numbered
    series: dict[tuple[str, str], list[Any]] = {}  # those that are numbered together -> [how many, what they are called like, the last number, their kinds]
    for f, r in chosen:
        if stop is not None and stop.is_set():
            raise ValueError("停下了")
        to, up = r.goes_to(f, m.folder), os.path.dirname(f.path)
        to = up if key(to) == key(up) else to  # as it is written on the disk
        if f.folder and within(key(to), key(f.path)) and key(f.path) not in r.exact:  # 归档 itself, when all folders go into 归档
            m.stays("要放进去的文件夹", f.name)
            places.leaving.discard(key(f.path))
        elif r.number:
            begins = int(r.number[2] or 0)
            before = _clean(_filled(r.rename[:r.number.start()], f, _ANY) + _NUMBER)[:-1]
            shape = re.escape(before + _NUMBER + _clean(_ANY + _FIELD.sub(_ANY, r.rename[r.number.end():]))[1:]).replace(_ANY, ".*").replace(_NUMBER, r"(\d{1,4})")
            s = series.setdefault((key(to), before.lower()), [0, re.compile(shape, re.I | re.S), begins, set()])
            s[0] += 1
            s[3].add(kind_of(f.name))
            todo.append((f, r, to, before))
        elif os.path.join(to, name := r.called(f)) == f.path:
            m.stays(AS_IT_IS, f.name)
            m.still += [f.name] if f.folder and r.to and not r.rename and not r.swaps else []
            places.leaving.discard(key(f.path))
        else:
            todo.append((f, r, to, name))
    widths = {}
    for k, s in series.items():
        last, wide = places.highest(k[0], s[1], s[3])
        s[2] = max(s[2], last)
        widths[k] = max(2, wide, len(str(s[2] + s[0])))
    for f, r, to, name in todo:
        if r.number:
            k = key(to), name.lower()
            wide, p = int(re.sub(r"\D", "", r.number[3] or "") or 0) or widths[k], ""
            while not p or not places.free(p):
                series[k][2] += 1
                p = os.path.join(to, r.called(f, str(series[k][2]).zfill(min(wide, 9))))
        else:
            p = places.beside(os.path.join(to, name), f.folder)
        places.given.add(key(p))
        if p == f.path:
            m.stays(AS_IT_IS, f.name)
        else:
            m.items.append(Item(f.path, p, f.folder, f.size))


def _check(m: Moves, refuse: Callable[[str], str], bounds: _Bounds) -> None:
    """Can it be done at all? Which folders are to be made for it, and what goes to another drive."""
    moving = {key(i.src) for i in m.items if i.folder}
    made: dict[str, str] = {}
    drives: dict[str, int] = {}  # folder (one that things go to by its key, one they are in as it is written) -> its drive
    comes: Counter = Counter()  # drive -> bytes

    def above(p: str) -> set[str]:
        out = set()
        while (up := os.path.dirname(p)) != p:
            out.add(up)
            p = up
        return out
    for i in m.items:
        name, up = os.path.basename(i.dst), os.path.dirname(i.dst)
        if len(name) > 255 or _DEVICE.fullmatch(name):
            raise ValueError(f"Windows 不收这样的名字：{name[:60]}")
        if len(i.dst) > LONGEST >= len(i.src):
            raise ValueError(f"{os.path.basename(i.src)} 放过去以后路径有 {len(i.dst)} 个字，超过 {LONGEST} 个很多程序就打不开了。换短一点的名字")
        if why := refuse(i.dst) or ("这是 Windows 和程序放东西的地方，不能往里放" if bounds.of_windows(bounds.at(up)) else ""):
            raise ValueError(f"{i.dst}：{why}")
        if moving and (above(key(i.src)) | above(key(i.dst))) & moving:
            raise ValueError(f"{os.path.basename(i.src)} 和它外面（或要去）的文件夹不能在同一次里都动，分两次做")
        if key(up) not in drives:
            new, p = [], up
            while not there(p):
                new.append(p)
                if os.path.dirname(p) == p:
                    raise ValueError(f"没有这个盘：{p}")
                p = os.path.dirname(p)
            if not os.path.isdir(long(p)):
                raise ValueError(f"{p} 是一个文件，不是文件夹")
            if odd := next((x for x in new if len(os.path.basename(x)) > 255 or _DEVICE.fullmatch(os.path.basename(x))), ""):
                raise ValueError(f"Windows 不收这样的名字：{os.path.basename(odd)[:60]}")
            made.update({key(x): x for x in new})
            drives[key(up)] = _drive(p)
        if (was := os.path.dirname(i.src)) not in drives:
            drives[was] = _drive(was)
        if drives[key(up)] != drives[was]:
            i.across, i.size = True, _weigh(i.src) if i.folder else i.size
            comes[drives[key(up)]] += i.size
            free = shutil.disk_usage(long(next(p for p in (up, *sorted(above(up), key=len, reverse=True)) if there(p)))).free
            if comes[drives[key(up)]] + 100 * 1024 * 1024 > free:
                raise ValueError(f"那个盘只剩 {in_words(free)}，放不下")
    if clash := next((i for i in m.items if key(i.dst) in made), None):  # the folder would be made first, and the name be taken
        raise ValueError(f"{os.path.basename(clash.dst)} 既是 {os.path.basename(clash.src)} 的新名字，又是别的文件要放进去的文件夹，分两次做")
    m.made = sorted(made.values(), key=lambda p: (p.count(os.sep), p))


def _drive(folder: str) -> int:
    return os.stat(long(folder)).st_dev


def _weigh(folder: str) -> int:
    total = 0
    for up, _, names in os.walk(long(folder, always=True)):
        for n in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(up, n)).st_size
    return total


PARKED = "~voice-claude 正在换名字 "  # how the name begins that a file has for a moment while two change places


def _in_order(m: Moves) -> None:
    """The steps, so that each finds its name free: what stands in the way goes first, and where that goes round in a circle,
    one of them waits under another name."""
    by_src, done = {key(i.src): i for i in m.items}, set()
    for first in m.items:
        chain, i = [], first
        while i is not None and key(i.src) not in done:
            done.add(key(i.src))
            chain.append(i)
            i = by_src.get(key(i.dst))
        if i is first and len(chain) > 1:
            if any(x.across for x in chain):
                raise ValueError(f"{os.path.basename(first.src)} 要和另一个盘上的互换位置，分两次做")
            waits = os.path.join(os.path.dirname(first.src), PARKED + uuid.uuid4().hex[:6])
            m.steps += [(first.src, waits, first), *((x.src, x.dst, x) for x in reversed(chain[1:])), (waits, first.dst, first)]
        else:
            for x in reversed(chain):
                m.steps += _file_by_file(m, x) if x.folder and x.across else [(x.src, x.dst, x)]


def _file_by_file(m: Moves, i: Item) -> list[tuple[str, str, Item]]:
    """A folder to another drive: Windows moves only files there."""
    out, top = [], long(i.src, always=True)
    if os.lstat(top).st_reparse_tag in _LINKS:  # what would go is what is in the folder it leads to
        raise ValueError(f"{os.path.basename(i.src)} 是指向别处的文件夹，不能搬到另一个盘")
    for up, dirs, names in os.walk(top):
        rel = os.path.relpath(up, top)
        here, to = os.path.normpath(os.path.join(i.src, rel)), os.path.normpath(os.path.join(i.dst, rel))
        if any(os.lstat(os.path.join(up, d)).st_reparse_tag in _LINKS for d in dirs):
            raise ValueError(f"{here} 里有指向别处的文件夹，不能搬到另一个盘")
        m.made.append(to)
        m.emptied.append(here)
        out += [(os.path.join(here, n), os.path.join(to, n), i) for n in names]
    return out


# ---------- doing it ----------

_ONE = threading.Lock()  # one renaming at a time: of two at the same moment, both conversations would be told that they have moved the file


def move(src: str, dst: str, stop: threading.Event | None = None) -> None:
    """One file or folder, never over another one (FileExistsError)."""
    try:
        with _ONE:
            os.rename(long(src), long(dst))
    except OSError as e:
        if getattr(e, "winerror", 0) != 17 or os.path.isdir(long(src)):  # 17: another drive
            raise
        _across(src, dst, stop)


def _half(p: str) -> str:
    """What a copy is called until all of it is there. For the same place always the same, so one that was left is found again."""
    return os.path.join(os.path.dirname(p), f"~voice-claude 正在复制 {os.path.basename(p)[:100]}.part")


def sweep(p: str) -> None:
    """The part of a copy for this place that is left when the program ended in the middle of it."""
    h = long(_half(p))
    if os.path.lexists(h):
        with contextlib.suppress(OSError):
            os.chmod(h, stat.S_IWRITE)
            os.unlink(h)


def _across(src: str, dst: str, stop: threading.Event | None) -> None:
    """A file to another drive: copied there under a name that says so; it gets its own name when all of it is on the disk, and
    only then goes here. So there is never half a film under the right name, and always one that is whole. stop ends it, and
    what there is of the copy goes."""
    a, b, h = long(src), long(dst), long(_half(dst))
    if os.path.lexists(b):
        raise FileExistsError(17, "taken", dst)
    sweep(dst)
    was = os.stat(a)
    big, word, some = ctypes.c_int64, ctypes.c_uint32, ctypes.c_void_p
    asks = ctypes.WINFUNCTYPE(word, big, big, big, big, word, word, some, some, some)
    goes_on = asks(lambda *_: 1 if stop is not None and stop.is_set() else 0)  # 1: end it
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CopyFileExW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, asks, some, some, word]
    k32.SetFileTime.argtypes, k32.FlushFileBuffers.argtypes = [some] * 4, [some]
    if not k32.CopyFileExW(a, h, goes_on, None, None, 0x1):  # not over anything
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        os.chmod(h, stat.S_IWRITE)
        with open(h, "r+b") as f:
            handle = msvcrt.get_osfhandle(f.fileno())
            born = big(getattr(was, "st_birthtime_ns", was.st_ctime_ns) // 100 + 116444736000000000)  # it is as old as before
            k32.SetFileTime(handle, ctypes.byref(born), None, None)
            if not k32.FlushFileBuffers(handle) and ctypes.get_last_error() != 1:  # 1: a drive that does not know how to
                raise ctypes.WinError(ctypes.get_last_error())
        now = os.stat(a)
        if (now.st_size, now.st_mtime_ns) != (was.st_size, was.st_mtime_ns):  # somebody writes to it: the copy is not all of it
            raise PermissionError(13, "in use", src)
        os.rename(h, b)
    except OSError:
        sweep(dst)
        raise
    read_only = was.st_file_attributes & READ_ONLY
    try:
        if read_only:
            os.chmod(a, stat.S_IWRITE)
        os.unlink(a)  # on a stick it may still be listed after that, until the last program closes it: it is gone all the same
    except OSError as e:
        if getattr(e, "winerror", 0) == 32 or 0 != which(src) == was.st_ino:  # it cannot be deleted here: then it has not moved. (Else somebody else has done it)
            if read_only:
                with contextlib.suppress(OSError):
                    os.chmod(a, stat.S_IREAD)
            files.remove(Path(b))
            raise PermissionError(13, "in use", src) from e
    if read_only:
        with contextlib.suppress(OSError):
            os.chmod(b, stat.S_IREAD)


class OutOfReach(OSError):
    """Nobody can say just now what is there; why not, in words."""


def absent(p: str) -> OSError:
    """Nothing is to be seen at p, on a drive that is there: it is gone, or the folder is not open to us."""
    for up in upward(os.path.dirname(os.path.abspath(p))):
        try:
            os.scandir(long(up)).close()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            return OutOfReach(e.errno, "没有权限打开那个文件夹", p)
        break
    return FileNotFoundError(2, "gone", p)


class Disk:
    """The files as they are (undo.py has another one, for what would be)."""

    def __init__(self):
        self.drives: dict[str, str] = {}

    def off(self, p: str) -> str:
        """In words, when its drive is not there just now. Asked once: a computer on the network that is switched off takes long to be missed."""
        drive = os.path.splitdrive(os.path.abspath(p))[0].upper()
        if drive not in self.drives:
            self.drives[drive] = "" if os.path.isdir(drive + os.sep) else f"{drive[0]} 盘没有接上" if len(drive) == 2 else f"{drive} 连不上"
        return self.drives[drive]

    def there(self, p: str) -> bool:
        return there(p)

    def move(self, a: str, b: str, stop: threading.Event | None = None) -> None:
        self._reach(a, b)
        if not there(a):
            raise absent(a)
        try:
            os.makedirs(long(os.path.dirname(b)), exist_ok=True)
            move(a, b, stop)
        except OSError:
            self.drives.clear()  # taken out meanwhile?
            self._reach(a, b)
            raise

    def _reach(self, *some: str) -> None:
        if why := next(filter(None, map(self.off, some)), ""):
            raise OutOfReach(2, why)


def run(steps: list[tuple[str, str]], disk: Disk, stop: threading.Event | None = None) -> tuple[list[tuple[str, str]], dict[int, OSError | None]]:
    """The steps, one after the other: what was moved from where to where, and which steps were not taken and why (None: it was
    stopped before them). A circle that does not close is undone: nothing is left under a name that was only for a moment."""
    done: list[tuple[str, str]] = []
    failed: dict[int, OSError | None] = {}

    def every(which: Iterable[int]) -> None:
        for n in which:
            if stop is not None and stop.is_set():
                failed.setdefault(n, None)
                continue
            try:
                disk.move(*steps[n], stop)
                done.append(steps[n])
                failed.pop(n, None)
            except OSError as e:
                failed[n] = e
    every(range(len(steps)))
    if any(isinstance(e, PermissionError) for e in failed.values()):  # something had it open for a moment: a virus scanner, the search
        (stop or threading.Event()).wait(1.0)
        every(sorted(failed))
    for n in [n for n in sorted(failed) if parked(steps[n][0]) and disk.there(steps[n][0])]:
        waits, wanted, circle = steps[n][0], steps[n][1], []
        first = next(k for k, (_, to) in enumerate(steps) if to == waits)
        for k in reversed(range(first, n)):  # other steps may stand between those of the circle
            if steps[k][0] == wanted or k == first:
                circle.append(k)
                wanted = steps[k][1]
        for k in [k for k in circle if k not in failed]:
            a, b = steps[k]
            with contextlib.suppress(OSError):
                disk.move(b, a)
                done.remove(steps[k])
                failed[k] = failed[n]
        if disk.there(waits):  # not even that: under the next name that is free, then
            stem, ending = apart(os.path.basename(steps[first][0]))
            for to in (os.path.join(os.path.dirname(waits), f"{stem} ({i}){ending}") for i in range(2, 1000)):
                with contextlib.suppress(OSError):
                    disk.move(waits, to)
                    done.append((waits, to))
                    break
    return done, failed


def why_not(e: OSError | None) -> str:
    code = getattr(e, "winerror", None) or 0
    if e is None or code == 1235:
        return "停下了"
    if isinstance(e, OutOfReach):
        return e.strerror
    if isinstance(e, FileExistsError):
        return "名字被占了"
    if isinstance(e, FileNotFoundError):
        return "找不到了"
    if 358 <= code <= 404:
        return "只在云端，没有下载下来"
    if isinstance(e, PermissionError):
        return "正开着，或者没有权限"
    return {112: "盘满了", 39: "盘满了"}.get(code) or e.strerror or str(e)


def carry_out(m: Moves, stop: threading.Event | None = None, disk: Disk | None = None) -> None:
    """After it, m.steps are those that were taken, m.items what went, and m.failed is the rest."""
    for d in m.made:
        with contextlib.suppress(OSError):
            os.makedirs(long(d), exist_ok=True)
    done, failed = run([(a, b) for a, b, _ in m.steps], disk or Disk(), stop)
    whose, not_gone = {key(a): i for a, _, i in m.steps}, Counter(m.steps[n][2].src for n in failed)
    for n, e in sorted(failed.items()):
        i = m.steps[n][2]
        went = sum(x is i for _, _, x in m.steps) - not_gone[i.src] if i.folder and i.across else 0
        there_yet = whose.get(key(i.dst))  # one of the list that should have made room for it
        why = f"名字还被 {os.path.basename(there_yet.src)} 占着" if isinstance(e, FileExistsError) and there_yet and there_yet.src in not_gone else why_not(e)
        m.failed.setdefault(i.src, (f"只移了 {went} 个文件，{not_gone[i.src]} 个没动：" if went else "") + why)
    m.steps = [(a, b, whose[key(a)]) for a, b in done]
    ended = {id(i): b for _, b, i in m.steps}
    m.items = [i for i in m.items if id(i) in ended or i.folder and i.src not in m.failed]  # (or an empty folder, to another drive)
    for i in m.items:
        i.dst = i.dst if i.folder and i.across else ended[id(i)]
    went = {key(i.src) for i in m.items if i.folder and i.across}
    m.emptied = [d for d in reversed(m.emptied) if any(up in went for up in upward(key(d))) and gone(d)]
    used = set()
    for up in {os.path.dirname(key(b)) for _, b, _ in m.steps} | {key(i.dst) for i in m.items if i.folder and i.across}:
        while up not in used:
            used.add(up)
            up = os.path.dirname(up)
    whole = [key(i.dst) for i in m.items if i.folder and i.across]  # with what is empty in it
    m.made = [d for d in reversed(m.made) if key(d) in used or any(within(key(d), w) for w in whole) or not gone(d)][::-1]


def parked(p: str) -> bool:
    return os.path.basename(p).startswith(PARKED)


def gone(folder: str) -> bool:
    """An empty folder goes; is it gone?"""
    with contextlib.suppress(OSError):
        os.rmdir(long(folder))
    return not there(folder)
