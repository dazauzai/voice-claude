"""What is not done, whoever says yes to it and whatever the permissions say: a command that takes a whole drive, the user's own folder or those of
Windows, that formats a drive or deletes the restore points. And what no command takes, only delete_files with its list: the whole desktop, all of
文档 and the like. A yes to a question about a command is said quickly, and none of this comes back.

risk.py errs toward asking. This must be sure: whatever is not surely the whole of such a place is asked about as before."""
from __future__ import annotations

import bisect
import logging
import os
import re
from functools import cached_property
from pathlib import Path
from typing import Iterator, NamedTuple

from . import moves, paths, recycle, risk

log = logging.getLogger(__name__)

SHELLS = ("Bash", "PowerShell", "Monitor")  # Claude Code's own tools that run a command
SAYS = "不做："  # how the answer to such a command begins (the page and the note of a turn know it by that)
ASKS = "清空回收站要先问用户。改用 run_in_background 运行（那里是 cmd，写成 powershell -Command \"Clear-RecycleBin -Force\"）：它会写明里面有多少、拿不回来，用户点头才清空。"
NEVER, SYSTEM, LISTED, SLIP = "never", "system", "listed", "slip"


class No(NamedTuple):
    what: str  # 删掉整个 D 盘
    told: str  # what the model hears
    kind: str = NEVER  # LISTED: delete_files may do it; SLIP: the line went wrong, and was not meant that way


# ---------- the places ----------

_CORE = ("System32", r"System32\drivers", r"System32\config", r"System32\DriverStore", "SysWOW64", "WinSxS", "servicing", "SystemApps", "Boot", "Fonts",
         "Installer", "Microsoft.NET", "assembly", "INF", "SystemResources")


