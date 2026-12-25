"""Skills of the user's own: a folder with a SKILL.md, and what belongs to it, that came from somewhere else.

What is looked at is copied into our own folder first; what the user is shown is read from that copy, and that very copy is
what gets installed. When a file of an installed one is changed later, it is out of use until the user switches it on again.
For every engine a skill is a text to be read and followed: nothing in it runs by itself (Claude Code would run a plugin's
hooks and its !`commands`), and each step the model makes of it goes past the user like any other."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import threading
import time
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import deletes, files, paths, risk

log = logging.getLogger(__name__)

SKILL = "SKILL.md"
MOST_FILES, MOST_BYTES, MOST_TEXT, MOST_AT_ONCE = 500, 30 * 1024 * 1024, 200_000, 30
READ_SCRIPT, READ_SCRIPTS, READ_COMMANDS = 60_000, 100, 1000  # characters of a script, scripts and commands that are gone through for what is dangerous; of more it is said
NAME, DESCRIPTION = 40, 600  # characters
KEPT_LOOKS = 5  # what was looked at and not installed, the last ones
_JUNK = {".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv", "__macosx", ".idea", ".vscode", "$recycle.bin"}
_LEFT_BEHIND = {"desktop.ini", "thumbs.db", ".ds_store"}
_SCRIPTS = {".py", ".pyw", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".sh", ".bash", ".zsh", ".fish", ".vbs", ".rb", ".pl", ".php", ".lua", ".r", ".ahk"}
_PROGRAMS = {".exe", ".dll", ".msi", ".com", ".scr", ".lnk", ".hta", ".wsf", ".reg", ".cpl", ".pyd", ".node", ".so", ".jar", ".pyz", ".pyc", ".vbe", ".jse", ".scpt"}
_DATA = {".json", ".jsonl", ".csv", ".tsv", ".log", ".db", ".sqlite", ".sqlite3", ".lock", ".tmp", ".bak", ".cache", ".pkl", ".npy", ".parquet", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
         ".mp3", ".wav", ".m4a", ".mp4", ".mov", ".pdf", ".docx", ".xlsx", ".pptx", ".zip", ".ttf", ".otf", ".woff", ".woff2"}  # what it may write down for itself as it works
_STEERS = {"package.json", "deno.json", "composer.json", "hooks.json", ".mcp.json"}  # says what is run
_LOCK = threading.RLock()


class Refused(ValueError):
    """Why it cannot be installed, in words for the user."""


def one_line(text: str) -> str:
    """Without line breaks, and without what cannot be seen: a name would look like another one, or write a line of its own into the prompt."""
    return " ".join("".join(c if unicodedata.category(c) not in ("Cc", "Cf") else " " if c.isspace() else "" for c in text).split())


def visible(text: str) -> str:
    """With what cannot be seen, or turns the rest around, written out (\\u202e)."""
    return "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf") else f"\\u{ord(c):04x}" for c in text)


def cut(text: str, most: int) -> str:
    """As much of it as there is room for; that something is missing is said."""
    return text if len(text) <= most else f"{text[:most]}…（还有 {len(text) - most} 字）"


@dataclass
class Found:
    """One skill as it lies in our folder, looked at and not installed yet."""
    name: str
    description: str
    folder: Path  # the copy
    source: str
    text: str = ""
    files: list[str] = field(default_factory=list)
    size: int = 0
    runs: list[dict[str, str]] = field(default_factory=list)  # {"what": a command or a script, "why": what is dangerous about it}
    more_runs: int = 0
    wants: list[str] = field(default_factory=list)  # what it would have for itself and does not get
    prints: dict[str, str] = field(default_factory=dict)  # of all its files, as they were looked at
    problem: str = ""  # one among several that cannot be installed


# ---------- reading ----------

def text_of(path: Path) -> str:
    """UTF-8, or what Windows' own editors have written. Refused when it is no text."""
    raw = files.read_bytes(path)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    for code in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(code)
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            return text
    raise Refused(f"{path.name} 不是文字文件，打不开。")


