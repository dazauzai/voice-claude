"""交付单: what a piece of work has come to: the files it made, what was not done, and what the user should check. The program works
it out from what was really done (the turns as session_store.py keeps them: every call with its result, every file with what it was
before, every question with your answer) and from how the files are now. No line of it is the model's word: what the model says of its
work is only held against the rest.

A note: {"files": [...], "undone": [...], "check": [...], "more": files that are not listed}; {} where there is nothing to say.
files: {"path", "name", "says": what became of it (新建 …), "there": it can be opened, "code", "list": it is a list of files, moved or
deleted, that its name tells of, "call", "told": which cells, which words (changed.py), "of": the file that this new one was made of and is held against}.
undone, check: {"text", "call"}. call: the tool call that a line is about, "" = none."""
from __future__ import annotations

import collections
import contextlib
import difflib
import hashlib
import html
import logging
import os
import re
import time
import urllib.parse
from functools import cached_property
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, NamedTuple

from . import attachments, changed, documents, moves, native_files, paths, pdf, plan, risk, session_store, testing, text as textmod, todos, transcripts, undo, wipes

log = logging.getLogger(__name__)

SHELLS = re.compile(r"run_shell|bash|powershell|shell|command_execution", re.I)
READS = {"read_file", "read_document", "Read"}
SEARCHES = {"search_files", "Grep"}
LISTS = SEARCHES | {"list_dir", "Glob", "LS", "move_files", "delete_files"}
OTHERS_OWN = {"Write", "Edit", "MultiEdit", "NotebookEdit"}  # Claude Code's and Codex's: what a file was before is not kept
CHANGES = {"write_file", "edit_file", "edit_sheet", "write_document", "edit_document"} | OTHERS_OWN
CODE = frozenset("py pyw pyi js mjs cjs ts tsx jsx css scss less vue java kt c cc cpp h hpp cs go rs rb php sh bash bat cmd ps1 psm1 vbs ahk lua sql r ipynb json "
                 "jsonl yaml yml toml ini cfg conf env xml lock gradle properties gitignore gitattributes editorconfig dockerfile makefile".split())
LEFTOVERS = frozenset("tmp temp pyc pyo crdownload part partial download lock swp blf etl dat-shm dat-wal db-shm db-wal db-journal".split())
FILE = r"(?:docx?|xlsx?|pptx?|pdf|csv|tsv|txt|md|html?|png|jpe?g|gif|webp|bmp|svg|mp[34]|m4a|wav|mov|avi|zip|7z|rar|srt|ics|epub)"
NAMED = 4  # names in one line
LISTED, OPENED, LOOKED_INTO = 200, 24, 4 * 1024 * 1024  # files in a note; those that are looked into, and up to what size
CELLS, COMPARING = 20, 6.0  # places that are told of one file; seconds for finding them in all the files of a note
NOTHING = "没看到动过的文件，没发现没做成的，也没有要核对的。"


# ---------- what a call was ----------

def _tool(call: dict) -> str:
    return re.sub(r"^mcp__.+?__", "", str(call.get("name") or ""))


def _done(call: dict) -> bool:
    return bool(call.get("ok", True)) and not call.get("running")


_SHELL_AROUND = {"powershell": r"-c(?:ommand)?", "pwsh": r"-c(?:ommand)?", "cmd": r"/[ck]", "bash": r"-l?c", "sh": r"-l?c", "zsh": r"-l?c"}


def _bare(command: str) -> str:
    """Without the shell that it is handed to: Codex says "…\\pwsh.exe" -Command 'npm test'."""
    m = re.match(r"\s*&?\s*(\"[^\"\n]+\"|'[^'\n]+'|[^\s\"']+)\s+", command)
    flag = _SHELL_AROUND.get(re.split(r"[\\/]", m[1].strip("\"'"))[-1].lower().removesuffix(".exe")) if m else None
    rest = command[m.end():] if m else ""
    at = re.search(rf"(?:^|\s)(?:{flag})\s+", rest[:200], re.I) if flag else None
    if at is None or re.search(r"[\"'|;&]", rest[:at.start()]):
        return command
    inner = rest[at.end():].strip()
    return inner[1:-1] if len(inner) > 1 and inner[0] == inner[-1] and inner[0] in "\"'" else inner


def _command(call: dict) -> str:
    c = call["input"].get("command") or ""
    return _bare(" ".join(map(str, c)) if isinstance(c, list) else str(c))


def _paths(call: dict) -> list[str]:
    i = call["input"]
    one = i.get("path") or i.get("file_path") or i.get("notebook_path")
    return [str(f) for f in i["files"]] if isinstance(i.get("files"), list) else [str(one)] if one else []


_LOOKS = re.compile(r"(?:\$\w+\s*=\s*)?(?:\$[\w.:]+(?!\s*=)|(?:get|test|select|where|sort|format|measure|resolve|convertfrom|convertto)-\w+|out-(?:string|host)|write-(?:output|host)|dir|ls|gci|gc|gi|cat|"
                    r"type|more|head|tail|tree|find|findstr|sls|[ef]?grep|rg|where|which|echo|cd|pwd|set-location|sl|chcp|ver|hostname|whoami|date|systeminfo|wmic|tasklist|ipconfig|"
                    r"ping|netstat|fc|comp|wc|sort|uniq|stat|file|du|df|diff|foreach(?:-object)?|%|if|else|elseif|try|catch|finally|return|exit|break|continue|start-sleep|sleep|@?echo|out-null|"
                    r"reg(?:\.exe)?\s+query|git\s+(?:-C\s+\S+\s+)?(?:status|diff|log|show|grep|rev-parse|ls-files|blame|describe))(?:\.exe)?(?![\w.-])", re.I)
_OF_ITSELF = re.compile(r"[\w.-]+\s+(?:--?version|-v|version|--help|-h|/\?)", re.I)  # a program that is asked what it is
_PROGRAM = re.compile(r"(?<![\w.\\/-])(python[\d.]*|pyw?|node|npm|npx|pnpm|yarn|pip[\d.]*|uv|ffmpeg|pandoc|soffice|magick|7z\w?|tar|git|docker|javac?|go|cargo|dotnet|msbuild|cmake|make|"
                      r"curl|wget|iwr|invoke-webrequest|robocopy|xcopy|copy-item|copy|cp|move-item|move|mv|rename-item|ren|remove-item|del|rm|new-item|mkdir|compress-archive|"
                      r"expand-archive|set-content|out-file|add-content|export-\w+)(?:\.exe)?(?![\w.-])", re.I)


_HOLDS = re.compile(r"。(?:(?:[A-Z] 盘的)?回收站(?:里有|现在是空的)|清空以后拿不回来)[^？]*(?=可以吗？$)")  # what was in the bin then (wipes.bin_told)
_NO_SUCH = re.compile(r"不是内部或外部命令|无法将“|is not recognized|CommandNotFoundException|command not found|No module named|Cannot find module", re.I)
STILL_RUNS = "还在后台跑"
INSTALLERS = {"pip", "npm", "npx", "pnpm", "yarn", "uv", "conda", "winget", "choco", "scoop"}


def _no_harm(command: str, told: str) -> bool:
    """It ended with an error, but what it was to do is done: the files were copied, the folder was there already, there was nothing to delete or to commit."""
    if re.search(r"\brobocopy\b", command, re.I):
        return bool(re.match(r"退出码 [1-7]\b|Exit code [1-7]\b", told))
    return any(re.search(verb, command, re.I) and re.search(why, told, re.I) for verb, why in (
        (r"^\s*(?:mkdir|md|new-item|ni)\b[^|;&]*$", r"已经?存在|already exists"), (r"^\s*(?:del|erase|rm|rmdir|rd|remove-item|ri)\b[^|;&]*$", r"找不到|cannot find|does not exist|no such file"),
        (r"\bgit\b.*\bcommit\b", r"nothing to commit|nothing added")))


def _looks(command: str) -> bool:
    """A command that only tells something: when it fails nothing is left undone."""
    bare = re.sub(r"\d?>&\d|[\d*]?>{1,2}\s*(?:\$null|nul\b|/dev/null)", "", re.sub(r"\"[^\"]*\"|'[^']*'", "''", command))
    parts = [p for p in (x.strip() for x in re.split(r"[|;&\n(){}]+", bare)) if p]
    only = [_LOOKS.match(p) or _OF_ITSELF.fullmatch(p) for p in parts]
    return bool(parts) and only[0] is not None and all(yes or p.startswith("''") for yes, p in zip(only, parts)) and ">" not in bare.replace("=>", "")


