"""The mechanical risk check behind 通透模式 (transparent mode): does a request delete something, or would it
overwrite a file that already exists? Those two are still asked out loud when the mode is on, and so is a command
that starts another Claude Code (it could message the user's other sessions with no gate); everything else whose
permission is "ask" goes through. It is code, not the model's say-so, and it errs toward asking.

Inputs: the permissions-table action, the spoken question and the shown detail, plus `facts` when the tool that
asked could state them (desktop: kind/keys/text/target; shell: command; Codex: file changes). With no facts
the texts themselves are scanned."""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Callable

DELETE = "delete"
OVERWRITE = "overwrite"

DELETE_WORDS_CJK = ("删除", "删掉", "移除", "清空", "废纸篓", "回收站", "卸载", "格式化")
DELETE_WORDS_EN = re.compile(r"\b(delete|remove|trash|discard|erase|uninstall|format)\b", re.I)
OVERWRITE_WORDS_CJK = ("替换", "覆盖")
OVERWRITE_WORDS_EN = re.compile(r"\b(replace|overwrite)\b", re.I)

SHELL_DELETE = re.compile(
    r"(?<![\w.-])(rm|rmdir|rd|del|erase|remove-item|ri|clear-content|format|diskpart)(?![\w.-])"
    r"|\bgit\s+clean\b|\bgit\s+reset\s+--hard\b|\bgit\s+push\b[^|&;\n]*?\s(-f|--force)(?![\w-])|\bgit\s+branch\s+-D\b"
    r"|\bgit\s+stash\s+(?:drop|clear)\b"
    r"|\b(drop|truncate)\s+(table|database|schema|index|view)\b|\bdelete\s+from\b", re.I)
# uncommitted work replaced by what git has
GIT_DISCARD = re.compile(r"\bgit\s+(?:-\S+\s+\S+\s+)*(?:checkout\s+(?:[^|&;\n]*\s)?(?:--\s|-f\b|--force\b|\.(?=\s|$))|switch\s+[^|&;\n]*(?:-f\b|"
                         r"--force\b|--discard-changes\b)|restore\s+(?!(?:--staged|-S)\s+(?![^|&;\n]*(?:--worktree|-W\b))))")
PATH_TOKEN = re.compile(r"\"([^\"]+)\"|'([^']+)'|(\S+)")
PATH_LIKE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)")
# A plain Save As dialog: saving there overwrites nothing by itself (Windows asks before replacing a file), so it
# passes; only a bare name typed into it that exists in its folder counts. Matched on the window title.
SAVE_DIALOG = re.compile(r"另存为|保存为|save\s+as", re.I)
# Windows' "replace it?" confirmation: typing, keys and clicks there (other than cancelling) do overwrite.
REPLACE_DIALOG = re.compile(r"确认另存为|替换或跳过|文件替换|已存在|confirm\s+save|replace\s+or\s+skip|file\s+replace|"
                            r"already\s+exists", re.I)
CANCEL_WORDS = re.compile(r"否|取消|不要|跳过|\b(no|cancel|skip)\b", re.I)
OVERWRITES = "会覆盖已有文件"
# A second Claude Code started by a command has none of voice-claude's gates: its SendMessage reaches the user's
# other sessions unasked. A command that starts one is asked like sending to another session, in 通透模式 too.
CLAUDE = "claude"
# The broad rule (the user's choice): the word claude on its own anywhere in a command line, or in text typed as a
# command, is asked like a message to another session. No shell parsing: a commit message or a search that mentions
# Claude may be asked too, and that is accepted. Not counted: a folder (claude\ or claude/), part of a longer name
# (voice-claude, claude-notes, .claude, claude.json, claude_tools, claude.ai). Also seen through: an encoded
# PowerShell command (decoded; one that does not decode is asked), and ^ / backtick / quote escapes (c^laude).
_CLAUDE_WORD = re.compile(r"(?<![\w.\-])claude(?:\.exe|\.cmd|\.ps1|\.bat|\.lnk)?\.*(?![\w\\/.\-])"  # the program on its own (@claude,
                          # claude. too: cmd drops trailing dots)
                          r"|(?<![\w.\-])claude[\\/]versions[\\/]\d"  # its versioned binary
                          r"|@anthropic-ai[\\/]claude-(?:code|agent-sdk)(?![\w.\-])"  # the npm packages
                          r"|\bclaude_(?:agent|code)_sdk\b", re.I)  # the Python SDKs