def front(text: str) -> tuple[dict[str, str], str]:
    """(the fields at the top, what comes after them). As much of YAML as such a file uses: key: value, quotes, a list, and a
    value that goes on over several lines (>, | or only indented)."""
    lines = re.split(r"\r\n?|\n", text.lstrip("\ufeff"))
    end = next((i for i, x in enumerate(lines[1:], 1) if x.strip() in ("---", "...")), 0) if lines and lines[0].strip() == "---" else 0
    out: dict[str, str] = {}
    i = 1
    while i < end:
        m = re.match(r"([\w.-]+)\s*([:：])(\s*)(.*)$", lines[i].rstrip())
        i += 1
        if not m or not (m[3] or not m[4] or m[2] == "：" or m[1].lower() in ("name", "description")):  # (by hand it is often written without the space)
            continue
        value, more = m[4].strip(), []
        while i < end and (not lines[i].strip() or lines[i][0] in " \t" or lines[i].startswith("- ")):
            more.append(lines[i].strip())
            i += 1
        more = [x for x in more if x]
        if re.fullmatch(r"[>|][+-]?\d?[+-]?", value):
            value = (" " if value[0] == ">" else "\n").join(more)
        elif not value and more and all(x.startswith("- ") for x in more):
            value = "、".join(_plain(x[2:]) for x in more)
        elif value[:1] == "[":
            value = "、".join(_plain(x) for x in " ".join([value, *more]).strip("[] ").split(",") if x.strip())
        else:
            value = _plain(" ".join([value, *more]))
        out[m[1].lower()] = value
    return out, "\n".join(lines[end + 1 if end else 0:])


def _plain(value: str) -> str:
    value = value.strip()
    if value[:1] in ('"', "'") and (at := value.rfind(value[0])) > 0:
        inner = value[1:at]
        return inner.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\") if value[0] == '"' else inner.replace("''", "'")
    return re.sub(r"\s+#.*$", "", value)


_FENCE = re.compile(r"\s*(`{3,}|~{3,})\s*\{?\.?([\w+-]*)")
_QUOTE = re.compile(r"^(?:\s{0,3}>\s?)+")
_UNIX, _PS, _DOS = {"bash", "sh", "zsh", "fish"}, {"powershell", "ps1", "pwsh", "ps"}, {"cmd", "bat", "batch", "dos"}
_SHELLS = _UNIX | _PS | _DOS | {"shell", "console", "terminal", "shellsession"}
_CODE = {"python": "python", "py": "python", "python3": "python", "ipython": "python", "javascript": "javascript", "js": "javascript", "node": "javascript", "mjs": "javascript", "jsx": "javascript",
         "typescript": "typescript", "ts": "typescript", "tsx": "typescript", "ruby": "ruby", "rb": "ruby", "perl": "perl", "php": "php", "lua": "lua", "r": "r", "vbscript": "vbscript", "vbs": "vbscript"}
_PROMPT = re.compile(r"^(?:\$|>|PS[^>\n]{0,80}>|[A-Za-z]:\\[^>\n]{0,80}>)\s+")
_REMARK = re.compile(r"#|::|//(?:\s|$)|@?rem(?:\s|$)", re.I)  # (//server/share/x.exe is none)
_BEGINS = (r"(?:sudo\s+)?(?:python[\d.]*|py|node|npx|npm|pnpm|yarn|bun|bunx|deno|pip[\d.]*|pipx|uv|uvx|conda|bash|sh|powershell|pwsh|cmd|curl|wget|iwr|irm|"
           r"invoke-\w+|git|gh|docker|winget|choco|scoop|start|start-process|reg|schtasks|sc|net|rm|del|rd|rmdir|remove-item|ri|copy|move|cp|mv|robocopy|xcopy|ssh|scp|rsync|"
           r"claude|codex|ffmpeg|pandoc|magick|java|go|cargo|dotnet|ruby|perl|php|chmod|osascript|open|\.{1,2}[\\/][\w./\\-]+)")
_COMMAND = re.compile(rf"^{_BEGINS}(?:\.exe|\.cmd)?(?:\s+\S|$)", re.I)
_ENGLISH = re.compile(r"^(?:open|start|go|copy|move|net)\s", re.I)  # words of a sentence as well: a command has a path or an option after them
_FOR_SURE = re.compile(r"[\w.*:-]+[\\/]|\b[\w-]+\.\w{1,5}\b|\s[-/]{1,2}\w|\*|^go\s+(?:run|build|mod|install|get|test|tool|generate)\b|^net\s+(?:use|user|stop|start|share|view|localgroup)\b", re.I)
_INLINE = re.compile(rf"!?`({_BEGINS}(?:\.exe|\.cmd)?\s+[^`\n]{{2,2000}})`|!`([^`\n]{{2,2000}})`", re.I)