def _program(command: str) -> tuple[str, str]:
    """What a command runs, and its script or first word: ("python", "make.py"), ("npm", "install"), ("pytest", "tests")."""
    m = _PROGRAM.search(command) or re.match(r"[\s&]*[\"']?((?<=[\"'])[^\"']+|\S+)", command) or re.match("()", "")
    name, rest = re.sub(r"(?<=[a-z])[\d.]+$", "", re.split(r"[\\/]", m[1])[-1].lower().removesuffix(".exe")), command[m.end():].lstrip("\"'")
    name = "python" if name in ("py", "pyw") else name
    if inner := re.match(r"(?:\s+-(?!m\s)\S+)*\s+-m\s+([\w.-]+)" if name == "python" else r"(?:\s+-\S+)*\s+([\w.@/-]+)" if name in ("npx", "uvx") else r"\s+run\s+([\w.-]+)" if name == "uv" else r"(?!)", rest):
        name, rest = inner[1].lower(), rest[inner.end():]
    first = re.match(r"(?:\s+(?:-[XW]\s+\S+|-(?!c\s)\S+|run|exec))*\s*(-c(?=\s)|\"[^\"\n]+|'[^'\n]+|[^\s\"'|;&]+)?", rest)
    return name, (first[1] or "").strip("\"'").lower() if first else ""


def _alike(a: str, b: str) -> bool:
    """画图.py and 画图2.py: the second one is written because the first did not work."""
    a, b = (os.path.splitext(re.split(r"[\\/]", x)[-1])[0] for x in (a, b))
    return bool(a and b) and (a.startswith(b) or b.startswith(a) or difflib.SequenceMatcher(None, a, b).ratio() > 0.6)


def _brief(words: str, room: int = 48) -> str:
    words = " ".join(words.split())
    return words if len(words) <= room else words[:room - 1] + "…"


def _some(names: Iterable[str]) -> str:
    names = list(dict.fromkeys(names))
    return "、".join(names[:NAMED]) + (f" 等 {len(names)} 个" if len(names) > NAMED else "")


def _why(told: str, path: str) -> str:
    """Why something did not go, out of what the model was told of it: its first sentence, without the name."""
    first = next((x.strip() for x in re.sub(r"</?\w+_error>", "", told).splitlines() if x.strip()), "")
    if "old_text" in first or "String to replace not found" in first:
        return "要改的那一段没有找到"
    name = os.path.basename(path)
    first = re.sub(r"^(?:没有做成|没有打开|Error)[：:\s]*", "", first).replace(path, name)
    first = re.split(r"[。；]", re.sub(rf"^{re.escape(name)}[\s：:，]*", "", first))[0]
    return _brief(re.sub(r"（[^（）]*）$", "", first), 40)


# ---------- files that commands made ----------

CLOSED = {"venv", "node_modules", "__pycache__", "site-packages"}  # and what begins with a dot
NOT_YOURS = {"appdata", "application data", "local settings", "$recycle.bin", "system volume information", "windows", "program files", "program files (x86)", "programdata"}
ENTRIES, SECONDS, AT_ONCE = 600_000, 4.0, 60.0  # how far a search goes; where many programs write, a longer command is no sign by itself


class Span(NamedTuple):
    """The time in which a command ran, and what was said about it. call: "" = a job in the background, beside which you go on working."""
    begins: float
    ends: float
    call: str
    words: str


def known() -> list[str]:
    """桌面, 下载 and the like. A test says itself which folders those are: it never looks into the real ones."""
    return [] if testing.under_test_runner() else [str(p) for p in paths.known_folders().values()]


def _broad(folder: str) -> bool:
    """A place where many programs keep things: only what lies in it directly is looked at."""
    k = moves.key(folder)
    return k in {moves.key(p) for p in (Path.home(), Path.home().parent, *known())} or os.path.dirname(k) == k


def _far(folder: str) -> bool:
    """On another computer, perhaps not to be reached now."""
    drive = os.path.splitdrive(os.path.abspath(folder))[0]
    return drive.startswith("\\\\") or paths.drive_kind(drive + "\\") == 4


def _closed(path: str, here: str) -> bool:
    """In a folder of a program (.venv, AppData), and not because the work itself is in there."""
    return any(x.startswith(".") or x in NOT_YOURS | CLOSED for x in {x.lower() for x in Path(path).parts} - {x.lower() for x in Path(here).parts})


def _where(commands: list[tuple[str, str]], cwd: str, words: str = "") -> list[tuple[str, bool, bool]]:
    """The folders in which something may have turned up: [(folder, also what is further down in it, only files that are spoken of)].
    commands: with the folder they ran in. words: all that was said about them."""
    out: dict[str, tuple[str, bool, bool]] = {}
    here, places = moves.key(cwd), known()

    def add(folder: str, spoken_of: bool = False) -> None:
        k = moves.key(folder)
        if len(out) < 40 and (k not in out or out[k][2] and not spoken_of) and not _far(folder) and os.path.isdir(folder):
            out[k] = (folder, not spoken_of and not _broad(folder) and (k == here or not moves.within(here, k)), spoken_of)
    for command, at in commands:  # these first: the folder of the work may be a very large one
        for p in risk._named(command, at)[:60]:
            if not re.search(r"[<>|\n]", p) and not _closed(p, at):
                add(p if os.path.isdir(p) else os.path.dirname(p))
    add(cwd)
    for p in {m[0] for m in _CALLED.finditer(words) if os.path.isabs(m[0])}:  # a script says where it puts something, or a command that it has
        if not _closed(p := os.path.normpath(p), cwd):
            add(os.path.dirname(p), True)
    for f in places:
        add(f, not _broad(cwd))
    for f in {cwd, *places} if words and _broad(cwd) else places if words else ():
        for sub in _folders_in(f):
            if sub in words:
                add(os.path.join(f, sub), True)
    return list(out.values())


def _folders_in(folder: str) -> list[str]:
    try:
        with os.scandir(moves.long(folder)) as entries:
            return [e.name for e in entries if len(e.name) > 1 and not e.name.startswith(".") and e.name.lower() not in CLOSED | NOT_YOURS and e.is_dir(follow_symlinks=False)][:3000]
    except OSError:
        return []


def _born(st: os.stat_result) -> tuple[float, bool]:
    """When a file came to be, and whether only the second is known: tar cuts the rest off."""
    ns = getattr(st, "st_birthtime_ns", st.st_ctime_ns)
    return ns / 1e9, not ns % 1_000_000_000


def _walk(folder: str, deep: bool, room: list[float], since: float = float("inf")) -> Iterator[os.DirEntry]:
    """room: the entries and the time that are left for all of the search. since: a folder that came to be later is looked into in any case."""
    todo = collections.deque([folder])
    while todo and room[0] > 0 and time.monotonic() < room[1]:
        try:
            with os.scandir(moves.long(todo.popleft())) as entries:
                for e in entries:
                    room[0] -= 1
                    if e.name.startswith((".", "~$")):
                        continue
                    if not e.is_dir(follow_symlinks=False):
                        yield e
                    elif e.name.lower() not in CLOSED | NOT_YOURS and (st := e.stat(follow_symlinks=False)) and getattr(st, "st_reparse_tag", 0) not in moves._LINKS \
                            and (deep or _born(st)[0] >= since):
                        todo.append(e.path)
        except OSError:
            continue


def appeared(spans: list[Span], commands: list[tuple[str, str]], cwd: str) -> list[tuple[str, bool, str]]:
    """The files that came to be, or were changed, while commands ran: (path, it was not there before, the call)."""
    out: dict[str, tuple[str, bool, str]] = {}
    room, begins = [ENTRIES, time.monotonic() + SECONDS], min((s.begins for s in spans), default=0) - 0.1
    for folder, deep, spoken_of in _where(commands, cwd, "\n".join({s.words for s in spans})) if spans else ():
        for e in _walk(folder, deep, room, begins):
            try:
                st = e.stat()
            except OSError:
                continue
            born, about = _born(st)
            if max(born + 1, st.st_mtime) < begins or getattr(st, "st_file_attributes", 0) & moves.HIDDEN or Path(e.name).suffix.lower().lstrip(".") in LEFTOVERS:
                continue
            for s in spans:
                new, changed = s.begins - (1.1 if about else 0.1) <= born <= s.ends + 0.3, s.begins - 0.1 <= st.st_mtime <= s.ends + 0.3
                named = spoken_of or s.ends - s.begins > AT_ONCE and (not deep or not s.call and not new)  # it has to be: something else may have written it
                if (new or changed) and (not named or e.name in s.words):
                    p = paths.plain(e.path)
                    out.setdefault(moves.key(p), (p, new, s.call))
                    break
    return list(out.values())


# ---------- what is in a file that was made ----------