# a flag and its value; PowerShell takes -, /, and the en / em dashes and the horizontal bar for its flags
_DASHES = "-/\u2013\u2014\u2015"
_ENCODED_FLAG = re.compile(rf"(?:^|\s)([{_DASHES}][a-z]+)(?=(?:\s+|[:=])[\"']?([^\s\"'{_DASHES}][^\s\"']*))", re.I)
# Typed into something that is not a terminal or a launch box: only text that is itself an invocation, or a command
# line that starts with a launcher
TYPED_CLAUDE = re.compile(r"^\s*[\"']?(?:[^\s\"']*[\\/])?claude(?:(?:\.exe|\.cmd|\.ps1)[\"']?(?=$|\s)|[\"']?(?=\s+(?:--?\w|[\"'])|\s*$))", re.I)
TERMINAL = re.compile(r"powershell|pwsh|cmd\.exe|命令提示符|command prompt|terminal|终端|命令行|bash|wsl|ubuntu|mingw|msys|cygwin|"
                      r"visual studio code|vs code|cursor|pycharm|intellij|webstorm|windsurf|alacritty|wezterm|conemu|cmder|tabby"
                      r"|^[\w.-]+@[\w.-]+:", re.I)  # a shell prompt as the title: alex@PC: ~/proj
# boxes that run what is typed into them: Win+R's Run box (弹出的窗口 is what desktop.py calls a window a shortcut
# is about to bring up), the Explorer address bar, Start search
LAUNCH_BOX = re.compile(r"^(?:运行|run)$|弹出的窗口|文件资源管理器|file explorer|^(?:搜索|search)$", re.I)
TERMINAL_IMAGES = {"windowsterminal.exe", "windowsterminalpreview.exe", "openconsole.exe", "conhost.exe", "cmd.exe",
                   "powershell.exe", "pwsh.exe", "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "wezterm.exe", "wsl.exe",
                   "wslhost.exe", "bash.exe", "ubuntu.exe", "hyper.exe", "tabby.exe", "conemu.exe", "conemu64.exe",
                   "cmder.exe"}
# editors with a terminal inside (what is typed may be a command; Claude Code may run in them)
EDITOR_IMAGES = {"code.exe", "code - insiders.exe", "cursor.exe", "windsurf.exe", "vscodium.exe", "pycharm.exe"}
_JETBRAINS = re.compile(r"^(?:idea|pycharm|webstorm|phpstorm|clion|goland|rider|rubymine|datagrip|studio)64\.exe$", re.I)


def hosts_commands(image: str) -> bool:
    """A terminal, or an editor with one: what is typed there may run as a command, and Claude Code may run inside."""
    image = (image or "").lower()
    return image in TERMINAL_IMAGES or image in EDITOR_IMAGES or bool(_JETBRAINS.match(image))
LAUNCH_IMAGES = {"explorer.exe", "searchhost.exe", "searchapp.exe", "searchui.exe", "startmenuexperiencehost.exe"}
_LAUNCHERS = {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "wsl", "wt", "start", "start-process", "saps", "npx",
              "bunx", "pnpx", "node", "python", "py", "call", "conhost", "runas", "mintty", "alacritty", "xterm", "wezterm"}
STARTS_CLAUDE_WHY = "会另开一个 Claude，它给别的会话发消息不会再问你"
# Anything typed, pressed or clicked in a window where a Claude session runs reaches that session: a message to it.
SEND = "send"
SENDS_WHY = "这是另一个 Claude 会话的窗口，在里面打字、按键或点击都会交给它"


def _unescaped(command: str) -> str:
    """The line with what shells drop before they run a word: quotes ("c"laude, "cl"'a'"ude"), cmd's ^ and PowerShell's
    backtick escapes, and bash's backslash between letters (cl\\aude)."""
    t = re.sub(r"[\"'^`]", "", command)
    return re.sub(r"(?<=\w)\\(?=\w)", "", t)


def _decoded(command: str) -> list[str] | None:
    """What a PowerShell -EncodedCommand (-e, -ec, -en...) in the line says; None when one does not decode."""
    if not re.search(r"\b(?:powershell|pwsh)\b", command, re.I):
        return []
    out = []
    for m in _ENCODED_FLAG.finditer(command):
        flag, data = "-" + m.group(1)[1:].lower(), m.group(2)
        if flag in ("-e", "-ec") or (len(flag) >= 3 and "-encodedcommand".startswith(flag)):
            try:
                out.append(base64.b64decode(data + "=" * (-len(data) % 4), validate=True).decode("utf-16-le"))
            except ValueError:
                return None
    return out


def starts_claude(command: str, depth: int = 0) -> bool:
    """Could this command line start Claude Code (a second one, with none of voice-claude's gates)?"""
    cmd = command.decode("utf-8", "replace") if isinstance(command, (bytes, bytearray)) else str(command or "")
    if _CLAUDE_WORD.search(cmd) or _CLAUDE_WORD.search(_unescaped(cmd)):
        return True
    decoded = _decoded(cmd)
    if decoded is None:
        return True  # an encoded command that cannot be read: asked
    return depth < 4 and any(starts_claude(d, depth + 1) for d in decoded)