def _goes_on(line: str, kind: str) -> bool:
    """The next line belongs to this one. (In a .bat a path may end in a backslash.)"""
    return len(line) < 5000 and (line.endswith("\\") if kind in _UNIX else bool(re.search(r"(?:^|\s)`$", line)) if kind in _PS else line.endswith("^") if kind in _DOS
                                 else bool(re.search(r"(?:^|\s)[\\`^]$", line)))


def _reading(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """(the command lines that a text tells its reader to run, in the order they stand there; the pieces of code in it, by language).
    Errs toward taking a line for a command: what is left out here is not shown."""
    found: list[str] = []
    code: dict[str, list[str]] = {}
    mark, kind, quoted = "", "", False  # mark: the box we are in was opened with it
    begun, sure = "", False  # begun: a command that goes on in the next line; sure: it is one, whatever it begins with

    def over(command: str) -> None:
        nonlocal begun
        begun = ""
        if command and (sure or _COMMAND.match(command) and (not _ENGLISH.match(command) or _FOR_SURE.search(command))):
            found.append(command)

    def line_of_a_box(line: str) -> None:
        nonlocal begun, sure
        line = line.strip()
        if not begun:
            bare = _PROMPT.sub("", line)
            sure, line = kind in _SHELLS or bare != line, bare
            if _REMARK.match(line):
                return
        line = f"{begun} {line}".strip()
        if _goes_on(line, kind):
            begun = line[:-1].rstrip()
        else:
            over(line)

    for line in text.splitlines():
        bare = _QUOTE.sub("", line) if quoted or not mark else line
        m = _FENCE.match(bare)
        if m and not mark:
            over(begun)
            mark, kind, quoted = m[1], re.split(r"[-+]", m[2].lower())[0], bare != line
            if kind in _CODE:
                code.setdefault(_CODE[kind], []).append("")
        elif m and m[1].startswith(mark) and not bare.strip().strip(mark[0]):
            over(begun)
            mark, kind, quoted = "", "", False
        elif not mark:
            told = [(m[1] or m[2]).strip() for m in _INLINE.finditer(line[:20_000])]
            found += told
            if not told and re.match(r" {4}|\t", line):  # a box without a mark
                line_of_a_box(line)
            else:
                over(begun)
        elif kind in _CODE:
            code[_CODE[kind]][-1] += bare + "\n"
        else:
            line_of_a_box(bare)
    over(begun)
    return list(dict.fromkeys(found)), code


def commands_in(text: str) -> list[str]:
    """The command lines that a text tells its reader to run."""
    return _reading(text)[0]


def _in_code(text: str) -> list[str]:
    """What is dangerous in a language of its own: only what shows without understanding it."""
    return ["删除"] * bool(risk.CODE_DELETES.search(text)) + [risk.ONLINE] * bool(risk.posts(text))


def _starts_with_its_program(path: Path) -> str:
    """What its first line says it is run by (#!/bin/bash)."""
    try:
        with open(path, "rb") as f:
            first = f.readline(200)
    except OSError:
        return ""
    return first[2:].decode("utf-8", "replace").strip() if first[:2] == b"#!" else ""


def _is_run(folder: Path, name: str) -> bool:
    kind = Path(name).suffix.lower()
    return kind in _SCRIPTS or kind in _PROGRAMS or not kind and bool(_starts_with_its_program(folder / name))


def _in_a_script(path: Path) -> str:
    """What is dangerous in it, in a few words. A shell's script is read like a command line."""
    kind = path.suffix.lower()
    if kind in _PROGRAMS:
        return "程序，看不到里面"
    try:
        text = text_of(path)
    except (OSError, Refused):
        return "看不到里面"
    text, more = text[:READ_SCRIPT], ["太长，后面的没看"] if len(text) > READ_SCRIPT else []
    if kind in (".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".sh", ".bash", ".zsh", ".fish") or not kind and not re.search("python|node|ruby|perl|php", _starts_with_its_program(path)):
        text = "\n".join(x for x in text.splitlines() if not re.match(r"\s*(?:#|::|@?rem\b)", x, re.I))
        return "、".join([why for _, why, _ in risk.dangers(text, exists=lambda p: False) if why][:2] + more)
    return "、".join(_in_code(text) + more)


def _lacking(command: str, names: set[str]) -> str:
    """The script that it wants to run, when that was not brought along: somebody has saved the SKILL.md alone."""
    for m in re.finditer(r"(?<![\w./\\:~-])(?:scripts?|bin|tools?)[\\/](?:[\w-]+[\\/])*([\w-]+(\.\w{1,5}))\b", command.replace("./", "").replace(".\\", "")):
        if m[2].lower() in _SCRIPTS and m[1].lower() not in names:
            return f"没有 {m[0]} 这个文件"
    return ""


def _runs(folder: Path, names: list[str]) -> tuple[list[dict[str, str]], int]:
    """What would run, the dangerous ones first: its commands, the code in its texts, and the scripts and programs it brings along."""
    commands: list[str] = []
    rows: list[dict[str, str]] = []
    for name in sorted((n for n in names if n.lower().endswith((".md", ".markdown", ".mdx", ".txt", ".rst"))), key=lambda n: n != SKILL):
        try:
            some, code = _reading(text_of(folder / name))
        except (OSError, Refused):
            continue
        commands += some
        rows += [{"what": f"{visible(name)} 里的 {kind} 代码（{len(pieces)} 段）", "why": "、".join(_in_code("\n".join(pieces)))} for kind, pieces in code.items()]
    commands, there = list(dict.fromkeys(commands)), {n.split("/")[-1].lower() for n in names}
    rows = [{"what": visible(cut(c, 1000)), "why": next((why for _, why, _ in risk.dangers(c, exists=lambda p: False) if why), "") or _lacking(c, there)} for c in commands[:READ_COMMANDS]] + rows
    if len(commands) > READ_COMMANDS:
        rows.append({"what": f"另外 {len(commands) - READ_COMMANDS} 条命令", "why": "太多，没看"})
    said = "\n".join(commands).replace("\\", "/")
    for i, n in enumerate(n for n in names if _is_run(folder, n)):
        if (why := _in_a_script(folder / n) if i < READ_SCRIPTS else "太多，没看里面") or n not in said:  # (one that a command names already is not told twice)
            rows.append({"what": visible(n), "why": why})
    rows.sort(key=lambda r: (not r["why"], r["why"].startswith("没有 ")))
    return rows[:40], max(0, len(rows) - 40)


# ---------- taking it in ----------

def _safe(name: str, taken: Iterable[str] = ()) -> str:
    """A folder's name for it."""
    s = re.sub(r"[<>:\"/\\|?*\x00-\x1f]+", "-", name).strip(" .-")[:NAME].rstrip(" .") or "skill"
    s = f"{s}-" if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", s.split(".")[0]) else s
    used, out, n = {t.lower() for t in taken}, s, 2
    while out.lower() in used:
        out, n = f"{s}-{n}", n + 1
    return out


def _link(path: str | os.DirEntry) -> bool:
    """A link or a junction: it leads out of the folder."""
    st = os.lstat(path)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400 and getattr(st, "st_reparse_tag", 0) in (0xA0000003, 0xA000000C))


def _folders_with_one(top: Path) -> list[Path]:
    """Where a SKILL.md lies: here, or up to five folders deeper (GitHub's own, plugins/a/skills/b)."""
    out, seen, now = [], 0, [(top, 0)]
    while now and len(out) <= MOST_AT_ONCE and seen < 4000:
        folder, deep = now.pop(0)
        seen += 1
        try:
            inside = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            continue
        if any(e.name.lower() == "skill.md" and e.is_file() for e in inside):
            out.append(folder)
            continue  # what is in it belongs to it
        if deep < 5:
            now += [(Path(e.path), deep + 1) for e in inside if e.name.lower() not in _JUNK and not _link(e) and e.is_dir()]
    return out


def _copy(folder: Path, to: Path) -> None:
    count = size = 0
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d.lower() not in _JUNK and not _link(os.path.join(here, d))]
        for name in names:
            src = Path(here, name)
            if _link(src) or name.lower() in _LEFT_BEHIND:
                continue
            count, size = count + 1, size + src.stat().st_size
            if count > MOST_FILES or size > MOST_BYTES:
                raise Refused(f"「{folder.name}」太大：最多 {MOST_FILES} 个文件、{MOST_BYTES >> 20} MB。选技能自己的那个文件夹。")
            dst = _fits(to / src.relative_to(folder))
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def _fits(path: Path) -> Path:
    if len(str(path)) > 250:  # (what Windows takes of a path)
        raise Refused(f"里面 {path.name} 的路径太长：把它上面几层文件夹的名字改短，再来一次。")
    return path