_TO_COME = re.compile(r"待(?:补充|核实|确认|填写?|定稿?|更新|完善|回填|查证?)(?![\u4e00-\u9fff])|(?<![A-Za-z0-9_])(?:TBD|TBC|TODO(?=\s*[:：）)\]】])|XXX+)(?![A-Za-z0-9_-])|[×✕]{3,}")
_FILL_IN = (r"(?:请(?:在此处?|在这里)?(?:填|输入|补充|插入|描述|说明|注明|选择)|在?(?:此处|这里)(?:填|写|输入|补充|插入|放)|填写(?!说明|要求|须知|指南|规范|示例)|填入|插入|待(?:填写?|补充|确认|核实|定)(?=\s*[】\]＞>}：:，,（(]))"
            r"[^【】\[\]<>＜＞{}\n]{0,24}")
_FIELD = (r"(?:(?:甲方|乙方|贵|本|某|XX?|×+|对方|客户|公司|单位|部门|项目|产品|活动|会议|学校|收件人|联系人|负责人|供应商|签约|签订|合同|开始|结束|起始|截止|出生|身份证|银行)的?)?"
          r"(?:公司|单位|部门|全称|名称?|名字|姓名|抬头|日期|年月日|时间|地点|地址|金额|数额|价格|单价|数量|电话|手机号?码?|联系方式|邮箱|职[位务称]|岗位|签[名字章]|盖章|编号|证件号码?|号码?|账[号户]|开户行|税号)")
_BLANK = re.compile(rf"【\s*(?:{_FILL_IN}|[你您]的{_FIELD})\s*】|[\[<＜{{]\s*(?:{_FILL_IN}|[你您]的{_FIELD}|({_FIELD}))\s*[\]>＞}}](?!\()")
_A_FORM = re.compile(r"模[板版]|范[本文]|样[板本例]|空白|空表|登记表|申请表|报名表|签到表|问卷|表单|template", re.I)  # its blanks are meant to be there; not when it was written after one:
_AFTER = re.compile(rf"\S+\.{FILE}|(?:照着?|按照?|根据|依照|套用?|用|参[照考]|仿照|以)[^，。,；;\n做写建出成画]{{0,24}}?(?:模[板版]|范[本文]|样[板本例])", re.I)
_WRONG = re.compile(r"#(?:REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)")


def words_in(path: Path) -> str | None:
    """What a document or a text file says; None: it is not one to look into. documents.Unreadable: it cannot be opened."""
    ext, st = path.suffix.lower(), path.stat()
    if native_files.secret_file(path) or st.st_size > LOOKED_INTO or getattr(st, "st_file_attributes", 0) & moves.CLOUD:
        return None
    if ext == ".pdf":
        pdf.count(path)
    if ext in documents.MAKES:
        return documents.text(path)
    if ext in (".md", ".txt", ".csv", ".tsv", ".html", ".htm"):
        try:
            return native_files.read_text(path).text
        except native_files.NotText:
            return None
    return None


def _blanks(words: str, ext: str) -> Iterator[str]:
    """What is still to be filled in there. Not code (in a page { } < > and TODO are its own), nor what is a heading: "[时间] 周三下午"."""
    page = ext in (".html", ".htm")
    if ext == ".md":
        words = re.sub(r"```.*?(?:```|\Z)|`[^`\n]+`", " ", words, flags=re.S)
    for m in _BLANK.finditer(words):
        before = words[max(words.rfind("\n", 0, m.start()) + 1, m.start() - 40):m.start()]
        if not (page and m[0][0] in "<＜{" or m[1] and re.fullmatch(r"[\s\-*•·#\d.、（）()]*", before) and re.match(r"[：:]|[ \u3000]+[^\s|]", words[m.end():m.end() + 9])):
            yield m[0]
    yield from (w for w in _TO_COME.findall(words) if not (page or ext in (".xlsx", ".csv", ".tsv")) or re.match(r"待(?:补充|填|回填|查|核实)|[×✕]" + ("" if page else "|T|X"), w))  # (there 待确认 is a state)


def _wrong(words: str) -> list[str]:
    """The cells that came out wrong. What a formula only says in quotes (IFNA(…, "#N/A")) is none."""
    return _WRONG.findall(re.sub(r"(?m)^公式：.*", lambda m: re.sub(r'"[^"\n]*"', "", m[0]), words))


# ---------- one piece of work ----------

_TO_MAKE = (r"(?:[存放输出][成为到进]|命名为|改名[为叫]|改为|叫做|名字叫|文件名叫?|[做写改并合转换整理总缩包][成到进]|导出[成为到]|生成|新建|创建|[写做建画][一两三几\d]?[个份张篇])\s*(?:一[个份张篇]\s*)?"
            rf"[「“\"'《`]?([^\s「」“”\"'《》`，。；、！？\\/:*?<>|]+\.{FILE})(?![A-Za-z0-9])")
_MEANT, _MEANT_OR_NOT = re.compile(rf"(?<!不要)(?<!不用)(?<!不必)(?<!别){_TO_MAKE}", re.I), re.compile(_TO_MAKE, re.I)
_A_PATTERN = re.compile(r"(?:的.*|(?:姓名|名字|日期|部门|编号|公司|单位|学号|职位|标题|序号|年月日?|[-_+ ＋—]|\d)+)\.\w+", re.I)  # 姓名.docx: how the files are to be called; 的销售.xlsx
_SAYS = re.compile(r"存好|存成|存到|存在|存为|保存|生成|写好|写成|写到|写进|写入|做好|做成|导出|放到|放在|放进|创建|新建|建好|输出")
_PERHAPS = re.compile(r"可以|要不要|如果|要是|建议|比如|例如|的话|是否|能不能|需要你|请你|请先|下次|之后再|没有|不存在|失败|无法|不能|没能|没法|[？?]")
_CALLED = re.compile(rf"(?:(?<![A-Za-z])[A-Za-z]:[\\/](?!/)[^\n「」“”《》`*<>|\"]{{0,250}}?|(?<![^\s「“《【（(：:`*，、=]))((?:[^\s\\/:：=*?\"<>|「」『』“”‘’《》（）()【】，。；、！？`]+[\\/]+)*[^\s\\/:：=*?\"<>|「」『』“”‘’《》（）()【】，。；、！？`]+\.{FILE})(?![A-Za-z0-9])", re.I)
_GLUED = re.compile(r"^(?:把|将|跟|和(?![解平谐合约])|与(?!会)|及|从(?!业)|按(?!揭)|照着|根据|参考|对照|打开|读一?下|看一?下|看看|删掉|删除|改一?下|这[个份张]|那[个份张]|[^\s.]*[里中下上]面?的(?=[^.]))+")  # nobody puts a space there
_NAMES = re.compile(rf"[^\s\"'=,;|<>()\[\]{{}}`]+\.{FILE}(?![\w.])", re.I)  # in a command or a script
_N = r"\s*[\d一二两三四五六七八九十几半]+\s*"
_IN_PART = re.compile(rf"(?:[前后第头末]|最后)(?:{_N}[页行]?\s*[-–~到至、和]\s*第?)?{_N}[页行]|\d\s*[-–~到至]\s*\d+\s*[页行]|开头|结尾|前半|后半|目录|表头|首页|封面|[哪几]些?列|列名|第.{{1,4}}[章节]")
_STOPPED = "（被用户"  # how the result of a step begins that the user has stopped, and that of one that was not let through:
_NOT_BEGUN = ("用户没有同意", "用户还没有同意", "用户把", "用户又说了话", plan.REFUSED[:6], native_files.KEYS_IN_COMMAND[:8], wipes.SAYS)


def _offers(answer: str) -> bool:
    """Is the question that it ends with only an offer of something more (要不要我再做一份 PDF？)?"""
    asked = re.findall(r"[^。！？!?\n]*[？?]", answer)[-1:]
    return bool(asked) and bool(re.search(r"要不?要?我|要不要(?:再|顺便|现在)|还(?:需要|要|有)", asked[0])) and not re.search(r"哪|什么|多少|几|谁|怎么|还是", asked[0])


def _ext(path: str) -> str:
    return Path(path).suffix.lower().lstrip(".")