def _first_program(text: str) -> str:
    first = (text.strip().split() or [""])[0].strip("\"'")
    return re.sub(r"\.(?:exe|cmd|bat|ps1|com)$", "", re.split(r"[\\/]", first)[-1].lower())


def types_claude(text: str, window: str = "", program: str = "") -> bool:
    """Typing this would start Claude Code: a command line typed into a terminal, a launch box (Run, Explorer's address
    bar, Start search) or an editor that has a terminal; elsewhere the bare invocation, or a launcher's command line."""
    text, image, title = text or "", (program or "").lower(), (window or "").strip()
    if hosts_commands(image) or image in LAUNCH_IMAGES or TERMINAL.search(title) or LAUNCH_BOX.search(title):
        return starts_claude(text)
    if _first_program(text) in _LAUNCHERS:
        return starts_claude(text)
    return bool(TYPED_CLAUDE.match(text))


def _words_delete(text: str) -> bool:
    return any(w in text for w in DELETE_WORDS_CJK) or bool(DELETE_WORDS_EN.search(text))


def _words_overwrite(text: str) -> bool:
    return any(w in text for w in OVERWRITE_WORDS_CJK) or bool(OVERWRITE_WORDS_EN.search(text))


def _tokens(command: str) -> list[str]:
    return [a or b or c for a, b, c in PATH_TOKEN.findall(command)]


def _clean(token: str) -> str:
    return token.strip().strip("\"'").rstrip(";,)")


# words that are only looked for or written down: what a search looks for, a commit's message
_ONLY_WORDS = re.compile(r"((?:(?<![\w-])-[ci]?(?:not)?(?:match|like|replace|split)|(?<![\w-])-pattern|"
                         r"(?<![\w.\\/-])(?:select-string|sls|findstr|e?grep|rg|git\s+grep|git\s+commit)(?:\s+[-/][^\s\"'|;&(){}]+)*)\s+)"
                         r"(\"[^\"\n]*\"|'[^'\n]*')", re.I)


def _without_words(command: str) -> str:
    """The line without them, so that searching for "rm -rf" is not taken for doing it. They stay when a shell could still
    run something in them: $( ) and backticks, quotes PowerShell takes for the end, and what cmd sees in '…' (no quotes to it)."""
    def blank(m: re.Match) -> str:
        words = m.group(2)
        runs = re.search(r"[\u2018-\u201f]", words) or "--pre" in m.group(1) or (
            re.search(r"\$\(|`", words) if words[0] == '"' else re.search(r"[&>]|\|.*\s|\s.*\|", words))
        return m.group(0) if runs else m.group(1) + "''"
    return _ONLY_WORDS.sub(blank, command)


# ---------- which files a command line writes to ----------

_QUOTED = r"\"[^\"\n]*\"|'[^'\n]*'"
_REDIRECT = re.compile(rf"(?<![>&=\-\d])[1*]?>(>?)(?![>&])\s*({_QUOTED}|[^\s;|&)]+)")
_OUT_VERB = re.compile(r"(?<![\w.\-\\/:])(set-content|add-content|out-file|tee-object|tee|export-csv|export-clixml|new-item|ni)(?![\w.(-])([^;|\n]*)", re.I)
_COPY_VERB = re.compile(r"(?<![\w.\-\\/:])(cp|copy|copy-item|cpi|mv|move|move-item|xcopy|robocopy|ren|rename-item)(?![\w.(-])([^;|&\n]*)", re.I)
_DOWNLOAD_TO = re.compile(rf"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|;\n]*?\s(?:-o|--output|--output-document|-outf\w*)[\s=]+({_QUOTED}|\S+)", re.I)
_ARG = rf"(?:[rbuf]{{0,2}}(?:{_QUOTED})|[^,()\"']*(?:\([^()]*\)[^,()\"']*)*)"
# the calls programs write files with: the file is the first argument, the second one, or not named in the call
_WRITES_FIRST = re.compile(rf"(?:\bfile\]::(?:writeall\w+|create(?:text)?|openwrite)|\bstreamwriter\]::new|\b(?:writefile|createwritestream)(?:sync)?|"
                           rf"\.(?:to_(?:csv|excel|json|parquet|pickle|html)|savefig|save(?:as\w*)?))\(\s*({_ARG})", re.I)
_OPENS_TO_WRITE = re.compile(rf"\bopen\(\s*({_ARG})\s*,\s*(?:mode\s*=\s*)?[\"'][^\"'\n]*[w+][^\"'\n]*[\"']", re.I)
_WRITES_SECOND = re.compile(rf"(?:\bfile\]::(?:copy|move|replace)|\bos\.(?:replace|rename)|\bshutil\.(?:copy\w*|move)|\b(?:copyfile|fs\.rename)(?:sync)?)"
                            rf"\(\s*{_ARG}\s*,\s*({_ARG})", re.I)