def _unzip(path: Path, to: Path) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            count = size = 0
            for info in z.infolist():
                name = info.filename
                if not info.flag_bits & 0x800:  # not said to be UTF-8: Chinese programs write GBK, Python reads it as cp437
                    raw = info.orig_filename.encode("cp437", "replace")
                    for code in ("utf-8", "gb18030"):
                        try:
                            name = raw.decode(code)
                            break
                        except UnicodeDecodeError:
                            continue
                parts = [p for p in re.split(r"[\\/]+", name) if p not in ("", ".")]
                if name[:1] in ("/", "\\") or any(p == ".." or ":" in p for p in parts):
                    raise Refused("压缩包里有文件要放到别的文件夹去，没有装。")
                if not parts or info.is_dir() or name.endswith("/") or {p.lower() for p in parts} & _JUNK or stat.S_ISLNK(info.external_attr >> 16):
                    continue
                if info.flag_bits & 1:
                    raise Refused("压缩包有密码：先解压，再选那个文件夹。")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):  # rare, and one of them can unfold to any size at once
                    raise Refused("这种压缩包打不开：先解压，再选那个文件夹。")
                count, size = count + 1, size + info.file_size
                if count > MOST_FILES * 4 or size > MOST_BYTES * 2:
                    raise Refused(f"压缩包里的东西太多：先解压，再选技能自己的那个文件夹（最多 {MOST_FILES} 个文件、{MOST_BYTES >> 20} MB）。")
                dst = _fits(to.joinpath(*[_safe_part(p) for p in parts]))
                dst.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(dst, "wb") as f:
                    shutil.copyfileobj(src, f, 1 << 20)  # (never more than it says is in it; when there is more, it is broken)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, OSError) as e:
        log.info("a zip cannot be read: %s", e)
        raise Refused(f"「{path.name}」打不开：不是 zip，或者坏了。") from e