def _last(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


def _without(names: Iterable[str], seen: Iterable[str]) -> list[str]:
    """Those of these names that none of the files seen can be meant by. (What stands before a name is often glued to it: 整理好的名单.xlsx.)"""
    seen = {_last(p).lower() for p in seen}
    return [n for n in names if not any(n.lower().endswith(x) or x.endswith(n.lower()) for x in seen)]


class _Work:
    """turns: those of this work, oldest first; every: of the conversation. changes: what they did to files (SessionStore.changes).
    all_seen: all that tools have answered is known, as it is of our own engine. others: files that other conversations have written.
    at_it: it is still at this work, and asks what is missing."""

    def __init__(self, turns: list[dict], every: list[dict], changes: list[dict], cwd: str, kept: Callable[[str], bytes | None], jobs: Iterable = (), all_seen: bool = True,
                 others: Iterable[str] = (), at_it: bool = False):
        self.turns, self.every, self.changes, self.cwd, self.kept, self.jobs = turns, every, changes, cwd, kept, list(jobs)
        later = every[every.index(turns[-1]) + 1:] if turns[-1] in every else []  # they have a note of their own (this one is worked out again when a job has ended)
        self.others = {moves.key(p) for p in (*others, *(p for t in later for p in (*(d["path"] for d in t.get("diffs") or [] if d["action"] != "move"),
                                                                                   *(r["path"] for r in (t.get("note") or {}).get("files") or [] if not r["list"]))))}
        self.calls = [c for t in turns for c in t.get("tools") or [] if isinstance(c.get("input"), dict)]
        self.at = {c["id"]: i for i, c in enumerate(self.calls)}
        self.all_seen = all_seen and not any(str(c.get("name") or "")[:1].isupper() for t in every for c in t.get("tools") or [])  # Bash, WebFetch: of another engine
        self.runs = [c for c in self.calls if SHELLS.fullmatch(_tool(c)) and _command(c) and not str(c.get("output") or "").startswith(_NOT_BEGUN)]
        parts = [attachments.split(str(t.get("user") or "")) for t in turns]
        self.said, self.given = "\n".join(words for words, _ in parts), [f for _, some in parts for f in some if not moves.within(moves.key(f), moves.key(paths.BOARDS_DIR))]
        self.wish = self.said
        for t in reversed(every[:every.index(turns[0])] if turns[0] in every else []):  # it had asked something back first
            if not textmod.asks(str(t.get("assistant") or "")):
                break
            self.wish = f"{attachments.split(str(t.get('user') or ''))[0]}\n{self.wish}"
        self.answer = "\n".join(str(t.get("assistant") or "") for t in turns)
        self.opened = any(native_files._OPENS.search(_command(c)) for c in self.runs if _done(c)) or any(j.state == "done" for j in self.jobs)  # a program may have read anything
        self.inside: dict[str, str] = {}  # what the files say that it made
        self.files = self._files()
        last = str(turns[-1].get("assistant") or "")  # finished: it does not wait for you to say more
        self.finished = at_it or turns[-1].get("status") == "ok" and (not textmod.asks(last) or _offers(last) and (bool(self.files) or bool(re.search(r"[好完成]了|已经?", last))))
        self._look_into()
        self._compare()
        self.sounds = list({moves.key(r["path"]): r for t in turns for r in t.get("sound") or []}.values())  # recordings, and what became of them at last
        for r in self.sounds:
            self.inside.pop(r["text"], None)  # what was said there is no blank that was left, and no address that it has made up
        its = {moves.key(r["path"]) for r in self.files}
        self.files += [{"path": r["text"], "name": os.path.basename(r["text"]), "what": "there", "by": "", "state": "" if moves.there(r["text"]) else "gone", "code": False, "list": False,
                        "call": r["call"], "was": "", "from": "", "edited": False, "told": {}, "now": "", "yours": ""}
                       for r in self.sounds if r["kind"] == transcripts.MADE_BEFORE and moves.key(r["text"]) not in its]

    def _you_said(self, path: str) -> bool:
        return bool(re.search(re.escape(os.path.basename(path)) + r"(?![A-Za-z0-9])", self.said))

    def full(self, name: str) -> str:
        return os.path.abspath(os.path.join(self.cwd, os.path.expandvars(os.path.expanduser(name))))

    def _after(self, call: dict) -> list[dict]:
        return self.calls[self.at[call["id"]] + 1:]

    def note(self) -> dict[str, Any]:
        undone = [*self._refused(), *self._not_taken_in(), *self._not_heard(), *self._not_changed(), *self._not_run()]
        undone += self._left("\n".join(x["text"] for x in undone))
        check = [*self._decided_itself(), *self._whose(), *self._not_filled_in(), *self._left_behind(), *self._recognised(), *self._read_in_part(), *self._gaps(), *self._not_looked_up(), *self._not_there()]
        if not (self.files or undone or check):
            return {}
        files = [{"path": r["path"], "name": r["name"], "says": _says(r), "there": r["what"] != "deleted" and r["state"] != "gone", "code": r["code"], "list": r["list"],
                  "call": r["call"], "number": 0 if r["list"] else moves.which(r["path"]),
                  **({"told": changed.cut(r["told"], CELLS, session_store.hide_keys), "of": r.get("of", "")} if r.get("told") else {}),
                  **({"unkept": True} if r["what"] == "changed" and not r["was"] else {})} for r in self.files[:LISTED]]
        return {"files": files, "undone": undone, "check": check, "more": len(self.files) - len(files)}

    # ---------- what is known of it ----------

    @cached_property
    def scripts(self) -> dict[str, str]:
        """The code that it wrote, as it was last: a script says what it goes through and what it writes."""
        out = {d["path"]: session_store._as_text(self.kept(d.get("after_file") or "")) or "" for d in self.changes if d["action"] != "move" and _ext(d["path"]) in CODE}
        out.update({self.full(p): str(c["input"].get("content") or "") for c in self.calls if _tool(c) == "Write" and _done(c) for p in _paths(c) if _ext(p) in CODE})
        return out

    @cached_property
    def did(self) -> str:
        """What its commands and scripts went through, and what it was told of files: everything in small letters."""
        return "\n".join([*(f"{'' if _looks(_command(c)) else _command(c)}\n{c.get('output') or ''}" for c in self.calls if _done(c) and (_tool(c) in LISTS or SHELLS.fullmatch(_tool(c)))),
                          *self.scripts.values()]).lower()

    @cached_property
    def around(self) -> list[str]:
        """The files that a name could mean: what it made, and what lies in the folder of the work, on the desktop and so on."""
        out = [r["path"] for r in self.files if not r["list"]]
        places = [self.cwd, *known()]
        words = f"{self.said}\n{self.answer}\n{self.did}"
        places += [os.path.join(f, sub) for f in places if _broad(f) and not _far(f) for sub in _folders_in(f) if sub in words or sub.lower() in words]
        for folder in dict.fromkeys([*places, *map(os.path.dirname, out)]):
            try:
                out += [] if _far(folder) else [os.path.join(folder, n) for n in os.listdir(moves.long(folder))[:5000]]
            except OSError:
                continue
        if not _broad(self.cwd) and not _far(self.cwd):
            out += [e.name for e in _walk(self.cwd, True, [ENTRIES, time.monotonic() + SECONDS])]
        return out

    def _missing(self, names: dict[str, str]) -> list[str]:
        """Those of these names ({name: as it was said, perhaps with its folder}) that no file has: neither there nor where this work could have put it."""
        names = [n for n, whole in names.items() if not os.path.exists(moves.long(self.full(whole)))]
        return _without(names, self.around) if names and not _far(self.cwd) else []

    # ---------- the files ----------

    def _files(self) -> list[dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        lists, moved, old, (spans, commands) = [], set(), set(), self._spans()
        begun = min((s.begins for s in spans), default=float("inf"))
        for d in self.changes:
            if d["action"] == "move":
                gone = [s[0] for s in (undo.kept_steps(self.kept(d.get("before_file") or "")) or {"steps": []})["steps"]] if d.get("deleted") else []
                lists.append({"files": gone or d.get("files") or [], "path": d["path"], "name": d.get("name") or "", "what": "deleted" if d.get("deleted") else "moved", "by": "", "state": "", "code": False, "list": True,
                              "call": d.get("call", "")})
                moved |= {moves.key(p) for p in d.get("files") or []}
                old |= {k for k in map(moves.key, gone) if k not in rows}
            else:
                its = d.get("born", 0) >= begun  # a command of this work had made it
                r = rows.setdefault(moves.key(d["path"]), {"new": d["action"] == "create" or its, "was": "" if its else d.get("before_file") or ""})
                r["by"] = "command" if its and d.get("call") in {s.call for s in spans} else ""
                r["told"] = {} if "told" in r else d.get("told") or {}  # (of several changes: see _compare)
                r["yours"] = d.get("yours", "")
                r.update(path=d["path"], call=d.get("call") or "", gone=d["action"] == "delete" or bool(d.get("in_bin")), now=d.get("after_hash") or "", listed=bool(d.get("in_bin")),
                         number=d.get("number") or 0, edited=r.get("edited") or d["action"] != "delete")
        for c in (c for c in self.calls if _tool(c) in OTHERS_OWN and _done(c)):
            renamed = {self.full(new): self.full(was) for new, was in (c["input"].get("renamed") or {}).items()}  # by a patch of Codex
            for p in (p for p in map(self.full, _paths(c)) if p not in renamed.values()):
                number, was = (c.get("numbers") or {}).get(p), renamed.get(p)  # 0: it is what the call has deleted
                r = {"from": was, **rows.pop(moves.key(was), {"new": False, "edited": True})} if was else {"new": p in map(self.full, c.get("new") or []), "edited": True}
                rows.setdefault(moves.key(p), r).update(path=p, call=c["id"], number=number or 0, gone=number == 0)
        rows = self._followed(rows)
        theirs = {(c["id"], moves.key(p)) for c in self.calls for p in c.get("theirs") or ()}  # saved in Excel while that command ran
        for p, new, call in appeared(spans, commands, self.cwd):
            k = moves.key(p)
            if k not in self.others and (call, k) not in theirs and (new or k not in moved):  # (one of a list keeps its age)
                r = rows.setdefault(k, {"path": p, "new": new, "by": "command", "call": call})
                if r.get("gone"):  # it was deleted, and then made again
                    r.update(gone=False, listed=False, by="command", call=call)
        its = {k for k, r in rows.items() if r["new"] and (k not in old or r.get("by"))}
        lists = [r for r in lists if not (some := r.pop("files")) or not {moves.key(p) for p in some} <= its]  # what it made and put somewhere, or deleted again, is no news
        for k in [k for k, r in rows.items() if r.get("gone") and r["new"] or r.get("listed") or r.get("was") and r["was"] == r.get("now") and "from" not in r]:
            del rows[k]  # made and gone again; one of a list that was deleted; as it was
        out = []
        for r in rows.values():
            name = os.path.basename(r["path"])
            out.append({"path": r["path"], "name": name, "what": "deleted" if r.get("gone") else "new" if r["new"] else "moved" if "from" in r else "changed", "by": r.get("by", ""), "state": "",
                        "code": (_ext(name) or name.lower().lstrip(".")) in CODE, "list": False, "call": r["call"], "was": r.get("was", ""), "from": r.get("from", ""), "edited": r.get("edited", False),
                        "told": r.get("told") or {}, "now": r.get("now", ""), "yours": r.get("yours", "")})
        return sorted(out, key=lambda r: r["code"]) + lists

    def _followed(self, rows: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """With those that a command has renamed or moved where they are now. A file keeps its number then."""
        out: dict[str, dict[str, Any]] = {}
        for k, r in rows.items():
            if r.get("number") and not r.get("listed") and (r.get("gone") or not moves.there(r["path"])):
                now = moves.found(r["number"], r["path"])
                if now and not _closed(now, self.cwd):
                    r.update(gone=False, path=now, **{} if moves.key(now) == k else {"from": r["path"]})
                    k = moves.key(now)
                    if "from" in r and "from" in out.get(k, {}):  # it was renamed twice
                        r["from"], r["edited"] = out[k]["from"], r["edited"] or out[k]["edited"]
            if k in out and r.get("gone"):
                continue
            out[k] = {**r, "new": True} if k in out and out[k]["new"] and "from" not in r else r
        return out

    def _spans(self) -> tuple[list[Span], list[tuple[str, str]]]:
        more = "\n".join([self.answer, *self.scripts.values()])
        did = [c for c in self.runs if c.get("done_at") and not _looks(_command(c))]
        spans = [Span(c["done_at"] - (c.get("duration_ms") or 0) / 1000, c["done_at"], c["id"], f"{_command(c)}\n{c.get('output') or ''}\n{more}") for c in did]
        spans += [Span(j.started, j.ended or time.time(), "", f"{j.command}\n{more}") for j in self.jobs]
        return spans, [(_command(c), self.cwd) for c in did] + [(j.command, j.cwd) for j in self.jobs]

    def _look_into(self) -> None:
        """How they are now, and what they say."""
        n = 0
        for r in list(self.files):
            if r["list"] or r["what"] == "deleted":
                continue
            p = Path(moves.long(r["path"]))
            try:
                size = p.stat().st_size
            except OSError:
                r["state"] = "gone"
                if r["what"] == "new" and any(_done(c) and SHELLS.fullmatch(_tool(c)) and not _looks(_command(c)) for c in self.calls[self.at.get(r["call"], len(self.calls)) + 1:]):
                    self.files.remove(r)  # a file of its own that it has cleared away with a command
                continue
            if not size:
                r["state"] = "empty"
            elif not r["code"] and n < OPENED:
                n += 1
                try:
                    if words := words_in(p):
                        self.inside[r["path"]] = words
                except documents.Unreadable as e:
                    r["state"] = "" if "密码" in str(e) else "broken"
                except Exception as e:  # no fault of the file
                    log.info("not looked into: %s: %s", type(e).__name__, e)

    def _compare(self) -> None:
        """Which cells and words of a table, a Word file or slides are other ones: against what it was, or against the file that a new one was made of."""
        n, until, was = 0, time.monotonic() + COMPARING, {moves.key(r["path"]): r["was"] for r in self.files if r.get("was")}
        for r in self.files:
            told, r["told"] = r.get("told") or {}, {}
            if r["list"] or r["state"] or r["what"] == "deleted" or not (r["was"] or r["what"] == "new") or time.monotonic() > until or (now := _content(r["path"])) is None:
                continue
            if r["was"] and told and (r["yours"] == "after" or hashlib.sha256(now).hexdigest() == r["now"]):  # (what you have saved on top of it is not its work)
                r["told"] = told
            elif n < OPENED:
                n += 1
                if r["was"]:
                    r["told"] = changed.told(r["name"], self.kept(r["was"]), now)
                else:
                    self._held_against(r, now, was)

    def _held_against(self, r: dict[str, Any], now: bytes, was: dict[str, str]) -> None:
        """A new file, and the one that it was made of: as that is now, or as it was before this work (a script can put a copy aside first)."""
        best = 0.5
        for p, its in self._made_of(r):
            name = os.path.basename(p)
            before = self.kept(was[k]) if (k := moves.key(p)) in was else None
            for of, raw in ((f"{BEFORE} {name}", before), (name, _content(p))):
                if raw == now:
                    r.update(told={}, of="", copy=f"是 {name} {BEFORE}样子" if raw is before else f"和 {name} 一样")
                    return
                words, share = changed.compared(r["name"], raw, now) if raw else ({}, 0.0)
                if words and (share > best or share == best and not r["told"]):
                    best = share
                    r.update(told=words, of=of, its=its)

    def _made_of(self, r: dict[str, Any]) -> list[tuple[str, bool]]:
        """The files that a new one can have been made of: those of its kind that this work read, was given or named (True), and of one that a command made also those
        that lie beside it under a like name."""
        path, near = r["path"], []
        ext, folder, own = _ext(path), os.path.dirname(path), {moves.key(x["path"]) for x in self.files if not x["list"] and x["what"] == "new"}
        if r["by"]:
            with contextlib.suppress(OSError):
                near = [os.path.join(folder, n) for n in os.listdir(moves.long(folder))[:5000] if _ext(n) == ext and _alike(n, path) and not n.startswith("~$")]
        its = {moves.key(p): p for p in reversed(self.sources) if _ext(p) == ext}
        some = {**{moves.key(p): p for p in reversed(near)}, **its}
        return sorted(((p, k in its) for k, p in reversed(some.items()) if k not in own and not _far(p) and os.path.isfile(moves.long(p))), key=lambda x: not _alike(x[0], path))[:3]

    @cached_property
    def sources(self) -> list[str]:
        """The files that this work read or was given, and those that its commands and scripts name."""
        out, until = [*self.given, *(self.full(p) for c in self.calls if _tool(c) in READS and _done(c) for p in _paths(c))], time.monotonic() + 2
        for c in self.runs:
            if not _looks(_command(c)) and time.monotonic() < until:  # (it looks into folders)
                out += [*risk.named_files(_command(c), self.cwd)[:50], *native_files.documents_of(_command(c), self.cwd)]
        return list(dict.fromkeys(out))

    # ---------- what was not done ----------

    def _open_questions(self, own: bool) -> Iterator[dict]:
        """What you said no to, or did not answer, and did not say yes to later. own: its own questions (ask_user), not those for your permission."""
        asked = [{**a, "q": _HOLDS.sub("", a["q"])} for t in self.turns for a in t.get("asked") or [] if (a.get("what") == "ask_user") == own]
        for i, a in enumerate(asked):
            if not a["yes"] and not any(b["q"] == a["q"] or b["yes"] and b["what"] == a["what"] and a.get("said") for b in asked[i + 1:]):  # (said: what should be different, so it asked again)
                yield a

    def _refused(self) -> Iterator[dict[str, str]]:
        for a in self._open_questions(False):
            if a.get("barred") in (wipes.LISTED, wipes.SLIP) and self._done_as_told(a):
                continue
            what = re.sub(r"^(?:我?想|要)(?=\S)", "", re.split(r"[，,。]?\s*(?:可以|行|好)?吗[？?]", a["q"].strip())[0])
            why = "没等到你答复" if a["yes"] is None else "没有做" if a.get("barred") in (wipes.NEVER, wipes.LISTED, wipes.SLIP) else "权限里禁止" if a.get("barred") else "你没同意"
            yield {"text": f"{why}：{_brief(what, 60)}", "call": a.get("call", "")}

    def _done_as_told(self, a: dict) -> bool:
        """A whole folder that was then deleted with delete_files; a line that had gone wrong and was then written right (wipes.py)."""
        after = [d for d in self.calls[self.at.get(a.get("call", ""), len(self.calls)) + 1:] if _done(d)]
        return any(_tool(d) == "delete_files" or a["barred"] == wipes.SLIP and SHELLS.fullmatch(_tool(d)) and not _looks(_command(d)) for d in after)

    def _not_taken_in(self) -> list[dict[str, str]]:
        """Files that could not be read, and those that you gave it and it never opened."""
        got, bad = {}, {}
        for c in self.calls:
            for p in map(self.full, _paths(c) if _tool(c) in READS else []):
                if _done(c):
                    got[moves.key(p)] = p
                elif not c.get("running"):
                    bad[moves.key(p)] = (p, str(c.get("output") or ""), c)
        met = [p for c in self.calls if _tool(c) in CHANGES and _done(c) for p in _paths(c)] + [p for c in self.runs if _done(c) for p in risk.named_files(_command(c), self.cwd)]
        out: dict[str, list[tuple[str, str]]] = {}
        given = {moves.key(f) for f in self.given}
        for k, (p, told, call) in bad.items():
            name, missing = os.path.basename(p), "没有这个文件" in told or "does not exist" in told
            if k in got or told.startswith((*_NOT_BEGUN, _STOPPED)) or missing and k not in given and not self._you_said(p):  # a name that it only thought of
                continue
            if missing and (name.lower() in self.did or not _without([name], [*got.values(), *met])):  # it lay somewhere else, and was found there
                continue
            if any(_done(c) and (SHELLS.fullmatch(_tool(c)) and not _looks(_command(c)) and name.lower() in _command(c).lower() or not missing and _tool(c) in READS and any(_alike(f, name) for f in _paths(c)))
                   for c in self._after(call)):
                continue  # a program has read it, or made one of it that could be read
            out.setdefault("" if missing else _why(told, p), []).append((name, call["id"]))
        tried = [*(p for p, *_ in bad.values()), *(p for c in self.calls if _tool(c) in CHANGES for p in _paths(c))]  # (these are told of here, or in _not_changed)
        if self.finished and self.files and (gone := self._nowhere([*got.values(), *met, *tried])):
            out.setdefault("", []).extend((n, "") for n in gone)
        rows = [{"text": f"没读成：{_some(n for n, _ in some)}（{why}）" if why else f"没找到：{_some(n for n, _ in some)}", "call": some[0][1]} for why, some in out.items()]
        if self.finished and not self.opened:
            words = self._all_words()
            if unseen := [os.path.basename(f) for f in dict.fromkeys(self.given) if os.path.basename(f) not in words]:
                rows.append({"text": f"没看：{_some(unseen)}", "call": ""})
        return rows

    def _nowhere(self, met: list[str]) -> list[str]:
        """Files that you spoke of and that are in no place it went to; not those that were to be made (see _left). met: what it opened or tried to."""
        said = {_GLUED.sub("", _last(m[1])): m[0] for m in _CALLED.finditer(self.said) if not re.search(rf"[*?]|^\.|的\.\w+$|\.{FILE}[-~—到至]", m[1], re.I)}  # (1.jpg-9.jpg)
        names = _without([n for n in said if n and n.lower() not in self.did], [*_MEANT_OR_NOT.findall(self.said), *met, *self.given])
        return self._missing({n: said[n] for n in names}) if names else []

    def _all_words(self) -> str:
        """Everything that went into tools and came out of them in this conversation."""
        return "\n".join(f"{_flat(c.get('input'))}\n{c.get('output') or ''}" for t in self.every for c in t.get("tools") or [])

    def _not_heard(self) -> Iterator[dict[str, str]]:
        """Recordings that are no text yet."""
        for r in self.sounds:
            name = os.path.basename(r["path"])
            if r["kind"] == transcripts.FAILED:
                yield {"text": f"没有转成文字：{name}（{r['why'].rstrip('。')}）", "call": r["call"]}
            elif r["kind"] == transcripts.HALF:
                yield {"text": f"没转完：{name}（" + (f"转到 {transcripts.how_long(r['at'])}" if r["at"] else "还没转出字来") + "）", "call": r["call"]}
            elif r["kind"] == transcripts.NOT_BEGUN:
                yield {"text": f"还没转：{name}", "call": r["call"]}

    def _gaps(self) -> Iterator[dict[str, str]]:
        """Where something is missing in the text of a recording."""
        for r in self.sounds:
            if r["kind"] == transcripts.DONE:
                yield from ({"text": f"{os.path.basename(r['text'])}：{note.rstrip('。')}", "call": r["call"]} for note in r["notes"])

    def _not_changed(self) -> list[dict[str, str]]:
        """Files that could not be written, and those of a list that stayed where they were."""
        out: dict[str, tuple[str, str, str, str]] = {}
        sound = {moves.key(r["path"]): r["call"] for r in self.files if not r["list"] and r["what"] != "deleted" and r["state"] in ("", "empty")}
        for c in self.calls:
            told = str(c.get("output") or "")
            if _tool(c) not in CHANGES or _done(c) or c.get("running") or told.startswith((*_NOT_BEGUN, _STOPPED)):  # (what you said no to: see _refused)
                continue
            after = self._after(c)
            later = [self.full(f) for d in after if _done(d) and _tool(d) in CHANGES for f in _paths(d)]
            for p in map(self.full, _paths(c)):
                k, missing = moves.key(p), "没有这个文件" in told or "does not exist" in told
                if k in map(moves.key, later) or sound.get(k) in {d["id"] for d in after} or missing and (not self._you_said(p) or not _without([os.path.basename(p)], later)):
                    continue  # it was made good, by a command or where the file really lay
                out[k] = ("没找到" if missing else "没写成" if _tool(c).lower().startswith("write") else "没改成", os.path.basename(p), "" if missing else _why(told, p), c["id"])
        for f in (f for t in self.turns for f in t.get("failed") or []):
            if os.path.exists(moves.long(f["path"])):
                out[moves.key(f["path"])] = ("没删成" if f.get("deleted") else "没动成", os.path.basename(f["path"]), _brief(f["why"], 40), f.get("call", ""))
        for c in self.calls:
            if _tool(c) in ("move_files", "delete_files") and not _done(c) and not c.get("running") and not str(c.get("output") or "").startswith((*_NOT_BEGUN, _STOPPED)):
                after = {d["id"]: _tool(d) for d in self._after(c) if _done(d)}
                if _tool(c) not in after.values() and not any(r["call"] in after and r["what"] in ("moved", "deleted") for r in self.files):  # (or a command did it then)
                    out[_tool(c)] = ("没成", "删除文件" if _tool(c) == "delete_files" else "整理文件", "", c["id"])
        by: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for did, name, why, call in out.values():
            by.setdefault((did, why), []).append((name, call))
        return [{"text": f"{did}：{_some(n for n, _ in some)}" + (f"（{why}）" if why else ""), "call": some[0][1]} for (did, why), some in by.items()]

    def _not_run(self) -> list[dict[str, str]]:
        """Commands that failed and that nothing later made up for. Not one that only looks."""
        out = {}
        for c in self.runs:
            command, told = _command(c), str(c.get("output") or "")
            if not _done(c) and not _looks(command) and not _no_harm(command, told) and not self._made_good(command, told, self._after(c)):
                out[command] = {"text": f"命令没跑{'完' if c.get('running') or told.startswith(('等了', _STOPPED)) else '成'}：{_brief(command)}", "call": c["id"]}
        return list(out.values())

    def _wanted(self, command: str) -> dict[str, str]:
        """The documents that a command is about: those that it names, or the script that it runs."""
        words = "\n".join([command, *(text for p, text in self.scripts.items() if os.path.basename(p).lower() in command.lower())])
        names = {_last(n): n for n in _NAMES.findall(words) if not re.search(r"[*?$%]|://", n)}
        if to := re.search(r"--convert-to\s+[\"']?(\w+)", command):
            names |= {f"{os.path.splitext(n)[0]}.{to[1]}": f"{os.path.splitext(n)[0]}.{to[1]}" for n in list(names)}
        return names

    def _made_good(self, command: str, told: str, after: list[dict]) -> bool:
        """Has the work got there after all: by the same command, by the next version of it, or in another way?"""
        after = [d for d in after if _done(d)]
        went = [x for x in map(_command, (d for d in after if SHELLS.fullmatch(_tool(d)))) if x and not _looks(x)]
        if command in went:
            return True
        wanted, (name, first) = self._wanted(command), _program(command)
        if wanted and self._missing(wanted):
            return False
        if any(n == name and (f == first or first == "-c" or name in ("python", "node") and _alike(f, first)) for n, f in map(_program, went)):
            return True
        ids = {d["id"] for d in after}
        if any(r["call"] in ids and not _without([r["name"]], wanted) for r in self.files):
            return True
        none = _NO_SUCH.search(told) or name in INSTALLERS and not re.search(r"装|依赖|install", self.said, re.I)  # this computer has no such program: it went another way
        if none and not self.files:
            return any(SHELLS.fullmatch(_tool(d)) or _tool(d) in READS for d in after)
        on = any(_tool(d) in CHANGES | READS for d in after) or any(r["call"] in ids for r in self.files)
        return bool(none) and on or (first == "-c" or not _PROGRAM.search(command)) and (on or bool(went))

    def _left(self, told: str) -> Iterator[dict[str, str]]:
        """Steps of its list that it has not ticked off, files that you named and that it did not make, what still runs. told: what is said of it already."""
        steps = [t["text"] for t in todos.at(self.turns).get("todos") or [] if t["state"] == "todo" or t["state"] == "doing" and not self.finished]
        if steps and (self.finished or self.turns[-1].get("status") != "ok"):
            yield {"text": f"步骤单上没勾：{todos.by_name(steps)}", "call": next((c["id"] for c in reversed(self.calls) if todos.read(_tool(c), c["input"])), "")}
        if self.finished:
            had = [p for t in self.turns for d in t.get("diffs") or [] for p in (*(d.get("files") or []), d["path"])]  # what you have put back, it had made
            names = [n for n in dict.fromkeys(_MEANT.findall(self.said)) if not _A_PATTERN.fullmatch(n) and n.lower() not in self.did and n not in told]
            for name in self._missing({n: n for n in _without(names, [*had, *self.given])}):
                yield {"text": f"没有做：{name}", "call": ""}
        for j in self.jobs:
            if j.state in ("running", "failed"):
                yield {"text": f"{STILL_RUNS if j.state == 'running' else '后台任务没跑成'}：{_brief(session_store.hide_keys(j.note or j.command))}", "call": ""}

    # ---------- what is to be checked ----------

    def _decided_itself(self) -> Iterator[dict[str, str]]:
        if self.turns[-1].get("status") == "ok":
            for a in self._open_questions(True):
                yield {"text": f"没等到你回答，它自己定的：{_brief(a['q'], 60)}", "call": a.get("call", "")}

    def _whose(self) -> Iterator[dict[str, str]]:
        """While a command ran you had it open in Excel or WPS too, and it cannot be told who has changed what (watch.py)."""
        here = {moves.key(r["path"]): r["name"] for r in self.files if r["what"] != "deleted"}
        for k, call in {moves.key(d["path"]): d.get("call", "") for d in self.changes if d.get("yours") == "perhaps"}.items():
            if k in here:
                yield {"text": f"{here[k]} 分不清是谁改的，里面可能有你自己存的", "call": call}

    def _not_filled_in(self) -> Iterator[dict[str, str]]:
        """Blanks in a document, and cells that came out wrong; not those that were there before or stand in your own files."""
        own, form = None, _A_FORM.search(_AFTER.sub(" ", self.wish))  # (a blank of the form that it was written after is one)
        for r in self.files:
            words, before = self.inside.get(r["path"]), session_store._as_text(self.kept(r["was"])) if r.get("was") else None
            if not words or r["what"] == "moved" or r["what"] == "changed" and before is None:  # what it was is not known: what stands there may be yours
                continue
            ext = Path(r["path"]).suffix.lower()
            empty = [] if form or _A_FORM.search(r["name"]) else list(_blanks(words, ext))
            n, wrong = (collections.Counter(now) - collections.Counter(was) for now, was in (
                (empty, _blanks(before or "", ext) if empty else ()), *([(_wrong(words), _wrong(before or ""))] if ext in (".xlsx", ".csv", ".tsv") else [((), ())])))
            if (n or wrong) and own is None:
                own = self._yours()
            if n and r["by"]:  # what a command has copied or unpacked is yours
                n = {w: k for w, k in n.items() if w in self.wrote}
            if n := collections.Counter({w: k for w, k in n.items() if w not in (self.wish if w[0] in "【[<＜{" else own)}):
                some = "、".join(f"“{w}”{f' {k} 处' if k > 1 else ''}" for w, k in n.most_common(3)) + (" 等" if len(n) > 3 else "")
                yield {"text": f"{r['name']} 里还有 {some}", "call": r["call"]}
            if wrong := collections.Counter({w: k for w, k in wrong.items() if w not in own}):
                yield {"text": f"{r['name']} 里有 {wrong.total()} 格算错了（{'、'.join(list(wrong)[:3])}）", "call": r["call"]}

    def _left_behind(self) -> Iterator[dict[str, str]]:
        """Formulas that did not go along with their rows or are gone, charts and pictures that a program has lost. Not what you wanted gone yourself, and not of a new
        file that only lies beside one with a like name."""
        wish = _KEPT_AS_IT_IS.sub("", self.wish)  # 图表不要动
        for r in self.files:
            for k, words in (r.get("told") or {}).get("check", {}).items() if not r.get("of") or r["its"] else ():
                if not (k in _WANTED_GONE and _WANTED_GONE[k].search(wish)):
                    yield {"text": f"{r['name']} {_against(r['of'])}，{words}" if r.get("of") else f"{r['name']} 里{'有 ' if words[0].isdigit() else ''}{words}", "call": r["call"]}

    @cached_property
    def wrote(self) -> str:
        """What the model itself has written: in its answer, into tools, into scripts."""
        return "\n".join([self.answer, *(_flat(c["input"]) for c in self.calls), *self.scripts.values()])

    def _yours(self) -> str:
        """What you said, and what stood in the files that it read. (Of a long one only the ends are kept with the call.)"""
        calls = [c for t in self.every for c in t.get("tools") or [] if isinstance(c.get("input"), dict) and _done(c)]
        out = [str(t.get("user") or "") for t in self.every] + [str(c.get("output") or "") for c in calls if _tool(c) in READS | SEARCHES or SHELLS.fullmatch(_tool(c))]
        made = {moves.key(r["path"]) for r in self.files if not r["list"]}
        for p in list(dict.fromkeys(self.full(p) for c in calls if _tool(c) in READS for p in _paths(c)))[-OPENED:]:
            try:
                out.append("" if moves.key(p) in made else words_in(Path(moves.long(p))) or "")
            except Exception:  # it is gone, or cannot be opened any more
                continue
        return "\n".join(out)

    def _recognised(self) -> Iterator[dict[str, str]]:
        if some := [r for t in self.turns for r in t.get("read") or [] if r.get("scan")]:
            yield {"text": f"{_some(os.path.basename(r['path']) for r in some)} 的字是电脑认出来的，数字可能有错", "call": some[0].get("call", "")}

    def _read_in_part(self) -> Iterator[dict[str, str]]:
        """Documents of which it saw only some pages, although nobody asked for only these and no program went through them."""
        if self.opened or _IN_PART.search(self.wish):
            return
        searched = [moves.key(self.full(p)) for c in self.calls if _tool(c) in SEARCHES and _done(c) and c["input"].get("pattern") for p in _paths(c) or [self.cwd]]
        got: dict[str, dict] = {}
        for r in (r for t in self.every for r in t.get("read") or []):
            was = got.get(moves.key(r["path"])) or {}
            got[moves.key(r["path"])] = {**r, "seen": (was["seen"] if was.get("of") == r["of"] else set()) | set(range(r["first"], r["last"] + 1))}
        for k in dict.fromkeys(moves.key(r["path"]) for t in self.turns for r in t.get("read") or []):
            r, seen = got[k], got[k]["seen"]
            if not seen or len(seen) >= r["of"] or _ext(r["path"]) in CODE or any(moves.within(k, s) for s in searched):
                continue
            a, b = min(seen), max(seen)
            pages = f" {len(seen)} {r['unit']}" if b - a + 1 != len(seen) else f"第 {a} {r['unit']}" if a == b else f"第 {a}–{b} {r['unit']}"
            yield {"text": f"{os.path.basename(r['path'])} 只读了{pages}，共 {r['of']} {r['unit']}", "call": r.get("call", "")}

    def _not_looked_up(self) -> Iterator[dict[str, str]]:
        """Addresses in the answer and in what it wrote that no tool has brought and you have not said."""
        looked = any(_tool(c) in ("web_search", "web_fetch") for c in self.calls)
        if not self.all_seen or not looked and (not self.inside or any(r["code"] for r in self.files)):  # (how a program is set up it may well know)
            return
        wrote = [w for p, w in self.inside.items() if Path(p).suffix.lower() in (".docx", ".pptx", ".md", ".txt")]
        said = {x for x in textmod.links("\n".join([self.answer, *wrote])) if "/" in x and not re.match(r"localhost|127\.|192\.168\.|(?:[\w-]+\.)*example\.", x)}
        if not said:
            return
        brought = [str(t.get("user") or "") for t in self.every]  # and what it has only written down itself is none:
        for c in (c for t in self.every for c in t.get("tools") or [] if isinstance(c.get("input"), dict)):
            if _tool(c) not in CHANGES:
                brought += [str(c.get("output") or ""), *([_flat(c["input"])] if _done(c) else [])]
            elif any(_ext(p) in CODE for p in _paths(c)):
                brought.append(_flat(c["input"]))  # a program that fetches it
        words = urllib.parse.unquote(html.unescape("\n".join(brought)))
        known_ = textmod.links(words) | {urllib.parse.unquote(x) for t in self.every for c in t.get("tools") or [] for x in c.get("links") or []}
        if new := sorted(x for x in map(urllib.parse.unquote, said) if x not in words and not any(k.startswith(x) or x.startswith(k + "?") for k in known_)):
            yield {"text": f"{'这个网址' if len(new) == 1 else f'这 {len(new)} 个网址'}不是查到的：{_some(_brief(x, 60) for x in new)}", "call": ""}

    def _not_there(self) -> Iterator[dict[str, str]]:
        """Files that the answer says were made, and that are nowhere."""
        said = {}
        for s in re.split(r"[\n。！；]", self.answer):
            if _SAYS.search(s) and re.search(r"已|了|好", s) and not _PERHAPS.search(s):  # (not: 保存为 a.html 就行)
                said.update({_last(m[1]): m[0] for m in _CALLED.finditer(s)})
        words = self._all_words() + self.said if said else ""
        if gone := self._missing({n: whole for n, whole in said.items() if n not in words}):
            yield {"text": f"回答里说的 {_some(gone)} 没有找到", "call": ""}


def _flat(value: Any) -> str:
    if isinstance(value, dict):
        return "\n".join(map(_flat, value.values()))
    return "\n".join(map(_flat, value)) if isinstance(value, list) else str(value)


_OUT = r"(?:删|去掉|去除|不要|拿掉|清掉|清除|清空|移除|取消|不留)"
_KEPT_AS_IT_IS = re.compile(r"(?:不要|不能|不许|不准|不用|别|勿)(?:再|都|给我|随便|乱|把[^，。；]{0,8}?)*(?:动|改|丢|删|弄|碰|去|拿|清|移|取消|换|变|转|影响|破坏|少)[^，。；]*")
_WANTED_GONE = {"lost": re.compile(rf"公式[^，。；]{{0,8}}{_OUT}|{_OUT}[^，。；]{{0,8}}公式|(?:[转变换改贴]成|只要|只留)[^，。；]{{0,4}}(?:数值|数字|结果)"),
                "gone": re.compile(rf"(?:图|宏|透视|框|形状|控件|按钮|切片)[^，。；]{{0,8}}{_OUT}|{_OUT}[^，。；]{{0,12}}(?:图|宏|透视|框|形状|控件|按钮|切片)")}
BEFORE = "改之前的"


def _against(of: str) -> str:
    return f"和{'' if of.startswith(BEFORE) else ' '}{of} 比"


def _content(path: str) -> bytes | None:
    """The bytes of a table, a Word file or slides that is to be compared; not of one that is only in the cloud."""
    p = Path(moves.long(path))
    try:
        st = p.stat()
        return p.read_bytes() if p.suffix.lower() in changed.SUFFIXES and st.st_size <= changed.LARGEST and not getattr(st, "st_file_attributes", 0) & moves.CLOUD and not native_files.secret_file(path) else None
    except OSError:
        return None


def _says(r: dict[str, Any]) -> str:
    if r["list"]:
        return ""
    cells = (r.get("told") or {}).get("says", "")
    did = "以前转过" if r["what"] == "there" else "删掉了" if r["what"] == "deleted" else ("命令做的" if r["what"] == "new" else "命令改的") if r["by"] else "新建" if r["what"] == "new" else "改过"
    if r["what"] == "moved":
        was, now = Path(r["from"]), Path(r["path"])
        did = "，".join(x for x in (cells or "改过" if r["edited"] else "", "" if moves.key(was.parent) == moves.key(now.parent) else f"移到了 {now.parent.name or now.parent}",
                                   "" if was.name == now.name else f"原来叫 {was.name}") if x)
    elif cells or r.get("copy"):
        did += f"，{r['copy']}" if r.get("copy") else f"，{_against(r['of'])}：{cells}" if r.get("of") else f"：{cells}"
    return did + {"gone": "，不在了", "empty": "，是空的", "broken": "，打不开"}.get(r["state"], "")


def made_out(*args: Any, **more: Any) -> dict[str, Any]:
    """The note of one piece of work (see _Work for what it takes); {} when there is nothing to say."""
    return _Work(*args, **more).note()


# ---------- in words ----------

def told(note: dict[str, Any], check: str = "要用户核对", most: int = 60) -> str:
    """All of it, for the model and for a document."""
    if not note:
        return NOTHING
    files = [f"{r['name']}：{r['path']}" if r["list"] else f"{r['path']}（{r['says']}）" + _cells(r) for r in note["files"][:most]]
    if more := len(note["files"]) + note["more"] - len(files):
        files.append(f"…还有 {more} 个")
    parts = (("文件", files), ("没做成", [x["text"] for x in note["undone"]]), (check, [x["text"] for x in note["check"]]))
    return "\n\n".join(f"{title}：\n" + "\n".join(f"- {x}" for x in rows) for title, rows in parts if rows)


def _cells(r: dict[str, Any], most: int = 12) -> str:
    if not (what := changed.cut(r.get("told") or {}, most)):
        return ""
    return "".join(f"\n  - {changed.line(x)}" for x in what["rows"]) + (f"\n  - 还有 {what['more']} 处没有列出" if what["more"] else "")


def of_tables(note: dict[str, Any]) -> bool:
    """Does it tell of a table, a Word file or slides that have become other ones?"""
    return any(r["told"]["rows"] if r.get("told") else not r["list"] and re.match("改过|命令改的", r["says"]) and Path(r["name"]).suffix.lower() in changed.SUFFIXES for r in note.get("files") or [])


def cells_spoken(note: dict[str, Any]) -> str:
    """改了哪几格: what became of the tables and documents of this work, to be heard."""
    files = [r for r in note.get("files") or [] if not r["list"] and r["says"] != "删掉了"]
    known_ = [r for r in files if r.get("told")]
    out = [f"{r['name']}{' ' + _against(r['of']) if r.get('of') else ''}，{changed.spoken(r['told'], 3 if len(known_) == 1 else 2)}" for r in known_[:3]]
    out += [f"还有 {_some(r['name'] for r in known_[3:])}。"] if known_[3:] else []
    rest = [r for r in files if not r.get("told") and re.match("改过|命令改的", r["says"])]
    tables = [r for r in rest if Path(r["name"]).suffix.lower() in changed.SUFFIXES]
    if some := [r["name"] for r in tables if r.get("unkept")]:
        out.append(f"{_some(some)} {BEFORE}样子没有留下，说不出是哪几处。")
    if some := [r["name"] for r in tables if not r.get("unkept")]:  # too large, or too many of them
        out.append(f"{_some(some)} 没有逐格对比。")
    if some := [r["name"] for r in rest if Path(r["name"]).suffix.lower() not in changed.SUFFIXES]:
        out.append(f"{'另外' if out else ''}改了 {_some(some)}。")
    return "".join(out) or "没有改过的表格和文档。"


def spoken(note: dict[str, Any]) -> str:
    if not note:
        return NOTHING
    files, lists = [r for r in note["files"] if not r["list"]], [r["name"] for r in note["files"] if r["list"]]
    gone, files = [r["name"] for r in files if r["says"] == "删掉了"], [r for r in files if r["says"] != "删掉了"]
    code = [r["name"] for r in files if r["code"]]
    names = [r["name"] + next((f"，{x}" for x in r["says"].split("，") if x in ("是空的", "打不开", "不在了")), " " + r["told"]["says"].split("，")[0] if r.get("told") and not r["of"] else "")
             for r in files if not r["code"]] or code
    rest = [f"代码和脚本 {len(code)} 个"] * bool(code and names != code) + [f"另外 {note['more']} 个"] * bool(note["more"])
    out = ["，".join([f"{len(names)} 个文件：{'、'.join(names[:NAMED])}{' 等' if len(names) > NAMED else ''}", *rest]) + "。"] if files else []
    out += [f"删掉了 {_some(gone)}。"] if gone else []
    out += ["，".join(lists[:3]) + "。"] if lists else []
    for what, rows in ((f"没做成 {len(note['undone'])} 件", note["undone"]), (f"要核对 {len(note['check'])} 处", note["check"])):
        if rows:
            out.append(f"{what}：{'；'.join(x['text'] for x in rows[:3])}{'，等等' if len(rows) > 3 else ''}。")
    return "".join(out)