_WRITES_SOMEWHERE = re.compile(r"\bpath\(\s*(\"[^\"\n]*\"|'[^'\n]*')\s*\)\.write_(?:text|bytes)\(|()\.write_(?:text|bytes)\(|()\.open\(\s*[\"'][^\"'\n]*[w+]|"
                               r"()\$\w+\.save\(\s*\)|()\bstreamwriter\s*\(|()(?<![\w.-])(?:sed|perl)(?:\.exe)?\s(?:[^|;\n]*\s)?-\w*i(?![\w-])", re.I)
_APPENDS = re.compile(rf"(?:\bfile\]::append\w+|\bappendfile(?:sync)?)\(\s*({_ARG})|\bopen\(\s*({_ARG})\s*,\s*(?:mode\s*=\s*)?[\"']a", re.I)
_SWITCHES = {"-nonewline", "-force", "-append", "-passthru", "-noclobber", "-notypeinformation", "-recurse", "-whatif", "-confirm", "-verbose"}
_ASSIGNED = re.compile(rf"\$(\w+)\s*=\s*({_QUOTED})\s*(?=[;\n]|$)")
_CHANGES_FOLDER = re.compile(r"(?:^|[;&|(\n]\s*)(?:cd|chdir|sl|pushd|set-location|push-location)(?![\w.-])", re.I)
_NOWHERE = {"nul", "$null", "/dev/null", "con", ""}


def _filled_in(command: str) -> str:
    """The command with $p written out where the line itself says what $p is."""
    known = {m.group(1).lower(): m.group(2)[1:-1] for m in _ASSIGNED.finditer(command)}
    known = {k: v for k, v in known.items() if "$" not in v}

    def value(m: re.Match) -> str:
        v = known.get(m.group(1).lower())
        if v is None or re.match(r"\s*=(?!=)", command[m.end():]):
            return m.group(0)
        alone = command[m.start() - 1:m.start()] in ("", " ", "\t", "\n", "(", ",", "=", "{") and command[m.end():m.end() + 1] in ("", " ", "\t", "\n", ")", ",", ";", "|", "}")
        return f"'{v}'" if alone else v
    return re.sub(r"\$(\w+)", value, command) if known else command


def _parts(args: str) -> tuple[dict[str, str], list[str]]:
    """({flag: its value}, the arguments that stand alone) of one program or cmdlet."""
    named, alone, flag = {}, [], ""
    for a, b, c in PATH_TOKEN.findall(args):
        tok = a or b or _clean(c)
        if c and re.match(r"-[a-z][\w-]*:?$|/[a-z?]{1,5}(?::\S*)?$", tok, re.I):
            flag = tok.lower().rstrip(":")
            named[flag] = ""
            if flag in _SWITCHES or flag[0] == "/" or len(flag) <= 3:  # -r, -rf, /y
                flag = ""
        elif flag:
            named[flag], flag = tok, ""
        elif tok:
            alone.append(tok)
    return named, alone


def writes_to(command: str, appends: bool = False) -> list[tuple[str, list[str] | None]]:
    """[(the file it writes to as the command names it, "" when it does not say, what is copied there or None)].
    appends: also what is only added to."""
    cmd = _filled_in(command)
    out: list[tuple[str, list[str] | None]] = []

    def literal(arg: str | None) -> str:
        m = re.fullmatch(rf"[rbuf]{{0,2}}({_QUOTED})", (arg or "").strip(), re.I)
        return m.group(1)[1:-1] if m and "{" not in m.group(1) else ""
    for m in _REDIRECT.finditer(cmd):
        name = _clean(m.group(2))
        if (appends or not m.group(1)) and name.lower() not in _NOWHERE:
            out.append((name, None))
    for m in _OUT_VERB.finditer(cmd):
        verb, (named, alone) = m.group(1).lower(), _parts(m.group(2))
        if verb in ("new-item", "ni") and ("-force" not in named or named.get("-itemtype", "").lower().startswith("d")):
            continue  # a folder, or a file that must not be there yet
        if "-noclobber" in named or not appends and (verb == "add-content" or "-append" in named or "-a" in named):
            continue
        name = next((v for k, v in named.items() if v and k.startswith(("-lit", "-path", "-file"))), alone[0] if alone else "")
        out.append((os.path.join(name, named["-name"]) if named.get("-name") else name, None))
    for m in _COPY_VERB.finditer(cmd):
        verb, (named, alone) = m.group(1).lower(), _parts(m.group(2))
        what = [v for k, v in named.items() if v and k.startswith(("-lit", "-path"))]
        to = next((v for k, v in named.items() if v and k.startswith(("-dest", "-newn"))), "")
        if not to and len(what) + len(alone) > 1:
            to = alone.pop(1 if verb == "robocopy" else -1) if alone else ""
        out.append((to, what + alone))
    out += [(_clean(m.group(1)), None) for m in _DOWNLOAD_TO.finditer(cmd)]
    code = cmd.replace('\\"', '"').replace('`"', '"')
    out += [(literal(m.group(1)), None) for rx in (_WRITES_FIRST, _OPENS_TO_WRITE, _WRITES_SECOND) for m in rx.finditer(code)
            if m.group(1).strip() or rx is not _WRITES_FIRST]
    out += [(literal(m.group(1)), None) for m in _WRITES_SOMEWHERE.finditer(code)]
    if appends:
        out += [(literal(m.group(1) or m.group(2)), None) for m in _APPENDS.finditer(code)]
    return out