def _safe_part(name: str) -> str:
    return re.sub(r"[<>:\"|?*\x00-\x1f]", "-", name).rstrip(" .") or "-"


def _staged() -> Path:
    """A new place for what is looked at. The oldest ones go."""
    top = paths.OWN_SKILLS_DIR / ".looked"
    top.mkdir(parents=True, exist_ok=True)
    for old in sorted((p for p in top.iterdir() if p.is_dir()), key=lambda p: p.name)[:-KEPT_LOOKS]:
        shutil.rmtree(old, ignore_errors=True)
    place = top / f"{int(time.time() * 1000):013d}-{uuid.uuid4().hex[:4]}"
    place.mkdir()
    return place


def look(source: str) -> list[Found]:
    """What is there to install: a folder, a zip (.skill is one) or a single .md. Each is copied first and read from the copy."""
    source = paths.plain(source.strip().strip('"“”').strip())
    path = Path(os.path.expanduser(source))
    if not source or not path.exists():
        raise Refused(f"没有这个文件或文件夹：{source}")
    kind = path.suffix.lower()
    if path.is_file() and kind not in (".zip", ".skill", ".md"):
        raise Refused("技能只认文件夹、.zip 和 .md。" + ("这种压缩包先解压，再选那个文件夹。" if kind in (".rar", ".7z", ".gz", ".tar", ".tgz") else ""))
    place = _staged()
    try:
        if path.is_dir():
            there = _folders_with_one(path)
        elif kind == ".md":
            there = [_its_folder(path) or path]
        else:
            _unzip(path, place / ".zip")
            there = _folders_with_one(place / ".zip")
        if not there:
            raise Refused(f"「{path.name}」里没有 SKILL.md，不是技能。")
        if len(there) > MOST_AT_ONCE:
            raise Refused(f"「{path.name}」里的技能太多，一次最多看 {MOST_AT_ONCE} 个：选其中一个的文件夹。")
        out = []
        for i, one in enumerate(there):
            to = place / str(i)
            to.mkdir()
            try:
                if one.is_dir():
                    _copy(one, to)
            except Refused:  # the .md was pointed at, and lies among other things
                if path.is_dir() or kind != ".md":
                    raise
                shutil.rmtree(to, ignore_errors=True)
                to.mkdir()
                one = path
            if one.is_file():
                shutil.copyfile(one, to / SKILL)
            named = path.stem if one.is_file() or one == place / ".zip" else one.name
            source = str(path) if len(there) == 1 else f"{path}（{one.name}）"
            try:
                found = _read(to, named, source)
            except Refused as e:
                if len(there) == 1:
                    raise
                found = Found(name=named[:NAME], description="", folder=to, source=source, text="", files=[], size=0, problem=str(e))  # the others are all right
            taken = {f.name.lower() for f in out}
            found.name = next(n for k in range(1, len(there) + 1) if (n := found.name if k == 1 else f"{found.name[:NAME - len(str(k)) - 1]} {k}").lower() not in taken)
            out.append(found)
        return out
    except OSError as e:
        log.info("a skill could not be looked at: %s", e)
        raise Refused(f"读不了「{path.name}」：{e.strerror or e}。") from e
    finally:
        shutil.rmtree(place / ".zip", ignore_errors=True)