def _places() -> Iterator[tuple[str, str, str, str]]:
    """(the folder, what it is called, NEVER | SYSTEM | LISTED, how delete_files is told of it), the wider ones first."""
    env, home = os.environ.get, Path.home()
    if home.parent.name.lower() == "users":
        yield str(home.parent), "所有用户的文件夹", NEVER, ""
    yield str(home), "整个用户文件夹", NEVER, ""
    windows, data = env("SystemRoot") or r"C:\Windows", env("APPDATA") or str(home / "AppData" / "Roaming")
    for folder in (windows, *(os.path.join(windows, x) for x in _CORE)):
        yield folder, "Windows 的系统文件夹", SYSTEM, ""
    for folder in filter(None, dict.fromkeys(map(env, ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")))):
        for inside in ("", "Common Files", "WindowsApps"):
            yield os.path.join(folder, inside), "装程序的文件夹", SYSTEM, ""
    for folder in filter(None, (env("ProgramData"), env("ProgramData") and os.path.join(env("ProgramData"), "Microsoft"))):
        yield folder, "所有程序共用的数据", SYSTEM, ""
    for folder in (os.path.dirname(data), data, env("LOCALAPPDATA")):
        if folder:
            yield folder, "所有程序的设置和数据", NEVER, ""
    for folder in filter(None, dict.fromkeys(map(env, ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")))):
        yield folder, "整个 OneDrive", LISTED, folder
    for name, folder in paths.known_folders().items():
        yield str(folder), "整个桌面" if name == "桌面" else f"整个「{name}」文件夹", LISTED, str(folder)  # (文档 may be a folder of the project)


def _key(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


def _within(p: str, folder: str) -> bool:
    return p == folder or p.startswith(folder.rstrip("\\/") + os.sep)


class _Known:
    """What is looked up once for a line, however often it is asked about: the places, and what the line says of its names."""

    def __init__(self, line: str, outer: _Known | None = None) -> None:
        self.line, self.outer, self.real = line, outer, paths.Real()  # outer: of the line that this one stands in, whose shell may have filled in its names
        self._empty: dict[tuple[bool, str], bool] = {}

    @cached_property
    def places(self) -> list[tuple[set[str], str, str, str]]:
        return [({_key(place), _key(place) if risk.elsewhere(place) else self.real.at(place)}, called, kind, name) for place, called, kind, name in _places()]

    @cached_property
    def stops_at_an_error(self) -> bool:
        return bool(_STOPS_THEN.search(self.line))

    @cached_property
    def may_set_names(self) -> bool:
        return bool(_MAY_SET.search(self.line))

    @cached_property
    def may_set_env(self) -> bool:
        return bool(_MAY_SET_ENV.search(self.line))

    def is_empty(self, env: bool, name: str) -> bool:
        """Nothing in the line gives it a value, and each command has a shell of its own: what one of them sets, the next does not know."""
        if (env, name) not in self._empty:
            self._empty[env, name] = self._looks_empty(env, name) and (self.outer is None or self.outer.is_empty(env, name))
        return self._empty[env, name]

    def _looks_empty(self, env: bool, name: str) -> bool:
        if name.isdigit() or name.lower() in map(str.lower, os.environ) or (self.may_set_env if env else name.lower() in _ITS_OWN or self.may_set_names):
            return False
        if env:
            return not re.search(rf"env:{name}\}}?[\"']?\s*(?:=|,)|\b(?:export|set)\s+[\"']?{name}=", self.line, re.I)
        return not re.search(rf"(?<![\w$%{{:]){name}(?!\w)|\$\{{?{name}\}}?\s*(?:[-+*/]?=(?!=)|in\b|\+\+|,[^=;\n]*=)|\]\s*\${name}\b|\$\{{?(?:script|global|local|private|using):{name}\b|\$\{{{name}:?=", self.line, re.I)

    def whole(self, folder: str, inside: bool) -> tuple[str, str, str] | None:
        """(which kind, what it is called, how delete_files is told of it) when all of such a place goes with this folder. inside: with what is
        in it (else a link goes by itself)."""
        p = os.path.abspath(paths.plain(folder))
        near = not risk.elsewhere(p)  # (nobody knocks at another computer for this)
        keys = [_key(p), *([self.real.at(p) if inside else self.real.of(p)] if near else [])]  # (a drive of the network by the letter that it has here)
        if root := next((k for k in keys if os.path.dirname(k) == k), ""):
            drive = os.path.splitdrive(root)[0]
            return NEVER, f"整个共享文件夹 {drive}" if drive.startswith("\\\\") else f"整个 {drive[:1].upper()} 盘", ""
        for place, called, kind, name in self.places:
            if any(_within(at, k) for at in place for k in keys):
                return kind, called if kind == LISTED else f"{called}（{p}）", name
        users = Path.home().parent
        if users.name.lower() == "users" and any(os.path.dirname(k) == _key(str(users)) and os.path.basename(k) != "public" for k in keys):
            return NEVER, f"整个用户文件夹（{p}）", ""
        return None


# ---------- the line, step by step ----------

class _Step(NamedTuple):
    after: str  # what stands before it: | ; && ( { …
    depth: int  # in how many ( and { it stands
    words: list[str]


_NO_VARIABLE = "\x01"  # a $ in '…' is only a $


_REMARKS = re.compile(r"(\"[^\"]*\"|'[^']*')|<#.*?#>|(?<![^\s;&|(){}])#[^\n]*", re.S)
_IN_BRACKETS = re.compile(r"\"[^\"]*\"|'[^']*'|[()]")
_BACKQUOTED = re.compile(r"`([a-z][\w./-]*\s[^`\n]*)`(?=[\s;|&)]|$)", re.I)  # rm `find …`, but not the `n of PowerShell
_A_PIPE_NEXT = re.compile(r"\s{0,200}\|(?!\|)")


def _closes(line: str, at: int) -> int:
    """Where the bracket closes that opens there."""
    depth = 0
    for m in _IN_BRACKETS.finditer(line, at):
        depth += {"(": 1, ")": -1}.get(m.group(0), 0)
        if not depth:
            return m.start()
    return len(line)


def _steps(line: str, level: int = 0) -> list[_Step]:
    out: list[_Step] = []
    words: list[str] = []
    word: str | None = None
    after, depth, own, skip, i = "", 0, 0, False, 0  # own: brackets that belong to a name: D:\资料(旧). skip: the next word is where the output goes

    def ends() -> None:
        nonlocal word, skip
        if word is not None and not skip:
            words.append(word)
        skip = skip and word is None
        word = None

    while i < len(line):
        c, more = line[i], line[i + 1:i + 2]
        if c in "\"'":
            end = line.find(c, i + 1)
            end = len(line) if end < 0 else end
            text = line[i + 1:end]
            word, i = (word or "") + (text.replace("$", _NO_VARIABLE) if c == "'" else text), end + 1
            continue
        if c.isspace() and c != "\n":
            ends()
        elif c == "\n" and (word is None and not words and after in ("|", "&&", "||") or _A_PIPE_NEXT.match(line, i)):  # the line goes on
            ends()
        elif c == "\\" and more == " " and word and "/" in word and not re.search(r"[\\:]", word):  # /d/My\ Files
            word, i = word + " ", i + 1
        elif c == "(" and word == "$" and (not words or words[-1] == "="):  # $all = $(Get-ChildItem D:\)
            word = None
            continue
        elif c == "(" and word and word[-1] == "$" or c == "`" and word is None and (m := _BACKQUOTED.match(line, i)):  # what a command puts out: one word that nobody knows from here
            to = _closes(line, i) if c == "(" else m.end() - 1
            inside = line[i + 1:to]
            if level < 5 and {"-and", "-or"}.isdisjoint(words):
                out += [_Step(s.after or "(", depth + 1 + s.depth, s.words) for s in _steps(inside, level + 1)]
            word, i = f"{word or '$'}({inside})", to
        elif c in "({" and word and (re.search(r"[\\/~]", word) or word[-1] == "$") or c == "{" and more == "}":  # (${name})
            word, own = (word or "") + c, own + 1
        elif c in ")}" and own:
            word, own = (word or "") + c, own - 1
        elif c == "@" and more == "(" and word is None:
            pass
        elif c in "<>":
            if word is not None and (not re.fullmatch(r"[\d*]", word) or word == "*" and all(w[0] in "-/" for w in words[1:] if w)):  # del /q *>nul, but not x *>$null
                ends()
            word, i = None, i + (more == c)
            if m := re.match(r"&\d", line[i + 1:]):
                i += len(m.group(0))
            else:
                skip = True
        elif c in ";|&(){}\n":
            ends()
            out.append(_Step(after, depth, words))
            words, own, skip = [], 0, False
            after, i = (c + c, i + 1) if c in "|&" and more == c else (c, i)
            depth += (c in "({") - (c in ")}")
        else:
            word = (word or "") + c
        i += 1
    ends()
    return [s for s in [*out, _Step(after, depth, words)] if s.words]


_SPECIAL = re.compile(r"(\$\(\s*)?\[(?:system\.)?environment\]::getfolderpath\(\s*(?:[\"']|\[(?:system\.)?environment[+.]specialfolder\]::)(\w+)[\"']?\s*\)(?(1)\s*\))", re.I)
_ALONE = re.compile(r"(?:(?<![\w.\]$@])(?<!\bin)(?<!\bin\s)|(?<![\w$])@)\(\s*((?:\"[^\"\n]*\"|'[^'\n]*')(?:\s*,\s*(?:\"[^\"\n]*\"|'[^'\n]*'))*)\s*\)", re.I)  # Remove-Item ("D:\\a"): brackets round nothing but names
_BARE_VALUE = re.compile(r"(\$\w+\s*=\s*)(\$env:\w+|\$home)(?=\s*(?:[;\n}]|$))", re.I)
_SETS_HERE = re.compile(r"(?:^|[;&\n(]|\bexport\s|\blocal\s)[^\S\n]*(\w+)=(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|\"']+)|(?<![\w-])set\s+(\")?(\w+)=((?(3)[^\"\n]*|[^&|\n]*))", re.I)


# other ways to write the same
_ALSO = [(re.compile(x, re.I), to) for x, to in (
    (r"\$\(\s*(?:pwd|get-location|gl)\s*\)(?:\.path\b)?", "$PWD"), (r"\$\{(HOME|USERPROFILE):\?[^}\n]*\}", r"$\1"),
    (r"\$\(\s*\$env:(\w+)\s*\)", r"${env:\1}"), (r"(\$env:\w+|\$home)\s*\+\s*([\"'])([^\"'\n$]*)\2", r'"\1\3"'),
    (r"[\"']\$\(\s*(\$\w+(?:\.(?:fullname|pspath))?)\s*\)[\"']", r"\1"), (r"\$\(\s*\$(\w+)\s*\)", r"${\1}"),
    (r"\[(?:system\.)?io\.directory\]::(?:get|enumerate)(?:filesystementries|directories|files)\(\s*(\"[^\"\n]*\"|'[^'\n]*'|\$\w+)\s*\)", r"Get-ChildItem \1"))]


# there $USERPROFILE is what $env:USERPROFILE is to PowerShell, where it would be a name without a value
_OF_BASH = re.compile(r"(?<![\w.-])rm\s+(?:-\w+\s+)*-(?:\w*r\w*f|\w*f\w*r|r\s+-f|f\s+-r)\b|(?<![\w.-])find\s[^;|\n]*\s-(?:exec|delete|mindepth)\b|[;\n][^\S\n]*(?:done|fi)\b")
_ENV_OF_BASH = re.compile(r"\$\{?(USERPROFILE|LOCALAPPDATA|APPDATA|ONEDRIVE|OneDrive|PROGRAMDATA|ProgramData|SYSTEMROOT|SystemRoot|WINDIR|windir|PROGRAMFILES|ProgramFiles)(?::\?[^}\n]*)?(?!\w)\}?")
# a choice that leaves out nothing but what Windows itself keeps there
_ALL_THE_SAME = re.compile(r"\|\s*(?:where-object|where|\?)\s*(?:-filterscript\s*)?\{?\s*(?:(?:\$_\.)?(?:full|base)?name\s+-(?:notin|c?ne|notlike|notmatch)\s+@?\(?\s*"
                           r"(?:[\"'](?:system volume information|\$recycle\.bin|recycler|desktop\.ini|thumbs\.db|(?:page|hiber|swap)file?\.sys)[\"'](?:\s*,)?\s*)+\)?\s*(?:-and\s+)?)+\}?(?=\s*\|)", re.I)


def _special(m: re.Match) -> str:
    env, known, home = os.environ.get, paths.known_folders(), str(Path.home())
    name = m.group(2).lower()
    p = {"desktop": known.get("桌面"), "desktopdirectory": known.get("桌面"), "mydocuments": known.get("文档"), "personal": known.get("文档"), "mypictures": known.get("图片"),
         "mymusic": known.get("音乐"), "myvideos": known.get("视频"), "userprofile": home, "applicationdata": env("APPDATA"), "localapplicationdata": env("LOCALAPPDATA"),
         "commonapplicationdata": env("ProgramData"), "windows": env("SystemRoot"), "programfiles": env("ProgramFiles")}.get(name)
    return m.group(0) if not p else str(p) if m.group(1) else f'"{p}"'


def _written_out(line: str) -> str:
    """With the folders that Windows is asked for, and with what the line itself sets a name to."""
    for was, now in _ALSO:
        line = was.sub(now, line)
    if _OF_BASH.search(line):
        line = _ENV_OF_BASH.sub(r"%\1%", line)
    line = _ALONE.sub(lambda m: " " + m.group(1), _BARE_VALUE.sub(r'\1"\2"', _SPECIAL.sub(_special, line)))
    for m in risk._ASSIGNED.finditer(line):  # "${drive}:\*"
        name, value = m.group(1), m.group(2)[1:-1]
        if "$" not in value and len(re.findall(rf"\$\{{?{name}\}}?\s*=(?!=)", line, re.I)) == 1:
            line = re.sub(rf"\$\{{{name}\}}", lambda _, v=value: v, line, flags=re.I)
    values: dict[str, set[str]] = {}
    for m in _SETS_HERE.finditer(line):
        values.setdefault(m.group(1) or m.group(4), set()).add((m.group(2) or m.group(5) or "").strip().strip("\"'"))
    for name, found in values.items():
        if len(found) == 1 and (value := next(iter(found))) and len(value) < 300:
            line = re.sub(rf"\$\{{{name}(?::?\?[^}}\n]*)?\}}|\${name}(?!\w)|%{name}%", lambda m, v=value: v, line)
    return _ALONE.sub(lambda m: " " + m.group(1), risk._filled_in(line))


_RUN_A_LINE = {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "dash", "wsl"}
_OF_DISKS = {"format", "diskpart", "vssadmin", "wmic", "wbadmin"}
# words before the program that is run; what they are given goes with them
_BEFORE = {"do", "then", "else", "try", "finally", "sudo", "gsudo", "doas", "nohup", "time", "command", "exec", "call", "env", "builtin", "!"}


def _bare(words: list[str]) -> tuple[list[str], bool]:
    """(the step without what only starts it: sudo, do, cmd /c, xargs -0, does it run in WSL)"""
    linux = False
    for _ in range(12):
        if words and (m := re.fullmatch(r"(@?(?:rd|rmdir|del|erase|dir|format))(/[a-z/:]+)|(cd|chdir)([\\/.].*)", words[0], re.I)):  # rd/s/q, cd\\
            words = [m.group(1) or m.group(3), m.group(2) or m.group(4), *words[1:]]
        first = _verb(words[0]) if words else ""
        if len(words) > 1 and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0], re.S):  # LC_ALL=C rm …
            words = words[1:]
        elif first in ("timeout", "nice", "ionice", "stdbuf") and (n := next((n for n, w in enumerate(words) if n and not re.match(r"-|\d", w)), 0)):
            words = words[n:]
        elif first in _BEFORE:
            words = words[1:]
        elif first == "if" and len(words) > 3 and "exist" in map(str.lower, words[1:3]):
            words = words[4 if words[1].lower() == "not" else 3:]
        elif first == "cmd" and (n := next((n for n, w in enumerate(words) if re.fullmatch(r"//?[ckr]", w, re.I)), 0)):
            words = [re.sub(r"^//(?=[a-z]{1,2}$)", "/", w, flags=re.I) for w in words[n + 1:]]  # (//s: so that Git Bash leaves it alone)
        elif first in ("powershell", "pwsh") and (n := next((n for n, w in enumerate(words) if re.fullmatch(r"-c(?:o\w*)?", w, re.I)), 0) or _plainly(words)):
            words = words[n + (words[n][:1] == "-"):]
        elif first == "wsl":
            linux, words = True, words[1:]
            while words and words[0].startswith("-"):
                words = words[2 if words[0] in ("-d", "-u", "--distribution", "--user", "--cd") else 1:]
        elif first in ("start", "start-process", "saps") and (n := next((n for n, w in enumerate(words) if _verb(w) in _RUN_A_LINE | _OF_DISKS), 0)):
            words = re.sub(r"[,\"']", " ", " ".join(words[n:])).split()
        elif first in ("npx", "bunx", "pnpx"):
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[1:]
        elif first == "xargs":
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[2 if re.fullmatch(r"-[InPLd]", words[0]) else 1:]
        else:
            break
    return words, linux


def _plainly(words: list[str]) -> int:
    """Where the line begins in: powershell -NoProfile Remove-Item D:\\* (0: there is none)"""
    n = 1
    while n < len(words) and words[n][:1] == "-":
        if re.fullmatch(r"-(?:|f(?:ile)?|e|ec|enc\w*)", words[n], re.I):
            return 0
        n += 2 if re.fullmatch(r"-(?:ex\w*|ep|w|win\w*|v\w*|ou\w*|in\w*|if|of|conf\w*|psc\w*|sett\w*|wo\w*|wd)", words[n], re.I) else 1
    return n if n < len(words) and not re.search(r"\.psm?1$|^\x01|\s", words[n], re.I) else 0


def _started(words: list[str]) -> str:
    """The line that Start-Process gives to a shell or to a program for drives: … cmd -Verb RunAs -ArgumentList '/c …'"""
    if _verb(words[0]) not in ("start", "start-process", "saps"):
        return ""
    out, value = [], False
    for w in words[next((n for n, w in enumerate(words) if n and _verb(w.rstrip(",")) in _RUN_A_LINE | _OF_DISKS), len(words)):]:
        if value or re.fullmatch(r"-(?:verb|windowstyle|workingdirectory|credential|redirect\w+)", w, re.I):
            value = not value
        elif not re.fullmatch(r"-(?:arg\w*|filepath|wait|passthru|nonewwindow)", w, re.I):
            out.append(w.replace(",", " "))
    return " ".join(out).replace("`$", "$").replace(_NO_VARIABLE, "$")


def _verb(word: str) -> str:
    return re.sub(r"\.(?:exe|com|cmd|bat)$|(?<=\w)@[\w.^~]+$", "", re.split(r"[\\/]", word.lstrip("@"))[-1].lower())


# ---------- what a step is about ----------

_ALL = {"*", "*.*", "**", "?*", "*?"}
_DELETES = {"rm", "rmdir", "rd", "del", "erase", "remove-item", "ri", "rimraf", "del-cli"}
_LISTS = {"get-childitem", "gci", "dir", "ls", "get-item", "gi"}
_GOES = {"cd", "chdir", "sl", "pushd", "set-location", "push-location", "popd", "pop-location"}
_PICKS = {"where-object", "where", "?", "select-string", "sls", "grep", "egrep", "findstr", "rg", "out-gridview", "ogv", "if", "elseif", "elif", "switch", "case",
          "head", "tail", "awk", "sed", "compare-object", "group-object", "test", "[", "[["}
# these hand on all that they get. After any other step of a pipe nobody knows from here what is left
_HANDS_ON = {"foreach-object", "foreach", "%", "sort-object", "sort", "select-object", "select", "tee-object", "tee", "write-host", "write-output", "out-null", "unblock-file", "xargs",
             "resolve-path", "rvpa", "convert-path", "cvpa", "takeown", "icacls", "attrib", ".foreach", ".fullname", ".pspath", ".name"}
_SLASHES = {"rd", "rmdir", "del", "erase", "dir", "format", "robocopy"}  # to these /s is a switch, to the others a folder
_WITH_A_VALUE = re.compile(r"-(?:e(?:a|v|rror(?:action|variable))|wa|warningaction|o(?:v|utvariable)|depth|stream|credential|attributes|exc\w*)$")
_PICKING = re.compile(r"-(?:inc\w*|fil(?:t\w*)?)$")
_NAMED = re.compile(r"-(?:pa\w*|lp|lit\w*|pspath)$")
_FINDS_SOME = re.compile(r"-(?:i?name|i?path|i?wholename|i?regex|i?lname|size|empty|user|group|perm|[acm](?:time|min)|newer\w*|inum|links|samefile|xtype)$")
_COMPARES = re.compile(r"-[ci]?(?:not)?(?:like|match|eq|ne|in|contains|split|replace|[lg][te])$", re.I)
# steps that make no folder. After any other nobody knows from here whether one is there that was not there before
_MAKES_NONE = _GOES | _LISTS | _DELETES | {"echo", "pwd", "type", "cat", "gc", "gl", "cls", "clear", "whoami", "hostname", "date", "sleep", "chcp", "title", "set", "setlocal", "rem", "if", "for",
                                           "foreach", "while", "test", "[", "[[", "do", "then", "else", "try", "%", "?", "where", "findstr", "grep", "true", ":", "wsl"}


class _What(NamedTuple):
    names: list[str]  # * at the end: all that is in it
    deep: bool  # with everything below
    some: bool  # not all of it: *.tmp, the ones over 1 GB
    folders: bool = False  # only the folders: taken without what is in them, only the empty ones go


def _said(verb: str, words: list[str]) -> _What | None:
    """What a step names; None when it only shows what it would do."""
    names, deep, some, flag = [], False, False, ""
    for w in words:
        low, goes_on = w.lower(), w.endswith(",")
        if flag:
            if _PICKING.match(flag):
                some = some or any(x.strip() not in _ALL for x in low.split(",") if x.strip())
            elif _NAMED.match(flag):
                names += filter(None, w.split(","))
            flag = flag if goes_on else ""
        elif re.match(r"--?[a-z]", low):
            name, _, value = low.partition(":")
            if re.fullmatch(r"-(?:whatif|wi)", name) and value != "$false":
                return None
            deep = deep or value != "$false" and (name in ("-re", "-rec", "-recu", "-recur", "-recurs", "-recurse", "--recursive") or bool(re.fullmatch(r"-[rfvdi]*r[rfvdi]*", name)))
            if _PICKING.match(name) and value:
                some = some or value not in _ALL
            elif not value and (_WITH_A_VALUE.match(name) or _PICKING.match(name) or _NAMED.match(name)):
                flag = name
        elif verb in _SLASHES and re.fullmatch(r"(?:/-?[a-z]{1,8}(?::[^\s/]*)?)+", low):  # /s /q, /s/q
            deep = deep or "/s" in re.findall(r"/[a-z]+", low)
        else:
            names += filter(None, w.split(","))
    return _What(names, deep, some)


def _listed(verb: str, words: list[str]) -> _What | None:
    """What a listing gives to the steps after it: Get-ChildItem D:\\ -Recurse, find /d -type f"""
    if verb == "find":
        n = next((n for n, w in enumerate(words) if w[:1] in "-(!" and w), len(words))
        joined = " ".join(words)
        return _What([f"{w}/*" for w in words[:n] or ["."]], "-maxdepth" not in words, any(_FINDS_SOME.match(w) for w in words[n:]) or bool(re.search(r"-type [^fd]", joined)), "-type d" in joined)
    said = _said(verb, words)
    if said is None:
        return None
    each, said = said.names or ["."], said._replace(folders=any(re.fullmatch(r"-(?:directory|ad)|/a:?d", w, re.I) for w in words))
    return said._replace(names=each if verb in ("get-item", "gi") else [n if re.search(r"[*?]", n) else n.rstrip("\\/") + "\\*" for n in each])


# ---------- a name that is empty ----------

# what a shell sets by itself, or may bring along: nobody knows from here what is in it
_ITS_OWN = set("_ psitem args input this matches error host pid pshome psscriptroot pscommandpath profile home pwd lastexitcode ofs true false event sender "
               "myinvocation psversiontable stacktrace executioncontext pscmdlet psboundparameters switch foreach oldpwd user username logname hostname shell tmpdir tmp "
               "temp random seconds ifs path".split())
_MAY_SET = re.compile(r"\b(?:function|filter|param|class|read|eval|source|ipmo|import-module|get-variable|mapfile|readarray|getopts|set-variable|sv)\b|(?:^|[;&|({\n])[^\S\n]*\.\s"
                      r"|\b(?:export|declare|typeset|local)\s+[\"']?\$", re.I)
_MAY_SET_ENV = re.compile(r"\.(?:psm?1|env)\b|(?:^|[;&|({\n])[^\S\n]*\.\s|\b(?:source|eval|iex|invoke-expression|import-module|ipmo|setenvironmentvariable|read)\b|\bset\s+-a\b|\b(?:export|declare|set)\s+[\"']?\$"
                          r"|\b(?:set-item|si|new-item|ni|set-content|sc)\b[^;|&\n]*\benv:", re.I)
_VARIABLE = re.compile(r"\$(?:\{(env:)?(\w+)\}|(env:)?(\w+))", re.I)
_KNOWN_TO_ALL = re.compile(r"^\$\{?home\}?(?!\w)|\$env:(\w+)|\$\{env:(\w+)\}", re.I)  # what _full can fill in


def _with_nothing(word: str, known: _Known) -> tuple[str, str]:
    """(the word as the shell sees it, the name in it that is empty)"""
    empty: list[str] = []

    def value(m: re.Match) -> str:
        env, name = bool(m.group(1) or m.group(3)), m.group(2) or m.group(4)
        if m.end() < len(word) and word[m.end()] in ".[(" or not known.is_empty(env, name):  # $x.Name of nothing is no name at all
            return m.group(0)
        empty.append(m.group(0))
        return ""
    text = _VARIABLE.sub(value, word)
    left = _KNOWN_TO_ALL.sub(lambda m: "" if not (m.group(1) or m.group(2)) or (m.group(1) or m.group(2)) in os.environ else "$", text)
    return (text, empty[0]) if empty and text and "$" not in left else (word, "")


# ---------- where a name leads ----------

def _full(word: str, folder: str) -> str | None:
    """The path, with what stands for all that is in it (*) still at its end; None when it cannot be known from here."""
    word = re.sub(r"^(?:microsoft\.powershell\.core\\)?filesystem::", "", word, flags=re.I)
    word = re.sub(r"^%cd%", lambda m: folder or "%", re.sub(r"^\$\{(\w+)\}", r"$\1", word), flags=re.I)
    if m := re.match(r"/(?:mnt/|cygdrive/)?([a-z])(?:[\\/]+(.*))?$", word, re.I | re.S):  # /d/x of Git Bash, /mnt/d/x of WSL
        word = f"{m.group(1)}:\\{m.group(2) or ''}"
    word = risk._spelled(word, folder)
    if not word or re.search(r"[$%`{}<>|\"\n\x01]", word) or re.match(r"[a-z]\w+:", word, re.I):  # Env:, HKCU:
        return None
    if re.match(r"[a-z]:", word, re.I):
        return word[:2] + "\\" + word[2:].lstrip("\\/")
    if re.match(r"[\\/]{2}", word):
        return word
    if word[0] in "\\/":
        return (os.path.splitdrive(folder)[0] or os.environ.get("SystemDrive") or "C:") + word
    return os.path.join(folder, word) if folder else None


_EVERYTHING = re.compile(rf"(.*?)(?:[\\/]+(?:{'|'.join(map(re.escape, sorted(_ALL, key=len, reverse=True)))}))+[\\/]*$", re.S)
_OF_LINUX = re.compile(r"(?:(/)|(~|\$HOME|\$\{HOME\}|/home(?:/[\w.-]+)?|/root|/mnt))/*(?:\*|\.)?$")


def _goes(what: _What, itself: bool, folder: str, linux: bool, known: _Known) -> tuple[str, str, str] | None:
    """The first of these names with which such a place goes as a whole. itself: a folder is taken with its name (else only the files in it)."""
    for name in what.names if not what.some else []:
        if linux and not re.match(r"/mnt/[a-z](?:/|$)", name, re.I) and (not folder or name[:1] in "/~$"):
            if what.deep and (m := _OF_LINUX.fullmatch(name)):
                return NEVER, "整个 WSL 系统" if m.group(1) else "所有的盘" if name.startswith("/mnt") else "WSL 里整个用户文件夹", ""
            continue
        p = _full(name, folder)
        if p is None:
            continue
        m = _EVERYTHING.match(p)
        p, inside = (m.group(1) + "\\" if re.fullmatch(r"[A-Za-z]:|", m.group(1)) else m.group(1), True) if m else (p, not itself)
        if re.search(r"[*?\[]", paths.plain(p)) or not (what.deep or inside):  # (a folder with something in it does not go by itself)
            continue
        found = known.whole(p, inside)
        if found and (what.deep or found[0] != NEVER):  # the files that lie on a drive itself are not the drive
            return found
    return None


def _refused(found: tuple[str, str, str], what: _What, empty: str = "", lost: str = "", folder: str = "") -> No:
    kind, called, name = found
    files = "*/" if what.folders else "*;*/" if what.deep else "*"
    what = f"删掉{' ' * called[0].isascii()}{called}"
    if empty or lost[:1] == "$":
        return No(what, f"{SAYS}{empty or lost} 在这条命令里没有值（每条命令单独运行，上一条里设的留不到这一条），这样会{what}。把路径写全再来。", SLIP)
    if lost == _CD_OF_CMD:
        return No(what, f"{SAYS}cd /d 是 cmd 的写法，PowerShell 不认，进不去，后面的命令就在 {folder} 里运行，会{what}。去掉 /d 再来。", SLIP)
    if lost:
        return No(what, f"{SAYS}没有 {lost} 这个文件夹，进不去，后面的命令就在 {folder} 里运行，会{what}。先看清楚路径再来。", SLIP)
    if kind == LISTED:
        return No(what, f"{SAYS}这条命令会{what}。这样的文件夹不用命令删：用 delete_files，path 写 {name}，files 写 {files}，用户看过清单、同意了才放进回收站。", LISTED)
    return _never(what)


def _never(what: str) -> No:
    return No(what, f"{SAYS}这条命令会{what}，用户同意了也不执行。不要换个写法，也不要写成脚本再试。照实告诉用户它会{what}；真要做，请用户自己动手。")


# ---------- drives and restore points ----------

# what diskpart does it with, where one of its lines begins: not npm cache clean, not Format-Table
_WIPES_DISK = re.compile(r"(?:^|[\"'(,;]|\becho[\s.(]|`[nr]|\\[nr])[^\S\n]*(?:clean(?:\s+all)?|format(?:\s+(?:fs|quick|label|unit|override|recommended|nowait|compress)\b[^\"'\n`|&;)]*)?|delete\s+(?:part|vol|disk)[^\"'\n`|&;)]*)"
                         r"\s*(?=$|[\"'\n),;&|>]|`[nr]|\\[nr])", re.I | re.M)
_ONE_OF_THEM = re.compile(r"\b(?:where(?:-object)?|-first|-last|-skip|-filter|-index)\b|\?\s*\{|\)\s*\[\s*-?\d|/oldest\b|/shadow=(?!\$)|-keepversions:0*[1-9]|-version:|-deleteoldest", re.I)


def _of_a_disk(verb: str, words: list[str], line: str, folder: str) -> str:
    """What this does to a drive as a whole; "" when it does nothing of the kind."""
    low = [w.lower() for w in words]
    said = " ".join(low)
    if verb in ("format-volume", "clear-disk", "remove-partition") or verb == "format" and any(re.fullmatch(r"[a-z]:(?:[\\/]|(?:/\w+(?::\w+)?)+)?", w) for w in low):
        if any(w.startswith(("-whatif", "-wi")) for w in low):
            return ""
        m = re.search(r"-driveletter[\s:]+[\"']?([a-z])\b", line, re.I) if verb != "format" else re.search(r"([a-z]):", said)
        on = f"{m.group(1).upper()} 盘" if m else "一个盘"
        return f"格式化 {on}" if verb.startswith("format") else f"删掉{' ' * bool(m)}{on}的分区" if verb == "remove-partition" else "清空整个硬盘"
    if verb == "diskpart":
        script = next((p for a, b in zip(low, words[1:]) if a == "/s" and (p := _full(b, folder))), "")
        text = ""
        if script and not risk.elsewhere(script):
            try:
                with open(script, encoding="utf-8", errors="replace") as f:
                    text = f.read(65536)
            except (OSError, ValueError):
                pass
        if script and not text and os.path.basename(script).lower() not in re.sub(r"/s\s+(?:\"[^\"]*\"|'[^']*'|\S+)", "", line.lower()):
            return ""  # nobody can see it from here, and it is not written in this line either
        return "清空或格式化硬盘" if _WIPES_DISK.search(text or line) else ""
    if verb.split(".")[0] == "mkfs" and any(w.startswith("/dev/") for w in low) or verb == "dd" and re.search(r"(?:^|\s)of=(?:/dev/(?:sd|hd|nvme|mmcblk|disk)|\\\\\.\\)", said):
        return "格式化硬盘"
    if verb == "vssadmin" and low[:2] == ["delete", "shadows"] or verb == "wmic" and "shadowcopy" in low and "delete" in low or verb == "wbadmin" and low[:1] == ["delete"] or \
            verb == "diskshadow" and re.search(r"\bdelete\s+shadows\b", line, re.I) or \
            verb in ("remove-wmiobject", "rwmi", "remove-ciminstance", "rcim", "get-wmiobject", "gwmi") and re.search(r"win32_shadowcopy", line, re.I) and (verb[0] == "r" or ".delete(" in line.lower()):
        return "" if _ONE_OF_THEM.search(line) else "删掉系统还原点或系统备份"
    return ""


# ---------- the whole line ----------

_STOPS_THEN = re.compile(r"erroractionpreference\s*=\s*[\"']?stop|-e(?:a|rroraction)[\s:]+[\"']?stop|\bset\s+-\w*e|\b(?:exit|return|throw|goto|errorlevel)\b|\$\?", re.I)
_EACH = re.compile(r"\$\{?(\w+)\}?(?:\.(?:fullname|pspath))?|%{1,2}~?[a-z]*?([a-z])", re.I)


def _behind(steps: list[_Step], n: int) -> list[str]:
    """What a step says after something in brackets: Remove-Item (…) -Recurse"""
    out: list[str] = []
    for s in steps[n + 1:n + 200]:
        if s.depth <= steps[n].depth:
            if s.after != ")" or s.depth < steps[n].depth:
                break
            out += s.words
    return out


def _takes_some(verb: str, rest: list[str]) -> bool:
    return verb in _PICKS or verb in ("select-object", "select") and bool(re.search(r"(?i)-(?:f|l|sk|i)", " ".join(rest)))


_CD_OF_CMD = "cd /d"


class _Walk:
    """Goes through a line step by step, to the first one that takes such a place."""

    def __init__(self, line: str, cwd: str, fresh: bool, known: _Known, linux: bool = False) -> None:
        self.line, self.fresh, self.known, self.linux = line, fresh, known, linux
        self.goes = 0  # how often it went somewhere
        self.made = False  # has a step before this one perhaps made a folder?
        self.empties: set[str] = set()  # folders that this line has made, and that nothing was put into
        self.other = False  # does the block of a ForEach-Object put out something else than what it got?
        self.steps = _steps(re.sub(r"(\$[\w:]+)=(?!=)", r"\1 = ", line))
        self.here, self.lost = [cwd], ""  # where it is; the folder before that too when it cannot get there (lost)
        self.back: list[str] = []  # pushd … popd
        self.last, self.within = "", 0  # where it was before that (cd -); in how many brackets it last went somewhere
        self.lists: dict[str, _What] = {}  # $files = Get-ChildItem …
        self.texts: dict[str, list[str]] = {}  # $all = 'a', 'b'; foreach ($f in $all); for f in a b
        self.piped: _What | None = None  # what comes through the pipe
        self.since = 0  # in how many brackets that pipe began
        self.waits = ""  # the name that the next step gives something to

    def first(self) -> No | None:
        no = next(filter(None, map(self._step, range(len(self.steps)))), None)
        if no and re.search(r"(?<!\S)-exc\w*", self.line, re.I):
            no = no._replace(told=no.told.replace("，用户看过清单", "，要留下的写进 skip，用户看过清单"))
        return no

    def _next(self, n: int) -> _Step:
        return self.steps[n + 1] if n + 1 < len(self.steps) else _Step("", 0, [""])

    def _step(self, n: int) -> No | None:
        s = self.steps[n]
        if s.depth <= self.since and (s.after in (";", "\n", "&&", "||", "&", "") or s.after == "|" and self.other):
            self.piped, self.other = None, False
        if s.depth < self.within:  # (cd build && make); …: whether it is still there depends on the shell, or on an if
            self.here, self.lost, self.last, self.within = [""], "", "", 0
        if line := _started(s.words):
            return judge(line, "", self.fresh, 2, self.known)
        words, linux = _bare(s.words)
        linux = linux or self.linux
        name, self.waits = self.waits, ""
        if len(words) > 1 and words[0][:1] == "$" and words[1].lower() in ("=", "in"):  # $files = …, foreach ($f in …)
            name, words = words[0][1:].split(":")[-1].lower(), words[2:]
            self.lists.pop(name, None)
            self.texts.pop(name, None)
            if not words:
                self.waits = name
        elif words and _verb(words[0]) == "for" and "in" in words:
            self._for(n, words)
            return None
        if not words or self._are_texts(n, name, words):
            return None
        verb, rest = _verb(words[0]), words[1:] + _behind(self.steps, n)
        if verb in ("iex", "invoke-expression", "eval") and rest:
            return judge(" ".join(rest), self.here[0], self.fresh, 2, self.known)
        if verb not in ("robocopy", "rsync"):
            self._makes(verb, rest)
        if verb in _GOES or re.fullmatch(r"[a-z]:\\?", words[0], re.I) and not rest:
            if _verb(s.words[0]) not in _RUN_A_LINE | {"start", "start-process", "saps", "sudo"}:  # (else only that other shell goes there)
                was, self.within, self.goes = self.here[0], s.depth, self.goes + 1
                if linux and not any(w.startswith("/mnt/") for w in rest):  # (its own folders are not known from here)
                    self.here, self.lost = [""], ""
                else:
                    self._go(n, words[0] if verb not in _GOES else "", verb, rest)
                self.last = was
            return None
        said, outer = self.line, self.known.outer if verb == "diskpart" else None
        while outer:  # 'clean' | Set-Content a.txt; Start-Process diskpart -ArgumentList '/s a.txt'
            said, outer = f"{said}\n{outer.line}", outer.outer
        if verb == "diskpart" and s.after == "|" and not rest:
            said = self._piped_in(n) or said
        if done := _of_a_disk(verb, rest, said, self.here[0]):
            return _never(done)
        self._hand_on(n, name, words, verb, rest)
        if self.piped and s.depth > self.since and (verb in ("join-path", "split-path") or not name and len(words) == 1 and "$" in words[0] and not _EACH.fullmatch(words[0])):
            self.other = True  # { "$($_.FullName)\node_modules" }
        return self._delete(n, words, verb, rest, linux)

    def _piped_in(self, n: int) -> str:
        """The words of the steps that give something to this one: "list disk" | diskpart, (echo select disk 1 & echo clean) | diskpart. "" when a name stands for them."""
        out: list[str] = []
        for k in range(n - 1, -1, -1):
            out.insert(0, " ".join(self.steps[k].words))
            if self.steps[k].depth <= self.steps[n].depth and self.steps[k].after != "|":
                break
        return "" if "$" in "".join(out) else "\n".join(out)

    def _makes(self, verb: str, rest: list[str]) -> None:
        if verb in ("mkdir", "md", "new-item", "ni"):
            self.made = True
            self.empties |= {_key(p) for p in (_full(w, self.here[0]) for w in rest if not re.match(r"-|/[a-z]$", w, re.I)) if p}
        elif verb not in _MAKES_NONE and not re.match(r"(?:get|format|select|sort|measure|write|test|out|where|foreach|start-sleep|convertto|convertfrom)\b|[$.\[]", verb):
            self.made = True
            if self.empties:
                said = " ".join(rest).lower()
                self.empties = {p for p in self.empties if os.path.basename(p) not in said}

    def _for(self, n: int, words: list[str]) -> None:
        """for f in D:/*; for /d %i in (D:\\*) do; for /r D:\\ %f in (*.bak) do"""
        k = words.index("in")
        name, low = words[k - 1].lstrip("%").lower(), [w.lower() for w in words]
        self.lists.pop(name, None)
        self.texts.pop(name, None)
        if words[k + 1:]:
            self.texts[name] = words[k + 1:]
        elif "/r" in low:
            below = next((w for w in words[1:k - 1] if not w.startswith("/")), ".")
            self.lists[name] = _What([below + "\\*"], True, any(w not in _ALL | {"."} for w in self._next(n).words))
        elif "/f" not in low:
            self.waits = name

    def _are_texts(self, n: int, name: str, words: list[str]) -> bool:
        """'a', 'b' and nothing else: given to a name, to a loop or to the next step."""
        one = words[0][1:].lower() if words[0][:1] == "$" else ""
        if len(words) == 1 and one in self.texts and (name or self._next(n).after == "|"):  # foreach ($f in $all); $all | …
            self.texts[name or "_"] = self.texts[one]
            return True
        in_cmd = name and self.steps[n].after == "(" and len(name) == 1  # for %i in (D:\a D:\b)
        if not in_cmd and not all(w.endswith(",") for w in words[:-1]) or not name and self._next(n).after != "|":
            return False
        items = [x for w in words for x in w.split(",") if x]
        if len(items) < 2 and not re.search(r"[\\/:*~]", words[0]) or items[0][:1] == "$" and len(items) < 2 or _verb(words[0]) in _LISTS | _DELETES:
            return False
        self.texts[name or "_"] = items
        return True

    def _go(self, n: int, drive: str, verb: str, rest: list[str]) -> None:
        if verb in ("pushd", "push-location"):
            self.back.append(self.here[0])
        if verb in ("popd", "pop-location") or rest == ["-"]:
            self.here, self.lost = [self.last if rest == ["-"] else self.back.pop() if self.back else ""], ""
            return
        if self._next(n).after == "(" and self._next(n).depth > self.steps[n].depth:  # cd (Split-Path $x)
            self.here, self.lost = [""], ""
            return
        if rest and self.fresh and _VARIABLE.fullmatch(rest[-1]) and _with_nothing(rest[-1] + "\\", self.known)[1]:  # cd $dir, and there is nothing in it
            self.here, self.lost = ["", self.here[0]], rest[-1]
            return
        to = drive or next((w for w in rest if not re.match(r"-[a-z]+$|/d$" if len(rest) > 1 else "-[a-z]+$", w, re.I)), "")
        if drive and _key(drive + "\\") == _key(os.path.splitdrive(self.here[0])[0] + "\\"):  # D: when it is on D: it stays where it is
            return
        went = _full(to, self.here[0]) if to else None
        if to and (went is None or re.search(r"[*?]", went) or re.match(r"/(?!(?:(?:mnt|cygdrive)/)?[a-z](?:/|$))[\w.]", to, re.I)):  # /tmp/x is where Git Bash or WSL has it
            self.here, self.lost = [""], ""
        elif went and rest[:1] == ["/d"] and self._next(n).after in (";", "\n") and self._a_cmdlet_deletes(n):  # to PowerShell /d is a folder too many
            self.here, self.lost = [os.path.normpath(went), self.here[0]], _CD_OF_CMD
        elif went and not risk.elsewhere(went) and not os.path.isdir(went) and not self.made and not self.known.stops_at_an_error \
                and n + 1 < len(self.steps) and self._next(n).after != "&&":
            self.here, self.lost = [os.path.normpath(went), self.here[0]], to
        elif went:
            self.here, self.lost = [os.path.normpath(went)], ""

    def _a_cmdlet_deletes(self, n: int) -> bool:
        return any(_verb(s.words[0]) in ("remove-item", "ri") or _verb(s.words[0]) in _DELETES and re.search(r"(?<!\S)-(?:rec|fo)", " ".join(s.words), re.I) for s in self.steps[n + 1:n + 50])

    def _only_asks_if_there(self, n: int, verb: str, words: list[str]) -> bool:
        """if (Test-Path $p), [ -e "$f" ]: that is no choice. But whether there is a .git in it is one, and so is how old it is."""
        then = self._next(n + 1 if self._next(n).words in (["-not"], ["!"]) else n)
        if verb in ("if", "elseif", "elif") and _verb(then.words[0]) == "test-path":
            its = then.words[1:]
        elif m := re.match(r"(?:(?:if|elif) )?(?:\[\[?|test) -[def] (.+?)(?: \]\]?)?$", " ".join(words)):
            its = [m.group(1)]
        else:
            return False

        def itself(w: str) -> bool:
            m = re.search(r"\$\{?(\w+)\}?[\\/]*\*?$", w)  # "$HOME\$name", when the loop goes over names
            return "$" not in w or bool(_EACH.fullmatch(w)) or bool(m) and m.group(1).lower() in self.texts
        return any(w[:1] != "-" for w in its) and all(map(itself, its)) and not any(re.match(r"-(?:old|new|inc|fil|exc)|leaf$", w, re.I) for w in its)

    def _only_folders(self, n: int) -> bool | None:
        """if ($_.PSIsContainer) { … }: True when only the folders go, None when what is no folder goes too (else { … }), or when that is no such question"""
        if not re.fullmatch(r"\$\w+\.psiscontainer", " ".join(self._next(n).words), re.I):
            return None
        block = [_verb(s.words[0]) for s in self.steps[n + 2:n + 50]]
        return None if block[:1] == ["else"] or block[:1] and block[0] in ("return", "continue", "break") else not ("else" in block and set(block[block.index("else"):]) & _DELETES)

    def _hand_on(self, n: int, name: str, words: list[str], verb: str, rest: list[str]) -> None:
        """What comes through the pipe after this step, and whether that is still all of it."""
        s = self.steps[n]
        if self._only_asks_if_there(n, verb, words):
            return
        if verb == "if" and (only := self._only_folders(n)) is not None:
            if only:
                self.lists = {k: v._replace(folders=True) for k, v in self.lists.items()}
                self.piped = self.piped and self.piped._replace(folders=True)
            return
        if _takes_some(verb, rest):
            self.lists = {k: v._replace(some=True) for k, v in self.lists.items()}
            self.texts.clear()
            self.piped = self.piped and self.piped._replace(some=True)
        elif verb in _LISTS or verb == "find":
            if self.piped and s.after == "(" and s.depth > self.since and not name:  # Where-Object { $_.Name -notin (Get-ChildItem E:\).Name }
                return
            what = _listed(verb, rest)
            if verb != "find" and "xargs" in map(_verb, self._next(n).words) and not (verb == "ls" and "-d" in rest):  # only names, without their folder
                what = None
            what = what and what._replace(names=[x for w in what.names for x in self._with_each_text(w)])
            if name and what:
                self.lists[name] = what
            self.piped, self.since = what, s.depth
        elif name and self.piped and len(words) == 1 and (m := _EACH.fullmatch(words[0])) and (m.group(1) or "").lower() in ("_", "psitem"):  # $path = $_.FullName
            self.lists[name] = self.piped
        elif (m := _EACH.fullmatch(words[0])) and (m.group(1) or "").lower() in self.lists:  # $files | …
            self.piped, self.since = self.lists[m.group(1).lower()], s.depth
            if name:
                self.lists[name] = self.piped
        elif self.piped and (s.after == "|" or s.after == ")" and words[0][:1] in ".[") and (verb not in _HANDS_ON | _DELETES | {".delete"} or s.after == ")" and any(map(_COMPARES.match, rest))):
            self.lists = {k: v._replace(some=True) if v is self.piped else v for k, v in self.lists.items()}
            self.piped = self.piped._replace(some=True)

    def _delete(self, n: int, words: list[str], verb: str, rest: list[str], linux: bool) -> No | None:
        s, itself = self.steps[n], verb not in ("del", "erase")
        if verb == "find":
            if not self.piped or "-delete" not in rest and "rm" not in map(_verb, rest):
                return None
            deep = any(re.fullmatch(r"-[a-z]*r[a-z]*|--recursive", w, re.I) for w in rest[[*map(_verb, rest), "rm"].index("rm"):])
            if self.piped.folders and not deep:
                return None
            what = self.piped._replace(deep=self.piped.deep or deep)
        elif verb in ("robocopy", "rsync") and re.search(r"(?i)(?<!\S)(?:/mir|/purge|--del\w*)(?!\S)", " ".join(rest)):  # an empty folder over it
            names = [w for w in rest if not re.match(r"/[a-z]+(?::\S*)?$|-", w, re.I)]
            source = _full(names[0], self.here[0]) if len(names) > 1 else None
            if not source or risk.elsewhere(source) or not (risk._is_empty(source) and not self.made if os.path.isdir(source) else _key(source) in self.empties):
                return None
            what = _What([names[1]], True, False)
        elif verb in _DELETES or (m := re.fullmatch(r"(\$\w+)?\.delete", words[0], re.I)):
            if verb not in _DELETES:  # $_.Delete($true), (Get-Item D:\).Delete($true)
                rest = [m.group(1) or "$_", *(["-recurse"] if self._next(n).words == ["$true"] else [])]
            elif all(re.match(r"-|/[a-z]$|\.\w+$", w, re.I) for w in rest) and self._next(n).after == "(" and _verb(self._next(n).words[0]) in _LISTS:  # Remove-Item (Get-ChildItem D:\)
                self.piped, rest = _listed(_verb(self._next(n).words[0]), self._next(n).words[1:]), ["$_", *(w for w in rest if w[:1] == "-")]
                for x in self.steps[n + 2:n + 50]:
                    if x.depth <= s.depth:
                        break
                    its = _bare(x.words)[0]
                    if self.piped and x.after == "|" and its and (_takes_some(_verb(its[0]), its[1:]) or _verb(its[0]) not in _HANDS_ON):
                        self.piped = self.piped._replace(some=True)
            what = _said(verb, rest)
            if what is None or not what.names and self._next(n).after == "(" and self._next(n).depth > s.depth:  # Remove-Item ([IO.Path]::Combine($_, 'x'))
                return None
            what = what._replace(deep=what.deep or verb in ("rimraf", "del-cli"))
            if not what.names and "_" in self.texts and s.after in ("|", "{"):  # 'D:\a', 'D:\b' | Remove-Item
                what = what._replace(names=self.texts["_"])
            for from_there in self._from_lists(what.names or ["$_" if s.after in ("|", "{") or "xargs" in map(_verb, s.words) else ""]):
                there = from_there._replace(deep=from_there.deep or what.deep, some=from_there.some or what.some or from_there.folders and not what.deep)
                if found := _goes(there, itself, self.here[0], linux, self.known):
                    return _refused(found, there)
        else:
            return None
        in_cmd = self.known.outer is None and _verb(s.words[0]) in ("rd", "rmdir", "del", "erase") and any(re.fullmatch(r"(?:/[a-z:]+)+", w, re.I) for w in rest)
        return self._taken(what, itself, linux, in_cmd)  # (to cmd a $ is only a $: rd /s /q C:\$WinREAgent)

    def _from_lists(self, names: list[str]) -> Iterator[_What]:
        """What the names in a step stand for that come out of a listing: $_, $f.FullName, %i, {}"""
        for w in names:
            m = _EACH.fullmatch(w)
            if m or w == "{}":
                name = (m.group(1) or m.group(2)).lower() if m else "_"
                if found := self.piped if name in ("_", "psitem") else self.lists.get(name):
                    yield found

    def _taken(self, what: _What, itself: bool, linux: bool, of_cmd: bool = False) -> No | None:
        names = [x for w in what.names for x in self._with_each_text(w)]
        for folder in self.here:
            for w in names:
                word, empty = _with_nothing(w, self.known) if self.fresh and not linux and not of_cmd else (w, "")
                if found := _goes(what._replace(names=[word]), itself, folder, linux, self.known):
                    return _refused(found, what, empty, self.lost if folder is self.here[-1] and len(self.here) > 1 else "", folder)
        return None

    def _with_each_text(self, word: str) -> list[str]:
        """~\\$f\\* with each of the texts that $f stands for in turn."""
        out = [word]
        for name, texts in self.texts.items():
            if "$" in word or "%" in word:
                its = re.compile(rf"\$\{{?(?:{re.escape(name)}{'|psitem' if name == '_' else ''})(?!\w)\}}?|%{{1,2}}~?{re.escape(name)}(?!\w)", re.I)
                out = [its.sub(lambda m, t=t: t, w) for w in out for t in (texts[:50] if its.search(w) else [""])]
        return out[:500]


# rmtree('D:/'), [IO.Directory]::Delete("D:\", $true), fs.rmSync(os.homedir())
_IN_CODE = re.compile(r"(?:\brmtree|\brm(?:dir)?Sync|\brimraf(?:\.sync)?|\bfs(?:\.promises|p)?\.rm(?:dir)?|\]::Delete|\bDelete(?:Directory|Folder))\(\s*(?P<p>[\w.]*\bPath\(\s*)?"
                      r"(?:[rbfu]{0,2}(?P<q>[\"'`])(?P<path>[^\"'`\n]*)(?P=q)|(?:os\.path\.)?expanduser\(\s*[rbfu]?(?P<u>[\"'])(?P<home>~[^\"'\n]*)(?P=u)|"
                      r"(?P<at_home>(?:pathlib\.)?Path\.home\(\)|(?:os|require\([\"'](?:node:)?os[\"']\))\.homedir\(\))(?P<more>(?:\s*/\s*[\"'][^\"'\n]*[\"'])*))(?(u)\s*\))(?(p)\s*\))\s*[,)]", re.I)


_WRITES = r"(?<![\w.-])(?:add-content|ac|set-content|sc|out-file|tee-object)(?![\w.-])"
_WRITTEN = re.compile(rf"{_WRITES}[^;|&\n]*|(?:\"[^\"\n]*\"|'[^'\n]*')\s*(?=\|\s*{_WRITES})", re.I)


_TEXT = r"[rbfu]{0,2}(?:\"[^\"\n]*\"|'[^'\n]*')"
_NAMES_IT = re.compile(rf"(?<![\w.$])(\w+)\s*=\s*({_TEXT}|(?:os\.path\.)?expanduser\(\s*{_TEXT}\s*\)|(?:pathlib\.)?Path(?:\.home\(\)|\(\s*{_TEXT}\s*\))|os\.homedir\(\))\s*(?=[;\n]|$)")  # p = 'D:/'
_IN_THE_HOME = re.compile(r"(?:os\.)?path\.join\(\s*(?:os\.path\.expanduser\(\s*[\"']~[\"']\s*\)|os\.homedir\(\))\s*,\s*([\"'])([^\"'\n]*)\1\s*\)")


def _in_code(line: str, cwd: str, known: _Known) -> No | None:
    line = re.sub(r"(?m)^[^\S\n]*(?:#|//).*$", "", _WRITTEN.sub(risk._blanks, line))
    line = _IN_THE_HOME.sub(r"os.path.expanduser('~/\2')", re.sub(r"[\\`]([\"'])", r"\1", line))
    for name, value in dict(_NAMES_IT.findall(line)[:50]).items():
        if len(re.findall(rf"(?<![\w.]){name}\s*[-+*/|]?=(?!=)|\b(?:for|as|def\s+\w+\([^)\n]*|lambda[^:\n]*|function[^(\n]*\([^)\n]*)\s*\b{name}\b", line)) == 1:  # set once, and nothing else of that name
            line = re.sub(rf"\(\s*{name}\s*(?=[,)])", lambda _, v=value: "(" + v, line)
    for m in _IN_CODE.finditer(line):
        name = m.group("path") or m.group("home") or (m.group("at_home") and "~" + re.sub(r"\s*/\s*[\"']([^\"']*)[\"']", r"/\1", m.group("more") or "")) or ""
        name = name[:2].replace("\\\\", "\\\\") + name[2:].replace("\\\\", "\\")  # in code each \ is written twice
        if name and (found := _goes(its := _What([name], True, False), True, cwd, False, known)):
            return _refused(found, its)
    return None


_HERE_DOC = re.compile(r"(?<!<)<<-?[^\S\n]*([\"']?)(\w+)\1")  # bash <<'EOF' … EOF
_HERE_STRING = re.compile(r"@([\"'])\s*$")  # @' … '@
_INTO = re.compile(r"(?:>|\b(?:tee|set-content|sc|add-content|ac|out-file)\b)[^|;&\n]*?([^\s\"'|<>;&()\\/]+\.(?:sh|bash|ps1|bat|cmd|py|[mc]?js|txt))(?![\w.])", re.I)  # > a.sh, and dp.txt for diskpart
_ON_ANOTHER = re.compile(rf"(?<![\w.-])(?:docker|podman|nerdctl|kubectl|ssh|plink|adb)(?:\.exe)?(?=\s){risk._REST}", re.I)
_REMOTELY = re.compile(r"(?<![\w.-])(?:invoke-command|icm)\s(?=[^\n]*?(?<!\S)-(?:cn|comp\w*|sess\w*|hostn\w*|vm\w*)(?!\S)).*", re.I | re.S)


def _runs_it(step: list[str], name: str = "") -> str:
    """Does this step run a text that it gets, or the file of this name: "line" for a shell, "code" for Python and Node, "disk" for diskpart, "" when it does not."""
    words, linux = _bare(step)
    verb, rest = _verb(words[0]) if words else "", words[1:]
    kind = "code" if re.fullmatch(r"python[\d.]*|pyw?|node", verb) else "line" if verb in _RUN_A_LINE else ""
    if name.lower().endswith(".txt"):
        return "disk" if verb == "diskpart" and any(_verb(w) == _verb(name) for w in rest) else ""
    if name:
        named = kind and any(_verb(w) == _verb(name) for w in rest) or verb == _verb(name) or verb in (".", "source") and any(_verb(w) == _verb(name) for w in rest)
        return ("code" if re.search(r"\.(?:py|[mc]?js)$", name, re.I) else "line") if named else ""
    if verb in ("iex", "invoke-expression", "-") or not words and linux or kind and re.fullmatch(r"(?:.* )?(?:-c(?:o\w*)?|-e)(?: \$\(\s*cat\s*\)?)?|(?:.* )?-", " ".join(rest), re.I | re.S):
        return kind or "line"
    given = [w for k, w in enumerate(rest) if not w.startswith("-") and (not k or rest[k - 1] not in ("-X", "-W"))]  # a script of its own: the text is what it reads
    return kind if "-s" in rest or not given and not {"-c", "-m", "-e", "-p"} & set(rest) else ""


def _taken_out(command: str) -> tuple[str, list[tuple[str, str]]]:
    """(the command without the texts that it only writes down, and without what it has another computer do; those that are run: ("line" | "code", text))"""
    runs: list[tuple[str, str]] = []
    into: list[tuple[str, str]] = []
    out: list[str] = []
    lines, n = command.split("\n"), 0
    ends: dict[str, list[int]] = {}  # the lines that such a text may end with, and where they are
    for k, x in enumerate(lines):
        for its in {x.strip(), x[:2]}:
            ends.setdefault(its, []).append(k)
    while n < len(lines):
        line, n = lines[n], n + 1
        while m := _HERE_DOC.search(line) or _HERE_STRING.search(line):
            doc = m.re is _HERE_DOC
            there = ends.get(m.group(2) if doc else m.group(1) + "@", [])
            if (k := bisect.bisect_left(there, n)) == len(there):
                break
            end = there[k]
            before, behind = line[:m.start()], line[m.end():] if doc else lines[end][2:]
            text, after = "\n".join(lines[n:end]), _steps("_ " + behind)
            piped = next((k for k, s in enumerate(after) if k and s.after != "|"), len(after))
            for s in _steps(re.sub(r"^(?:.*[\s;&|])?\w+=\$\(", "", before))[-1:] + after[1:piped]:  # x=$(bash <<EOF
                if how := _runs_it(s.words):
                    runs.append((how, text))
            into += [(x.group(1), text) for x in _INTO.finditer(re.split(r"[;&|]", before)[-1] + re.split(r"[;&\n]", behind)[0])]
            its = "`n".join(lines[n:end]).replace("'", " ") if re.search(r"\b(?:diskpart|diskshadow)\b", before + behind, re.I) else "_"
            line, n = f"{before}{behind} '{its}'" if doc else f"{before}'{its}'{behind}", end + 1
        out.append(line)
    said = _REMOTELY.sub("", _ON_ANOTHER.sub(risk._blanks, "\n".join(out)))
    steps = _steps(said) if into else []
    for name, text in into[:20]:  # cat > a.sh <<EOF … EOF; bash a.sh
        runs += [(how, text) for s in steps if (how := _runs_it(s.words, name))][:1]
    return said, runs


# wsl bash -c "…"
_IN_WSL = re.compile(rf"(?<![\w.-])wsl(?:\.exe)?\s(?:[^;|&\n\"']|{risk._QUOTED}){{0,300}}?(?<![\w.-])(?:ba|z|da)?sh\s+(?:-\w+\s+)*?-\w*c\s+(\"[^\"\n]*\"|'[^'\n]*')", re.I)


def judge(command: str, cwd: str = "", fresh: bool = True, depth: int = 0, outer: _Known | None = None, linux: bool = False) -> No | None:
    """Why this command is never run, or not as a command; None: it may be asked about. fresh: it gets a shell of its own, so what an earlier
    command has set is not there. outer: the line that it stands in. linux: in WSL."""
    try:
        said, runs = _taken_out((command or "").replace("\r\n", "\n"))
        said = _ALL_THE_SAME.sub("", _REMARKS.sub(lambda m: m.group(1) or "", said) if "#" in said else said)
        line = _written_out(risk._without_words(risk._GOES_ON.sub(risk._blanks, said)))
        known = _Known(line, outer)
        walk = _Walk(line, cwd, fresh, known, linux)
        found = walk.first() or _in_code(line, cwd, known)
        if found or depth > 2:
            return found
        # where an inner line runs: it is known when the line went nowhere, or once and first of all
        there = cwd if not walk.goes else walk.here[0] if walk.goes == 1 and len(walk.here) == 1 and _verb(walk.steps[0].words[0]) in _GOES else ""
        inner = [("line", re.sub(r"\\(?=\$(?:env:|_\b|home\b|\())", "", risk._lines_inside(_IN_WSL.sub(risk._blanks, line)), flags=re.I)), *(("line", x) for x in risk._decoded(line) or [])]
        in_wsl = [("linux", m.group(1)[1:-1]) for m in _IN_WSL.finditer(line)]
        for how, text in [*in_wsl, *inner, *runs]:
            if how == "code":
                text = re.sub(r"(?m)^[^\S\n]*(?:#|//).*$", "", text)
                found, text = _in_code(text, there, known), risk._lines_inside(text)
            if how == "disk":
                found = _never("清空或格式化硬盘") if _WIPES_DISK.search(text) else None
            elif not found and text.strip():
                found = judge(text, "" if how == "linux" and re.search(r"--cd\b|\bwsl(?:\.exe)?\s+~", line) else there, fresh, depth + 1, known, linux or how == "linux")
            if found:
                return found
        return None
    except Exception:  # then it is asked about like any other
        log.exception("could not judge a command")
        return None


_COMMANDS = {"native_shell", "background_job", "codex_shell", "ok_use_command"}


def of_step(action: str, detail: str = "", facts: dict | None = None) -> No | None:
    """The same for whatever the user is asked about: a command, a program that is opened, words typed into a terminal, several of these."""
    f = facts if isinstance(facts, dict) else {}
    kind = str(f.get("kind") or "")
    if kind == "steps":
        return next(filter(None, (of_step(action, "", x) for x in f.get("steps") or [])), None)
    if kind == "type":
        runs = risk._runs_typed(str(f.get("window") or ""), str(f.get("program") or ""))
        return judge(str(f.get("text") or ""), "", False) if runs else None
    if kind in ("shell", "open_app") or not kind and action in _COMMANDS:
        lines = dict.fromkeys(filter(None, (str(f.get("command") or detail), f.get("line"))))  # line: what is given there to a shell, put together again
        return next(filter(None, (judge(x, str(f.get("cwd") or f.get("at") or ""), action != "ok_use_command" and kind != "open_app") for x in lines)), None)
    return None


# ---------- the recycle bin ----------

_CLEARS = re.compile(r"(?<![\w.-])clear-recyclebin(?![\w-])([^;|&\n]*)", re.I)
_BIN_FOLDER = re.compile(r"(?<![\w.-])(?:rm|rmdir|rd|del|erase|remove-item|ri)\s[^;|&\n]*?(?:([a-z]):)?[\\/]+\$recycle\.bin", re.I)
_SAYS_CLEAR = re.compile(r"清空回收站|empty recycle bin", re.I)


def empties_bin(command: str) -> bool:
    """Surely (a word about it, or a search for the word, is not it)."""
    try:
        line = risk._without_words(_taken_out(command.replace("\r\n", "\n"))[0])
        for s in _steps(line + "\n" + risk._lines_inside(line)):
            words, _ = _bare(s.words)
            verb, rest = _verb(words[0]) if words else "", " ".join(words[1:]).lower()
            if verb == "clear-recyclebin" and "-whatif" not in rest or verb in _DELETES and re.search(r"[\\/][$\x01]recycle\.bin(?:[\\/]\*?)*(?:\s|$)", rest):
                return True
    except Exception:
        log.exception("could not look for the recycle bin in a command")
    return False


def bin_told(facts: dict | None) -> str:
    """For the question before the recycle bin is emptied: what is in it, and that it does not come back. "" when it is not."""
    f = facts if isinstance(facts, dict) else {}
    kind, text = str(f.get("kind") or ""), risk._without_words(str(f.get("command") or f.get("text") or ""))
    if kind == "steps":
        return next(filter(None, map(bin_told, f.get("steps") or [])), "")
    drives: set[str] = set()
    for m in _CLEARS.finditer(text):
        its = re.search(r"-d\w*[\s:]+((?:[\"']?[a-z][\"']?(?![\w])\s*,?\s*)+)", m.group(1), re.I)
        drives |= set(re.findall(r"[A-Z]", its.group(1).upper())) if its else {""}
    drives |= {(m.group(1) or "").upper() for m in _BIN_FOLDER.finditer(text)}
    if not drives and not risk._EMPTIES_BIN.search(text) and not (kind == "click" and _SAYS_CLEAR.search(str(f.get("target") or ""))):
        return ""
    drive = next(iter(drives)) if len(drives) == 1 else ""  # (of several: all that there is)
    try:
        held = recycle.counted(drive)
    except Exception:  # the question comes all the same
        log.exception("could not count what is in the recycle bin")
        held = None
    if held is None:
        return "清空以后拿不回来。"
    if not held[0]:
        return f"{drive and drive + ' 盘的'}回收站现在是空的。"
    return f"{drive and drive + ' 盘的'}回收站里有 {held[0]} 个，一共 {moves.in_words(held[1])}，清空以后拿不回来。"