def at(name: str, cwd: str = "") -> str | None:
    """The path a name in a command means; None when that cannot be known from here."""
    name = re.sub(r"\$env:(\w+)", lambda m: os.environ.get(m.group(1), m.group(0)), name, flags=re.I)
    name = os.path.expanduser(os.path.expandvars(re.sub(r"^\$home\b", "~", name, flags=re.I)))
    if not name or re.search(r"[$%*?`]", name):
        return None
    if PATH_LIKE.match(name):
        return name
    return os.path.join(cwd, name) if cwd else None


def _named(command: str, cwd: str) -> list[str]:
    cmd = _filled_in(command)
    words = [w[1:-1] for w in re.findall(r"'[^'\n]+'", cmd) + re.findall(r'"[^"\n]+"', cmd)] + re.findall(r"[^\s\"'(),;|=<>&]+", cmd)
    return list(dict.fromkeys(os.path.normpath(p) for p in (at(w, cwd) for w in dict.fromkeys(words) if len(w) < 260 and "\0" not in w) if p))


def named_files(command: str, cwd: str = "") -> list[str]:
    """The files that are there and that this command names, whatever it does with them."""
    return [p for p in _named(command, cwd) if os.path.isfile(p)]


def changed_paths(command: str, cwd: str = "") -> list[str]:
    """What this command writes, adds to or deletes, as far as it says which."""
    out = [at(name, cwd) for name, _ in writes_to(command, appends=True)]
    if SHELL_DELETE.search(command):
        out += [p for p in _named(command, cwd) if os.path.exists(p)]
    return [os.path.normpath(p) for p in out if p]


def _overwrites(command: str, exists: Callable[[str], bool], cwd: str) -> str:
    """Why writing here is asked about: it replaces a file that is there, or it cannot be told from here. "" = it does not."""
    folder = "" if _CHANGES_FOLDER.search(command) else cwd
    unsure = ""
    for name, copied in writes_to(command):
        where = at(name, folder)
        if where is None:
            plain = PATH_LIKE.match(name) or "." in name or "/" in name or "\\" in name
            if copied is not None or plain or not name or "$" in name:
                unsure = unsure or "可能覆盖已有文件" + (f" {name}" if name and "$" not in name else "")
        elif exists(where):
            if copied is None or not os.path.isdir(where):
                return f"会覆盖已有文件 {name}"
            inside = [None if re.search(r"[*?$]", c) else os.path.join(where, os.path.basename(c.rstrip("\\/"))) for c in copied]  # into a folder
            hit = next((p for p in inside if p and exists(p)), "")
            if hit:
                return f"会覆盖已有文件 {hit}"
            if None in inside or re.search(r"\b(?:xcopy|robocopy)\b", command, re.I):
                unsure = unsure or f"可能覆盖已有文件 {name}"
    return unsure


def shell(command: str, exists: Callable[[str], bool] | None = None, cwd: str = "") -> tuple[str | None, str]:
    """A shell / PowerShell command: delete verbs, or writing onto a file that already exists. cwd: where it runs, for
    the names in it that are relative; without it those are asked about."""
    exists = exists or os.path.exists  # looked up per call, so a test can patch os.path.exists
    cmd = command or ""
    if starts_claude(cmd):
        return CLAUDE, STARTS_CLAUDE_WHY
    cmd = _without_words(cmd)
    if SHELL_DELETE.search(cmd):
        return DELETE, "删除"
    if GIT_DISCARD.search(cmd):
        return OVERWRITE, "会丢掉没提交的改动"
    why = _overwrites(cmd, exists, cwd)
    return (OVERWRITE, why) if why else (None, "")


# ---------- what a command does beyond deleting and overwriting: asked before a line runs it (engine_native, ok-use) ----------