def _its_folder(path: Path) -> Path | None:
    """A SKILL.md stands for the folder it lies in, unless that is one for all sorts of things."""
    top = path.resolve().parent
    common = {Path.home(), Path(top.anchor), *(p.resolve() for p in paths.known_folders().values())}
    return top if path.name.lower() == "skill.md" and top not in common else None


def _read(folder: Path, named: str, source: str) -> Found:
    main = next(p for p in folder.iterdir() if p.name.lower() == "skill.md")
    text = text_of(main)
    if len(text) > MOST_TEXT:
        raise Refused(f"「{named}」的 SKILL.md 太长，最多 {MOST_TEXT // 10_000} 万字。")
    if main.name != SKILL or main.read_bytes() != text.encode("utf-8"):  # one name and one encoding, for every engine's own way of reading
        main.unlink()
        (folder / SKILL).write_bytes(text.encode("utf-8", "replace"))
    fields, body = front(text)
    name = one_line(fields.get("name") or ("" if named.lower() == "skill" else named) or "技能")[:NAME].strip() or "技能"
    first = next((x.strip() for x in body.splitlines() if x.strip() and not x.lstrip().startswith(("#", "```", "---", "|", "<", "!["))), "")
    description = one_line(fields.get("description") or first)[:DESCRIPTION]
    if not description:
        raise Refused(f"「{name}」没有写它是做什么的：在 SKILL.md 开头加一行 description。")
    names = sorted(str(p.relative_to(folder)).replace("\\", "/") for p in folder.rglob("*") if p.is_file())
    runs, more = _runs(folder, names)
    return Found(name=name, description=description, folder=folder, source=source, text=text, files=names,
                 size=sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()), runs=runs, more_runs=more, wants=_wants(fields), prints=prints(folder))


def _wants(fields: dict[str, str]) -> list[str]:
    """What it would have for itself, by its own words. Here it gets none of it."""
    tools = next((fields[k] for k in ("allowed-tools", "allowed_tools") if fields.get(k)), "")
    return ([f"想不问就用 {tools[:200]}：照样按「权限」里的设置"] if tools else []) + (["想自动执行 hooks：不会执行"] if "hooks" in fields else [])


# ---------- the installed ones ----------

_KNOWN: dict[tuple, str] = {}  # (file, size, time) -> what stood in it


def _print_of(path: Path, anew: bool = False) -> str:
    """What is in this file, in one word; "" when it is not there."""
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if anew or key not in _KNOWN:
            if len(_KNOWN) > 5000:
                _KNOWN.clear()
            _KNOWN[key] = hashlib.sha256(files.read_bytes(path)).hexdigest()[:24]
        return _KNOWN[key]
    except OSError:
        return ""