_DANGERS: tuple[tuple[str, re.Pattern], ...] = (
    ("删除", re.compile(r"\b(?:shutil\.rmtree|os\.(?:remove|unlink|rmdir|removedirs)|fs\.(?:rm|unlink|rmdir)(?:Sync)?)\b|\.unlink\(|"
                      r"\]::Delete\b|\.Delete\(|(?<![\w-])-delete(?![\w-])|clear-recyclebin|(?<![\w.-])(?:shred|sdelete|cipher)(?![\w.-])", re.I)),
    ("结束程序", re.compile(r"(?<![\w.-])(?:taskkill|stop-process|spps|pkill|killall|stop-service|spsv)(?:\.exe)?(?![\w.-])|"
                        r"(?:^|[;&|(]\s*)kill\s|\bwmic\b[^|;\n]*\b(?:delete|terminate)\b", re.I)),
    ("关机或重启", re.compile(r"(?<![\w.-])(?:shutdown|restart-computer|stop-computer|logoff)(?:\.exe)?(?![\w.-])", re.I)),
    ("改系统设置", re.compile(
        r"(?<![\w.-])(?:reg(?:\.exe)?\s+(?:add|delete|import|copy|restore|load)|regedit|schtasks(?:\.exe)?\s[^|;\n]*/(?:create|delete|change)|"
        r"(?:un)?register-scheduledtask|sc(?:\.exe)?\s+(?:config|create|delete|stop|start)|(?:new|set)-service|"
        r"net1?(?:\.exe)?\s+(?:user|localgroup|stop|start|share|use)|netsh|icacls|takeown|cacls|attrib|bcdedit|vssadmin|setx|"
        r"set-executionpolicy|(?:set|add)-mppreference|disable-\w+|dism|diskpart|mountvol|fsutil)(?![\w-])|"
        r"\b(?:set|new|remove|rename)-item(?:property)?\b[^|;\n]*\b(?:hklm|hkcu|hkcr|hku|registry)[:\\]|"
        r"\[(?:system\.)?environment\]::setenvironmentvariable", re.I)),
    ("用管理员权限", re.compile(r"\brunas\b|(?<![\w.-])(?:sudo|gsudo)(?![\w.-])", re.I)),
    ("运行网上下载的或加密的代码", re.compile(
        r"(?<![\w.-])(?:iex|invoke-expression|mshta|regsvr32|rundll32|certutil|bitsadmin)(?:\.exe)?(?![\w.-])|"
        r"\|\s*(?:ba|z|da)?sh\b|\|\s*(?:powershell|pwsh|python|node|cmd)\b|\bdownload(?:string|file)\b|"
        r"(?:^|\s)[-/]e(?:c|nc|ncodedcommand)?\s+[A-Za-z0-9+/=]{24,}", re.I)),
    ("安装或卸载程序", re.compile(
        r"(?<![\w.-])(?:msiexec|winget\s+(?:install|uninstall|upgrade|import)|choco\s+(?:install|uninstall|upgrade)|"
        r"scoop\s+(?:install|uninstall)|(?:add|remove)-appxpackage|install-module|install-package)(?![\w-])", re.I)),
    ("把东西发到网上", re.compile(
        r"\bgit\s+(?:-\S+\s+\S+\s+)*push\b|(?<![\w.\\/-])(?:scp|sftp|ftp|ssh|rclone|twine)(?:\.exe)?\s|"
        r"\b(?:npm|yarn|pnpm|cargo)\s+publish\b|\bgh\s+(?:pr|issue|release|repo|gist|api|workflow|secret)\b|send-mailmessage|"
        r"\b(?:curl|wget)(?:\.exe)?\b[^|;\n]*(?:\s-(?:d|F|T)\b|\s--(?:data|form|upload-file|post)|\s-X\s*(?:post|put|patch|delete))|"
        r"\b(?:iwr|irm|invoke-webrequest|invoke-restmethod)\b[^|;\n]*-(?:method\s+[\"']?(?:post|put|patch|delete)|body|infile)", re.I)),
    ("打开程序或窗口", re.compile(
        r"(?:^|[;&|(]\s*|\bcmd(?:\.exe)?\s+/[ck]\s+[\"']?)(?:start|start-process|saps|invoke-item|ii|explorer|notepad)(?:\.exe)?(?![\w.-])", re.I)),
)


def shell_dangers(command: str, exists: Callable[[str], bool] | None = None, cwd: str = "") -> str:
    """In a few words, why this command is asked about before it runs ("" = an everyday one): it deletes, overwrites,
    ends programs, changes the system, sends something out, runs downloaded code. Errs toward asking; what a script
    file does cannot be seen from here."""
    kind, why = shell(command or "", exists, cwd)
    if kind:
        return why
    cmd = _without_words(command or "")
    plain = _unescaped(cmd)
    if SHELL_DELETE.search(plain):
        return "删除"
    for text in (cmd, plain, *(_decoded(cmd) or [])):
        if text is not cmd and text is not plain and shell(text, exists, cwd)[0]:
            return shell(text, exists, cwd)[1]
        for label, rx in _DANGERS:
            if rx.search(text):
                return label
    return ""


# Programs that run whatever they are given, and files that are programs themselves: starting one with something to run
# is running a command.
SHELL_HOSTS = {"cmd", "powershell", "pwsh", "wsl", "bash", "sh", "wt", "conhost", "wscript", "cscript", "mshta", "rundll32",
               "regsvr32", "python", "pythonw", "py", "node", "msiexec", "reg", "regedit", "schtasks", "sc", "net", "certutil",
               "wmic", "installutil", "msbuild", "java", "javaw", "perl", "ruby", "deno", "bun", "npx", "uvx", "forfiles"}
SCRIPT_FILES = {".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msix", ".appx", ".reg",
                ".scr", ".com", ".pif", ".cpl", ".jar", ".py", ".pyw", ".inf"}


def launch_dangers(target: str, arguments: str = "") -> str:
    """Why starting this is asked about first; "" for an app, a document, a folder or a web page."""
    target, arguments = (target or "").strip().strip('"'), (arguments or "").strip()
    line = f"{target} {arguments}".strip()
    if re.match(r"^(?:https?|ms-settings|mailto):", target, re.I):
        return ""
    if starts_claude(line):
        return STARTS_CLAUDE_WHY
    # `target` may itself be a command line ("cmd /c dir"), as in the Run dialog
    program = _first_program(target)
    whole = os.path.exists(os.path.expandvars(target))
    rest = arguments or ("" if whole else " ".join(target.split()[1:]))
    if program in SHELL_HOSTS and rest:
        return shell_dangers(line) or "会运行命令"
    ext = os.path.splitext(target)[1].lower()
    if " " in ext:
        ext = os.path.splitext(target.split()[0])[1].lower()
    if ext in SCRIPT_FILES:
        return "会运行脚本或安装包"
    low = os.path.normcase(os.path.expandvars(target))
    if low.startswith("\\\\") or (ext == ".exe" and re.search(r"[\\/](?:downloads|temp|tmp)[\\/]", low)):
        return "会运行下载来的程序"
    why = shell_dangers(line)
    return "" if why == "打开程序或窗口" else why


MODIFIERS = {"ctrlleft": "ctrl", "ctrlright": "ctrl", "control": "ctrl", "shiftleft": "shift", "shiftright": "shift",
             "altleft": "alt", "altright": "alt", "option": "alt", "winleft": "win", "winright": "win", "command": "win",
             "del": "delete"}


def keys_of(facts: dict) -> list[str]:
    """The keys of a step with left / right modifier names folded ("ctrlleft+d" is Ctrl+D)."""
    return [MODIFIERS.get(str(k).lower(), str(k).lower()) for k in facts.get("keys") or []]


def in_replace_dialog(title: str) -> bool:
    return bool(REPLACE_DIALOG.search(title or ""))


def _typed_name_exists(facts: dict, text: str, exists: Callable[[str], bool]) -> str:
    """A bare file name typed into a Save As dialog whose folder the desktop tool could read: the name if that file
    is there already, else ''."""
    folder = str(facts.get("folder") or "")
    name = text.strip().strip('"')
    if not folder or not name or any(c in name for c in '\\/:\n') or not SAVE_DIALOG.search(str(facts.get("window") or "")):
        return ""
    return name if exists(os.path.join(folder, name)) else ""