def prints(folder: Path, anew: bool = False) -> dict[str, str]:
    """Of all its files."""
    return {name: _print_of(folder / name, anew) for p in folder.rglob("*") if p.is_file() and p.name.lower() not in _LEFT_BEHIND
            and not {x.lower() for x in p.relative_to(folder).parts} & _JUNK and (name := str(p.relative_to(folder)).replace("\\", "/"))}


def _counts(name: str) -> bool:
    """It is read or run, or says what is: an installed one of these must stay as it is. What the skill writes down for itself is its own business."""
    name = name.split("/")[-1].lower()
    return name in _STEERS or Path(name).suffix not in _DATA


def _new_scripts(row: dict[str, Any]) -> list[str]:
    """That lie beside an installed one now: it may take them for what it wants to import."""
    folder, had = folder_of(row), row.get("prints") or {}
    beside = {n.rpartition("/")[0] for n in had if Path(n).suffix.lower() in _SCRIPTS | _PROGRAMS}
    out = []
    for place in sorted(beside):
        try:
            here = [e.name for e in os.scandir(folder / place) if Path(e.name).suffix.lower() in _SCRIPTS | _PROGRAMS and e.is_file()]
        except OSError:
            continue
        out += [n for n in sorted(f"{place}/{x}".lstrip("/") for x in here) if n not in had]
    return out


def changed(row: dict[str, Any]) -> list[str]:
    """Its files that are not as they were when the user said yes to them. Any other new one does nothing until one of these names it."""
    folder = folder_of(row)
    return [name for name, was in (row.get("prints") or {}).items() if _print_of(folder / name) != was] + _new_scripts(row)


GONE, CHANGED = "文件不在了", "改过了"


def _rows() -> list[dict[str, Any]]:
    """(The file may have been edited by hand.)"""
    return [{**r, "description": one_line(str(r.get("description") or "")), "prints": r["prints"] if isinstance(r.get("prints"), dict) else {}}
            for r in files.read_rows(paths.OWN_SKILLS_FILE) if isinstance(r.get("name"), str) and r["name"] and r.get("folder")]


def _write(rows: list[dict[str, Any]]) -> None:
    files.write_json(paths.OWN_SKILLS_FILE, rows)


def folder_of(row: dict[str, Any]) -> Path:
    return paths.OWN_SKILLS_DIR / Path(str(row["folder"])).name


def problem(row: dict[str, Any]) -> str:
    """Why it is not in use although it is switched on."""
    return GONE if not (folder_of(row) / SKILL).is_file() else CHANGED if changed(row) else ""


def load() -> list[dict[str, Any]]:
    """Every installed one: name, description, from, at, on, problem, path."""
    with _LOCK:
        return [{**r, "on": bool(r.get("on", True)), "problem": problem(r), "path": str(folder_of(r) / SKILL)} for r in _rows()]


def find(name: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """By its name; by a part of it when that is only in one."""
    said = " ".join(name.split()).strip("「」“”\"'").lower()
    exact = [r for r in rows if r["name"].lower() == said]
    part = [r for r in rows if said and (said in r["name"].lower() or r["name"].lower() in said)]
    return exact[0] if exact else part[0] if len(part) == 1 else None


def install(found: Found) -> dict[str, Any]:
    """What was looked at takes its place. One of the same name is replaced; what it was goes to the bin."""
    with _LOCK:
        if found.problem:
            raise Refused(found.problem)
        if not (found.folder / SKILL).is_file():
            raise Refused("看过的那一份已经不在了：重新选一次。")
        if prints(found.folder, anew=True) != found.prints:
            raise Refused(f"「{found.name}」的文件在看过以后变了：重新选一次。")
        rows = _rows()
        old = next((r for r in rows if r["name"].lower() == found.name.lower()), None)
        if old is not None:
            _to_bin(old)
            rows.remove(old)
        there = [p.name for p in paths.OWN_SKILLS_DIR.iterdir()] if paths.OWN_SKILLS_DIR.is_dir() else []
        folder = _safe(found.name, there)
        try:
            files.move(found.folder, paths.OWN_SKILLS_DIR / folder)
        except OSError as e:
            _write(rows)
            raise Refused(f"「{found.name}」没有放进去：{e.strerror or e}。" + ("原来的那个在回收站里。" if old is not None else "")) from e
        row = {"name": found.name, "description": found.description, "folder": folder, "from": found.source, "at": time.time(), "on": True, "prints": {n: p for n, p in found.prints.items() if _counts(n)}}
        _write([*rows, row])
        return row


def _prints_now(row: dict[str, Any]) -> dict[str, str]:
    """Of those that count, as they are now: the ones that were installed, and new scripts. (What it has written itself stays its own business.)"""
    folder = folder_of(row)
    return {n: p for n in [*(row.get("prints") or {}), *_new_scripts(row)] if (p := _print_of(folder / n, anew=True))}


def seen(row: dict[str, Any]) -> str:
    """All that counts in one word: what somebody was shown of it is what is there."""
    return hashlib.sha256(repr(sorted(_prints_now(row).items())).encode("utf-8", "replace")).hexdigest()[:16]


def switch(name: str, on: bool, as_seen: str = "") -> dict[str, Any]:
    """On: also what was changed in it is all right now. as_seen: what the user was shown (seen)."""
    with _LOCK:
        rows = _rows()
        row = next((r for r in rows if r["name"] == name), None)
        if row is None:
            raise Refused(f"没有「{name}」这个技能。")
        if on:
            folder = folder_of(row)
            if not (folder / SKILL).is_file():
                raise Refused(f"「{name}」的文件不在了：移除它，再装一次。")
            if as_seen and seen(row) != as_seen:
                raise Refused(f"「{name}」的文件刚刚又变了，没有启用：再看一次。")
            if changed(row):
                fields, _ = front(text_of(folder / SKILL))
                row.update(description=one_line(fields.get("description") or row["description"])[:DESCRIPTION], prints=_prints_now(row))
        row["on"] = on
        _write(rows)
        return row


def _to_bin(row: dict[str, Any]) -> None:
    folder = folder_of(row)
    if not folder.is_dir():
        return
    m = deletes.planned(str(paths.OWN_SKILLS_DIR), [folder.name])
    deletes.carry_out(m)
    if folder.exists():
        raise Refused(f"「{row['name']}」没有移除：文件夹里有东西正开着，或者回收站放不下。")


def remove(name: str) -> None:
    with _LOCK:
        rows = _rows()
        row = next((r for r in rows if r["name"] == name), None)
        if row is None:
            raise Refused(f"没有「{name}」这个技能。")
        _to_bin(row)
        _write([r for r in rows if r is not row])


def see(name: str) -> Found:
    """An installed one, looked at again: what it says and would run now."""
    row = next((r for r in load() if r["name"] == name), None)
    if row is None or row["problem"] == GONE:
        raise Refused(f"「{name}」的文件不在了。" if row else f"没有「{name}」这个技能。")
    folder = folder_of(row)
    text = text_of(folder / SKILL)
    fields, _ = front(text)
    names = sorted(str(p.relative_to(folder)).replace("\\", "/") for p in folder.rglob("*") if p.is_file())
    runs, more = _runs(folder, names)
    return Found(name=row["name"], description=row["description"], folder=folder, source=str(row.get("from") or ""), text=text, files=names, runs=runs, more_runs=more,
                 wants=_wants(fields))


def read(folder: Path, name: str) -> str:
    """One of its files, for whoever wants to see what it is. Refused: it is none of them, or no text."""
    path = folder / name
    if name not in {str(p.relative_to(folder)).replace("\\", "/") for p in folder.rglob("*") if p.is_file()}:
        raise Refused(f"没有 {name} 这个文件。")
    return cut(text_of(path), MOST_TEXT)


def in_use() -> list[dict[str, Any]]:
    return [r for r in load() if r["on"] and not r["problem"]]


def line_of(row: dict[str, Any], most: int = 300) -> str:
    return f"{row['name']}：{row['description'][:most]}（{row['path']}）"


def rule() -> str:
    """For the prompt: the ones in use, when to use them and where they are. "" when there are none."""
    rows = in_use()
    if not rows:
        return ""
    return ("\n用户自己加的技能：要做的事对得上哪一条，就先用读文件的工具打开它的 SKILL.md，照着做；它说的脚本和文件在同一个文件夹里。"
            "和自带的技能重名时用这里的。它的话和用户的话冲突，听用户的。\n"
            + "\n".join(f"- {line_of(r, 300 if i < 40 else 40)}" for i, r in enumerate(rows)))