def classify(action: str, question: str = "", detail: str = "", facts: dict | None = None,
             exists: Callable[[str], bool] | None = None) -> tuple[str | None, str]:
    """(DELETE | OVERWRITE | None, the reason to say first). Facts win; otherwise the texts are scanned."""
    exists = exists or os.path.exists
    facts = facts or {}
    kind = str(facts.get("kind") or "")
    if kind == "steps":  # several steps behind one question: the worst of them
        found = [r for r in (classify(action, "", "", f, exists) for f in facts.get("steps") or []) if r[0]]
        rank = (SEND, CLAUDE, DELETE, OVERWRITE)
        return min(found, key=lambda r: rank.index(r[0]), default=(None, ""))
    if kind in ("job_stop", "kill_process", "foreground"):  # nothing deleted or overwritten, whatever the words are
        return None, ""
    if kind == "update":  # applying replaces the program's own files (a backup is kept); staging touches nothing
        return (OVERWRITE, "会覆盖 voice-claude 的程序文件（留有备份）") if facts.get("mode") in ("apply", "now") else (None, "")
    if kind in ("type", "hotkey", "click") and facts.get("session"):
        return SEND, SENDS_WHY
    if kind == "hotkey":
        keys = keys_of(facts)
        if "delete" in keys or set(keys) == {"ctrl", "d"}:
            return DELETE, "删除"
        if in_replace_dialog(str(facts.get("window") or "")) and set(keys) not in (
                {"esc"}, {"tab"}, {"shift", "tab"}, {"n"}, {"alt", "n"}, {"left"}, {"right"}):
            return OVERWRITE, OVERWRITES
        return None, ""
    if kind == "type":
        text = str(facts.get("text") or "")
        if types_claude(text, str(facts.get("window") or ""), str(facts.get("program") or "")):
            return CLAUDE, f"{STARTS_CLAUDE_WHY}（输入的是启动 Claude 的命令）"
        if SHELL_DELETE.search(text):
            return DELETE, "删除（输入的是删除命令）"
        t = text.strip().strip('"')
        if PATH_LIKE.match(t) and "\n" not in t and exists(os.path.expanduser(t)) and not Path(os.path.expanduser(t)).is_dir():
            return OVERWRITE, f"{OVERWRITES} {Path(t).name}"
        if in_replace_dialog(str(facts.get("window") or "")):
            return OVERWRITE, OVERWRITES
        name = _typed_name_exists(facts, text, exists)
        if name:
            return OVERWRITE, f"{OVERWRITES} {name}"
        return None, ""
    if kind == "click":
        target = str(facts.get("target") or "")
        if _words_delete(target):
            return DELETE, "删除"
        if _words_overwrite(target):
            return OVERWRITE, OVERWRITES
        if in_replace_dialog(str(facts.get("window") or "")) and not CANCEL_WORDS.search(target):
            return OVERWRITE, OVERWRITES  # 是 / Yes / 替换 in "replace it?"
        return None, ""
    if kind == "open_app" and starts_claude(str(facts.get("command") or "")):
        return CLAUDE, STARTS_CLAUDE_WHY  # a name in [desktop.apps] whose command is Claude Code
    if kind in ("scroll", "screenshot", "open_app", "open_path"):
        if kind == "open_app" and _words_delete(str(facts.get("name") or "")):
            return DELETE, "删除"
        return None, ""
    if kind == "shell" or action in ("background_job", "codex_shell"):
        command = str(facts.get("command") or detail or question)
        return shell(command, exists, str(facts.get("cwd") or ""))
    if kind == "file_change" or action == "codex_edit":
        for c in facts.get("changes") or []:
            if str(c.get("kind") or "").lower() == "delete":
                return DELETE, "删除文件"
        for c in facts.get("changes") or []:
            k = str(c.get("kind") or "").lower()
            p = str(c.get("path") or "")
            if k in ("update", "move", "edit", "overwrite") or (k == "add" and p and exists(p)):
                return OVERWRITE, f"会覆盖已有文件 {Path(p).name or p}"
        if not facts.get("changes"):
            return OVERWRITE, "可能覆盖已有文件"  # a file change we know nothing about: ask
        return None, ""
    if kind == "permissions":
        return None, ""
    # no facts: the texts
    text = f"{question}\n{detail}"
    if _words_delete(text) or SHELL_DELETE.search(detail or ""):
        return DELETE, "删除"
    if _words_overwrite(text):
        return OVERWRITE, "可能覆盖已有文件"
    return None, ""


def classify_steps(actions: list[str], facts: list[dict] | None, detail: str,
                   exists: Callable[[str], bool] | None = None) -> list[tuple[int, str, str]]:
    """For a batch: every risky step as (index, kind, why). Steps without facts fall back to their detail line.
    Saving through a Save As dialog the batch itself opens is not asked: if the name exists, Windows asks "replace
    it?", and the desktop tool never lets a later step of the batch answer that prompt (it stops there)."""
    lines = (detail or "").split("\n")
    out = []
    for i, action in enumerate(actions):
        f = (facts or [])[i] if facts and i < len(facts) else None
        line = lines[i] if i < len(lines) else ""
        kind, why = classify(action, line, "", f, exists)
        if kind:
            out.append((i, kind, why))
    return out


def batch_reason(risky: list[tuple[int, str, str]]) -> str:
    """One short reason for a batch question, said once: "删除" / "会覆盖已有文件 test.txt" / "删除，并会覆盖已有文件"."""
    for kind, why in ((SEND, SENDS_WHY), (CLAUDE, STARTS_CLAUDE_WHY)):
        if any(k == kind for _, k, _ in risky):
            rest = [r for r in risky if r[1] != kind]
            return why + (f"，并{batch_reason(rest)}" if rest else "")
    kinds = {k for _, k, _ in risky}
    names = sorted({w[len(OVERWRITES):].strip() for _, k, w in risky if k == OVERWRITE and w.startswith(OVERWRITES + " ")})
    sure = any(k == OVERWRITE and w.startswith(OVERWRITES) for _, k, w in risky)
    over = (OVERWRITES if sure else "可能覆盖已有文件") + (f" {names[0]}" if len(names) == 1 else "")
    if DELETE in kinds and OVERWRITE in kinds:
        return f"删除，并{over}"
    return "删除" if DELETE in kinds else over
