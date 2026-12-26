"""The mechanical risk check behind 通透模式 (transparent mode): does a request delete something, or would it
overwrite a file that already exists? Those two are still asked out loud when the mode is on, and so is a command
that starts another Claude Code (it could message the user's other sessions with no gate), one that puts files on
another computer, and one that makes something run at every logon; everything else whose permission is "ask" goes
through. It is code, not the model's say-so, and it errs toward asking.

Inputs: the permissions-table action, the spoken question and the shown detail, plus `facts` when the tool that
asked could state them (desktop: kind/keys/text/target; shell: command; Codex: file changes). With no facts
the texts themselves are scanned."""
from __future__ import annotations

import base64
import contextlib
import fnmatch
import functools
import itertools
import os
import re
import tarfile
import zipfile
from pathlib import Path
from typing import Callable

from . import paths

DELETE = "delete"
OVERWRITE = "overwrite"
LISTS = ("move_files", "delete_files")  # kinds of facts that are a whole list of files: what the user says to it may be what is to be changed in it

DELETE_WORDS_CJK = ("删除", "删掉", "移除", "清空", "废纸篓", "回收站", "卸载", "格式化")
DELETE_WORDS_EN = re.compile(r"\b(delete|remove|trash|discard|erase|uninstall|format)\b", re.I)
OVERWRITE_WORDS_CJK = ("替换", "覆盖")
OVERWRITE_WORDS_EN = re.compile(r"\b(replace|overwrite)\b", re.I)

SHELL_DELETE = re.compile(
    r"(?<![\w.-])(?:rm|rmdir|rd|del|erase|remove-item|ri|clear-content|clc|diskpart|format-volume|clear-disk|initialize-disk|remove-partition)(?![\w.-])"
    r"|(?<![\w.-])format(?:\.com)?\s+[\"']?[a-z]:(?![\\/]?\w)"
    r"|\b(?:drop|truncate)\s+(?:table|database|schema|index|view)\b|\bdelete\s+from\b", re.I)
PATH_TOKEN = re.compile(r"\"((?:[^\"$]|\$(?!\()|\$\((?:[^()\"']|\"[^\"]*\"|'[^']*'|\([^()]*\))*\))+|[^\"]+)\"|'([^']+)'|(\S+)")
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
AUTOSTART = "autostart"
AUTOSTART_WHY = "以后每次开机都会自动运行"
OUTSIDE = "outside"  # a tool of the user's own that sends, posts, pays: whatever comes of it is not on this computer
AWAY = "away"
AWAY_WHY = "会放到别的电脑上"
CONNECTS_WHY = "会连到别的电脑上"  # to look, to fetch, to run something there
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


def _runs_typed(window: str, program: str) -> bool:
    """Is what is typed there a command? A terminal, a launch box (Run, the address bar, Start search), an editor with one."""
    title, image = (window or "").strip(), (program or "").lower()
    return hosts_commands(image) or image in LAUNCH_IMAGES or bool(TERMINAL.search(title) or LAUNCH_BOX.search(title))


def types_claude(text: str, window: str = "", program: str = "") -> bool:
    """Typing this would start Claude Code: a command line typed into a terminal, a launch box (Run, Explorer's address
    bar, Start search) or an editor that has a terminal; elsewhere the bare invocation, or a launcher's command line."""
    text = text or ""
    if _runs_typed(window, program) or _first_program(text) in _LAUNCHERS:
        return starts_claude(text)
    return bool(TYPED_CLAUDE.match(text))


def _words_delete(text: str) -> bool:
    return any(w in text for w in DELETE_WORDS_CJK) or bool(DELETE_WORDS_EN.search(text))


def _words_overwrite(text: str) -> bool:
    return any(w in text for w in OVERWRITE_WORDS_CJK) or bool(OVERWRITE_WORDS_EN.search(text))


def _tokens(command: str) -> list[str]:
    return [a or b or c for a, b, c in PATH_TOKEN.findall(command)]


def _clean(token: str) -> str:
    """A word of a line without its quotes, and without what closes the step it stands in: (copy a b), { copy a b }, "(copy a b)" """
    word, opened = token.strip(), {")": "(", "}": "{"}
    if not re.fullmatch(_QUOTED, word):
        while word[-1:] in (";", ",") or word[-1:] in opened and word.count(word[-1]) > word.count(opened[word[-1]]) \
                or word[-1:] in ("\"", "'") and word.count(word[-1]) % 2:
            word = word[:-1]
    return word.strip("\"'")


# ---------- a command line: words that are only looked for or written down ----------

# "a_$(Get-Date -f "yyyy").txt" is one word
_QUOTED = r"(?>\"(?:[^\"\n$]|\$(?!\()|\$\((?:[^()\"'\n]|\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\))*\))*\"|\"[^\"\n]*\"|'[^'\n]*')"
_REST = rf"((?:{_QUOTED}|[^;|&\n\"'])*)"  # the rest of one step of the line; separators inside quotes belong to it
_OPERATOR_WORDS = re.compile(rf"((?<![\w-])-[ci]?(?:not)?(?:match|like|replace|split)\s+)({_QUOTED})(\s*,\s*(?:{_QUOTED}))?", re.I)
_PATTERN_WORDS = re.compile(rf"((?:(?<![\w-])-pattern|--grep)[\s=]+)({_QUOTED}|[\w.*+?-]+(?=\s|$))", re.I)
# a commit's message may go over several lines
_MESSAGE = re.compile(r"(\bgit\b[^;|&\n]*?\bcommit\b[^;|&\n]*?\s(?:-[a-z]*m|--message)[\s=]*)"
                      r"(@'\r?\n.*?\n'@|@\"\r?\n.*?\n\"@|\"(?!_*\")[^\"]*\"|'(?!_*')[^']*')", re.I | re.S)
_ABOUT = re.compile(rf"(?<![\w.\\/-])(select-string|sls|findstr|[ef]?grep|rg|git(?:\s+-C\s+(?:{_QUOTED}|[^\s\"']+))?\s+(?:grep|commit|log|tag|stash)|"
                    rf"get-help|help|man|get-command|gcm|get-alias|gal|which|where(?:\.exe)?)(?=\s){_REST}", re.I)
_FIRST_WORD = re.compile(r"^((?:\s+(?:--?[\w-]+(?:=\S+)?|/[a-z]+(?::\S+)?))*\s+)([\w.*+?^\\-]+)(?=\s|$)", re.I)
# what lives in this shell only: Remove-Item Env:FOO
_SHELL_ONLY = re.compile(r"(?<![\w.-])(?:remove-item|ri|rm|del|clear-item|set-item)\s+(?:-\w+\s+)*[\"']?(?:env|function|variable|alias):[^;|&\n]*", re.I)


_CODEC = re.compile(rf"(?<![\w.-])ffmpeg(?:\.exe)?(?=\s){_REST}", re.I)  # -c copy is no copying of files


def _blanks(m: re.Match) -> str:
    """As many blanks, so that a place in the line stays the same place."""
    return " " * len(m.group(0))


def _blank(words: str) -> str:
    """As long as before, so that a place in the line stays the same place."""
    return words[0] + "_" * (len(words) - 2) + words[-1] if len(words) > 1 and words[0] in "\"'@" else "_" * len(words)


def _only_words(words: str) -> bool:
    """Nothing in these quotes is run: no $( ) or backtick, no quotes PowerShell takes for the end, and nothing cmd would
    see in '…' (they are no quotes to it)."""
    if re.search(r"[\u2018-\u201f]", words):
        return False
    return not (re.search(r"\$\(|`", words) if words.startswith(('"', '@"')) else re.search(r"[&>]|\|.*\s|\s.*\|", words) if words[0] == "'" else None)


# up to the end of the line, when no shell would see an end of the step in it: in cmd a # is a word like others
_REMARK = re.compile(rf"({_QUOTED})|(?<![^\s;&|(){{}}])#[^;&|<>$`\"'\u2018-\u201f\n]*(?=\n|$)")


def _without_words(command: str) -> str:
    """The line without the words it only looks for, reads about or writes into a commit: searching for "rm -rf" is not
    doing it."""
    def quoted(m: re.Match) -> str:
        return _blank(m.group(0)) if _only_words(m.group(0)) else m.group(0)

    def operator(m: re.Match) -> str:
        return m.group(1) + (re.sub(_QUOTED, quoted, m.group(0)[len(m.group(1)):]))

    def pattern(m: re.Match) -> str:
        return m.group(1) + (_blank(m.group(2)) if m.group(2)[0] not in "\"'" or _only_words(m.group(2)) else m.group(2))

    def about(m: re.Match) -> str:
        head, rest = m.group(0)[:m.start(2) - m.start()], m.group(2)
        cut = next((t.start() for t in _LEADS_OUT.finditer(rest) if t.group(1) is None), len(rest))  # > log.txt is no word of it
        rest, file = rest[:cut], rest[cut:]
        if re.search(r"--pre\b|--open-files-in-pager|(?<!\S)-O", rest) or re.search(r"\$\(|`", re.sub(_QUOTED, "", rest)):
            return m.group(0)  # it runs a program
        rest = re.sub(_QUOTED, quoted, rest)
        if not re.search(r"[{($`%]", rest):
            if m.group(1).lower().startswith("git"):
                pass  # only what is in quotes
            elif re.match(r"(?:get-|help|man|gcm|gal|which|where)", m.group(1), re.I):
                if re.search(r"(?:^|[;&|({\n\"'])\s*$", command[:m.start()]):  # the program, not a word: wmic process where …
                    rest = re.sub(r"[\w.*+?-]+", lambda w: "_" * len(w.group(0)), rest)
            else:
                rest = _FIRST_WORD.sub(lambda w: w.group(1) + "_" * len(w.group(2)), rest, count=1)
        return head + rest + file
    command = _REMARK.sub(lambda m: m.group(1) or _blanks(m), command)
    for _ in range(8):  # one -m after the other
        m = _MESSAGE.search(command)
        if not m or not _only_words(m.group(2)):
            break
        command = command[:m.start(2)] + _blank(m.group(2)).replace("@", "_") + command[m.end(2):]
    command = _SHELL_ONLY.sub(lambda m: "_" * len(m.group(0)), command)
    command = _CODEC.sub(lambda m: re.sub(r"(\s-(?:c|[avs]?codec)(?::\S+)?\s+)copy\b", r"\1____", m.group(0)), command)
    return _ABOUT.sub(about, _PATTERN_WORDS.sub(pattern, _OPERATOR_WORDS.sub(operator, command)))


# ---------- where it runs and which files it writes to ----------

# a step that goes on in the next line: ` in PowerShell, ^ in cmd, \ in bash (with the next line set in: cd \ is a whole step)
_GOES_ON = re.compile(r"(?<!`)`\r?\n|\^\r?\n|(?<=\s)\\\r?\n(?=[^\S\n])")
_REDIRECT = re.compile(rf"(?:(?<![>=\-\d])[1*]?|(?<=[\w.]\d))>(>?)(?![>&])\s*({_QUOTED}|[^\s;|&)]+)")  # (echo 1.0.2>v.txt: this 2 is no stream)
_LEADS_OUT = re.compile(rf"({_QUOTED})|{_REDIRECT.pattern}")
_OUT_VERB = re.compile(r"(?<![\w.\-\\/:])(set-content|add-content|out-file|tee-object|tee|export-csv|export-clixml|start-transcript|new-item|ni|"
                       r"sc(?!\s+(?:\\\\\S+\s+)?(?:query\w*|qc|config|create|delete|start|stop|pause|continue|control|description|failure\w*|sd\w+|enumdepend|"
                       r"interrogate|getkeyname|getdisplayname|triggerinfo|qtriggerinfo|qdescription|qfailure\w*|boot|lock)\b))(?![\w.(-])([^;|\n]*)", re.I)
_COPY_VERB = re.compile(r"(?:(?<![\w.\-\\/:])|(?<=[\\/])(?=\w+\.exe))(cp|copy|copy-item|cpi|mv|move|move-item|mi|xcopy|robocopy|rsync|p?scp|ren|rename-item|rni)"
                        r"(?:\.exe)?(?![\w.(-])[\"']?([^;|&\n]*)", re.I)
_BY_SSH = ("rsync", "scp", "pscp")
_SAME_ONE = r"(?:[\w.%+-]+@)?(?:localhost|127\.[\d.]+|\[?::1\]?)"
# lab:/data, me@10.0.0.5:x, rsync://lab/x, and with the computer's name to be filled in: root@${ip}:/data, node$_:/data, $h:/data
_THERE = re.compile(rf"(?!{_SAME_ONE}:)(?:[\w.%+${{}}()-]+@\\?[^\s\\/\"']+|[\w.-]{{2,}}|[\w.-]+[$%][^\s\\/\"']+|(?:[\w.%+-]+@)?\[[\da-f:.]+\]|"
                    rf"(?:\$(?!(?:env|script|global|local|using):)[\w${{}}().]+|%\w+%)(?=:(?:[/~]|$))):", re.I)
_MOVES = {"mv", "move", "move-item", "mi", "ren", "rename-item", "rni"}
_FORCED = re.compile(r"(?<!\S)-fo|(?<!\S)@\w|`\s*$", re.I)  # -Force, or what cannot be seen from here: @options, a line that goes on
_DELETE_VERB = re.compile(r"(?<![\w.\-\\/:])(?:rm|rmdir|rd|del|erase|remove-item|ri)(?![\w.(-])([^;|&\n]*)", re.I)
_CURL_FLAGS = r"[#0-9afgiIjkLlMnNOpqRsSvZ]*"  # curl's one-letter options that take no value: -sLo file, -fsSLO
_DOWNLOADS = re.compile(rf"(?<![\w.-])(curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod|start-bitstransfer)(?:\.exe)?[\"']?(?=\s){_REST}", re.I)
_SAVED_AS = re.compile(rf"(?<!\S)(?:-{_CURL_FLAGS}o|--output|--output-document|(?i:-outf\w*|-dest\w*))(?:[\s=]+|(?<=o)(?=[^\s-]))({_QUOTED}|\S+)")
_ARG = rf"(?:{_QUOTED}|[^,()\"'\n]|\((?:[^()]|\([^()]*\))*\))*"
# the calls programs write files with: the file is the first argument, the second one, or not named in the call
_WRITES_FIRST = re.compile(rf"(?:\bfile\]::(?:writeall\w+|create(?:text)?|openwrite)|\bstreamwriter\]::new|\b(?:writefile|createwritestream)(?:sync)?|"
                           rf"\.(?:to_(?:csv|excel|json|parquet|pickle|html)|savefig|save(?:(?:copy)?as\w*)?|exportasfixedformat2?))\(\s*"
                           rf"(?:(?:\d|[^,()\"'\n]{{0,99}}xl\w*)\s*,\s*)?(?:\[ref\]\s*)?({_ARG})", re.I)  # (Excel names the format before the file)
_OPENS_TO_WRITE = re.compile(rf"\b(?:open|zipfile)\(\s*({_ARG})\s*,\s*(?:mode\s*=\s*)?[\"'][^\"'\n]*[w+][^\"'\n]*[\"']", re.I)
_WRITES_SECOND = re.compile(rf"(?:\bfile\]::(?:copy|move|replace)|\bos\.(?:replace|rename)|\bshutil\.(?:copy\w*|move)|\b(?:copyfile|fs\.rename)(?:sync)?|"
                            rf"\b(?:(?:cp|rename)sync|copy2|copytree|urlretrieve|downloadfile\w*))\(\s*{_ARG}\s*,\s*({_ARG})", re.I)
_COPIES_TO = re.compile(rf"\.copyto\(\s*({_ARG})\s*,\s*(?:\$?true|1)\b", re.I)  # (without the $true it fails when the name is taken)
_PUTS_NEW = re.compile(rf"\]::(?:createfromdirectory|extracttodirectory)\(\s*{_ARG}\s*,\s*({_ARG})|\.(?:copyto|moveto)\(\s*({_ARG})", re.I)  # (these too)
_WRITES_SOMEWHERE = re.compile(r"\bpath\(\s*(\"[^\"\n]*\"|'[^'\n]*')\s*\)\.write_(?:text|bytes)\(|()\.write_(?:text|bytes)\(|()\.open\(\s*[\"'][^\"'\n]*[w+]|"
                               r"()\$\w+\.save\(\s*\)|()\bstreamwriter\s*\(|()(?<![\w.-])(?:sed|perl)(?:\.exe)?\s(?:[^|;\n]*\s)?-\w*i(?![\w-])", re.I)
_APPENDS = re.compile(rf"(?:\bfile\]::append\w+|\bappendfile(?:sync)?)\(\s*({_ARG})|\bopen\(\s*({_ARG})\s*,\s*(?:mode\s*=\s*)?[\"']a", re.I)
# what stands among the arguments of a step and is none of them: 2>&1, > nul, # a remark, rsync's -e ssh; and what is worked out first: ($d + 'x')
_ASIDE = re.compile(rf"(?<!\S)(?:-e|--rsh)[\s=]+(?:\"ssh[^\"\n]*\"|'ssh[^'\n]*'|ssh\S*)|({_QUOTED})|(?<!\S)#.*|"
                    rf"(?:(?<!\S)[\d*])?(?:>>?|<)(?:&\d?|\s*(?:{_QUOTED}|[^\s;|&]+))?|"
                    rf"(?<!\S)([$@]?\((?:{_QUOTED}|[^()\"'\n]|\((?:{_QUOTED}|[^()\"'\n]){{0,300}}\)){{0,300}}\)[^\s;|&)}}]*)")
_TAKE_A_VALUE = {"-ea", "-ev", "-wa", "-wv", "--exclude", "--include", "--exclude-from", "--include-from", "--files-from", "--filter", "--suffix", "--target-directory",
                 "--rsync-path", "--bwlimit", "--port", "--timeout", "--chmod", "--chown", "--log-file", "--link-dest", "--partial-dir", "--temp-dir", "--password-file",
                 "--max-size", "--min-size"}
_SWITCHES = {"-nonewline", "-force", "-append", "-passthru", "-noclobber", "-notypeinformation", "-recurse", "-whatif", "-confirm", "-verbose", "-update"}
# lists: -Exclude a, b is one value; "a", "b" are two words; -ArgumentList 'a b' is what a program is given
_PICKS = re.compile(rf"(?<!\S)(-(?:excl\w*|incl\w*|filter|val\w*)[\s:]+)(?:{_QUOTED}|[^\s,\"']+)(?:\s*,\s*(?:{_QUOTED}|[^\s,\"']+))+", re.I)
_MORE_COME = re.compile(rf"({_QUOTED})\s*,\s*")
_GIVEN = re.compile(rf"(?<!\S)-arg\w*[\s:]+({_QUOTED}(?!\s*,))?", re.I)
_SPLAT = re.compile(r"(?<!\S)@\w")  # Copy-Item @options: they are not said here
_ASSIGNED = re.compile(rf"\$(\w+)\s*=\s*({_QUOTED})\s*(?=[;\n}}]|$)")
_GETS = re.compile(r"\$(\w+)\s*=(?!=)[^\S\n]*([^;\n]*)")
_JOINED = re.compile(rf"\(\s*join-path\s+(?:-path\s+)?({_QUOTED}|[^\s()\"']+)\s+(?:-childpath\s+)?({_QUOTED}|[^\s()\"']+)\s*\)|"
                     rf"(?<==)\s*join-path\s+(?:-path\s+)?({_QUOTED}|[^\s()\"']+)\s+(?:-childpath\s+)?({_QUOTED}|[^\s()\"']+)(?=\s*(?:[;\n]|$))", re.I)
_ADDED = re.compile(rf"\(\s*((?:{_QUOTED}|\$[\w:.]+)(?:\s*\+\s*(?:{_QUOTED}|\$[\w:.]+))+)\s*\)")  # ($d + '\a.txt')
_FORMATTED = re.compile(rf"\(\s*({_QUOTED})\s+-f\s(?:{_QUOTED}|[^()\"'\n]|\((?:{_QUOTED}|[^()\"'\n])*\))*\)", re.I)  # ("a_{0}.txt" -f $i)
_WHERE_IT_IS = re.compile(r"\(\s*(?:get-location|gl|pwd)\s*\)(?:\.path\b)?", re.I)
_CHANGES_FOLDER = re.compile(rf"(?:^|[;&|({{\n][^\S\n]*)(?:cd|chdir|sl|pushd|set-location|push-location)(?![\w.-])"
                             rf"(?:(?:\s+/d)?(?:\s+-(?:literal)?path)?\s+({_QUOTED}|[^\s;&|)}}]+))?", re.I)
_NOWHERE = {"nul", "$null", "/dev/null", "con", "-", ""}
# programs that write over a file they are told to make: its name comes after a flag, or last
_MAKES = re.compile(rf"(?<![\w.-])(pandoc|sort|dot|mmdc|inkscape|openssl|dd|truncate|ffmpeg|magick|compress-archive|tar|7za?|rar|zip)(?:\.exe)?[\"']?(?=\s){_REST}", re.I)
_MADE_AS = {"pandoc": r"-o|--output", "sort": r"-o|--output", "dot": r"-o", "mmdc": r"-o|--output", "inkscape": r"-o|--export-filename", "openssl": r"-out"}
_UNPACKS = re.compile(rf"(?:(?<![\w.\\/-])|(?<=[\\/])(?=\w+\.exe))(expand-archive|tar|unzip|7za?)(?:\.exe)?[\"']?(?=\s){_REST}", re.I)


@functools.lru_cache(maxsize=32)
def _filled_in(command: str) -> str:
    """The command with $p written out where the line itself says what $p is, and with Join-Path, $d + 'x' and "x{0}" -f $i done."""
    def joined(m: re.Match) -> str:
        a, b = (x.strip("\"'") for x in (m.group(1) or m.group(3), m.group(2) or m.group(4)))
        return " \"" + a.rstrip("\\/") + "\\" + b + "\""

    def added(m: re.Match) -> str:
        text = re.sub(rf"\s*\+\s*|({_QUOTED})", lambda q: q.group(1)[1:-1] if q.group(1) else "", m.group(1))
        return m.group(0) if "\"" in text else f" \"{text}\""

    def formatted(m: re.Match) -> str:
        text = re.sub(r"\{\d[^{}]*\}", "$_", m.group(1)[1:-1])
        return m.group(0) if "\"" in text else f" \"{text}\""

    def worked_out(line: str) -> str:
        for _ in range(3):  # one in the brackets of another
            was, line = line, _JOINED.sub(joined, _FORMATTED.sub(formatted, _ADDED.sub(added, line)))
            if line == was:
                break
        return line
    return worked_out(_with_values(worked_out(_WHERE_IT_IS.sub("$PWD", _GOES_ON.sub(_blanks, command)))))


def _with_values(command: str) -> str:
    """$p written out where the line sets it to one text and to nothing else."""
    known: dict[str, str] = {}
    sets: dict[str, set[str]] = {}
    for m in _GETS.finditer(command):
        sets.setdefault(m.group(1).lower(), set()).add(m.group(2).strip(" })"))
    for m in _ASSIGNED.finditer(command):
        name, text = m.group(1).lower(), m.group(2)[1:-1]
        if m.group(2)[0] == "\"":  # "$root\a": what was set before it
            text = re.sub(r"\$\{(\w+)\}|\$(\w+)\b(?!:)", lambda n: known.get((n.group(1) or n.group(2)).lower(), n.group(0)), text)
        if len(sets.get(name, ())) == 1 and len(text) < 1000:  # (each twice as long as the one before: no text without end)
            known[name] = text

    def value(m: re.Match) -> str:
        v = known.get(m.group(1).lower())
        if v is None or re.match(r"\s*=(?!=)", command[m.end():]):
            return m.group(0)
        alone = command[m.start() - 1:m.start()] in ("", " ", "\t", "\n", "(", ",", "=", "{") and command[m.end():m.end() + 1] in ("", " ", "\t", "\n", ")", ",", ";", "|", "}")
        return f"\"{v}\"" if alone and "$" in v else f"'{v}'" if alone else v
    return re.sub(r"\$(\w+)", value, command) if known else command


def _parts(args: str, letters: int = 3) -> tuple[dict[str, str], list[str]]:
    """({flag: its value}, the arguments that stand alone) of one program or cmdlet. letters: a flag no longer than that takes no value (-rf)."""
    named, alone, flag, depth = {}, [], "", 0
    args = _GIVEN.sub(lambda m: " " + (m.group(1) or "  ")[1:-1], args)
    args = _MORE_COME.sub(r"\1 ", _PICKS.sub(r"\1 x", args))
    for a, b, c in PATH_TOKEN.findall(_ASIDE.sub(lambda m: m.group(1) or ("$()" if m.group(2) else " "), args)):
        if depth < 0:  # the block it stands in has ended: try { copy a b } catch { }
            break
        depth += len(re.findall(r"[({]", c)) - len(re.findall(r"[)}]", c))
        tok = a or b or _clean(c)
        if c and re.match(r"--?[a-z][\w-]*:?$|/[a-z?]{1,10}\+?(?::\S*)?$", tok, re.I):
            flag = tok.lower().rstrip(":")
            named[flag] = ""
            if flag not in _TAKE_A_VALUE and (flag in _SWITCHES or flag[0] == "/" or len(flag) <= letters or flag[:2] == "--"):  # -r, -rf, /y, --force
                flag = ""
        elif c and (both := re.match(r"(--?[a-z][\w-]*)[:=](.+)$", tok, re.I)):  # -Destination:x, --exclude=x
            named[both[1].lower()], flag = both[2].strip("\"'"), ""
        elif flag:
            named[flag], flag = tok, ""
        elif tok and not (c and re.fullmatch(r"@\w+", tok)):  # @options of PowerShell's name no file
            alone.append(tok)
    return named, alone


def _value(named: dict[str, str], *flags: str) -> str:
    return next((v for k, v in named.items() if v and k.startswith(flags)), "")


def _tar(args: str) -> tuple[str, str, str]:
    """(what tar does: its letters, the archive, the folder it unpacks into)."""
    letters, archive, folder, words = "", "", ".", [_clean(w) for w in _tokens(args)]
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if re.fullmatch(r"-[A-Za-z]+", w) or (i == 0 and re.fullmatch(r"[A-Za-z]+", w)):
            letters += w.lstrip("-")
            archive = nxt if "f" in w else archive
            folder = nxt if "C" in w else folder
        elif w in ("--extract", "--get", "--create", "--keep-old-files", "--skip-old-files"):
            letters += {"--extract": "x", "--get": "x", "--create": "c"}.get(w, "k")
        elif w.startswith(("--file", "--directory")):
            value = w.partition("=")[2] or nxt
            archive, folder = (value, folder) if w.startswith("--file") else (archive, value)
    return letters, "" if archive == "-" else archive, folder


def _makes_a_folder(verb: str, args: str) -> bool:
    return verb in ("new-item", "ni") and _value(_parts(args)[0], "-it", "-ty").lower().startswith("d")


def _spares(verb: str, args: str) -> bool:
    """It never writes over a file: it fails when the name is taken (tried with PowerShell 5.1), or makes a folder."""
    if verb in ("new-item", "ni"):
        return "-force" not in _parts(args)[0] or _makes_a_folder(verb, args)
    return verb in ("rename-item", "rni", "ren") or verb in ("move-item", "mi") and not _FORCED.search(args)


def writes_to(command: str, appends: bool = False) -> list[tuple[str, list[str] | None]]:
    """[(the file it writes to as the command names it, "" when it does not say, what is copied there or None)].
    appends: also what is only added to."""
    cmd = _filled_in(command)
    out: list[tuple[str, list[str] | None]] = []

    def literal(arg: str | None) -> str:
        m = re.fullmatch(rf"[rbuf]{{0,2}}({_QUOTED})", (arg or "").strip(), re.I)
        return m.group(1)[1:-1] if m and "{" not in m.group(1) else ""

    def word(w: str) -> str | None:
        """The name; "" when it is still to be worked out: (Get-Name); None when nothing is kept: nul"""
        name = "" if re.match(r"\((?:[\"'$]|[a-z]+-[a-z])", w, re.I) else _clean(w)
        return None if name.lower() in _NOWHERE and w[:1] != "(" else name
    for m in _REDIRECT.finditer(cmd):
        if (appends or not m.group(1)) and (name := word(m.group(2))) is not None:
            out.append((name, None))
    for m in _OUT_VERB.finditer(cmd):
        verb, (named, alone) = m.group(1).lower(), _parts(m.group(2))
        if _makes_a_folder(verb, m.group(2)):
            continue
        if not appends and (_spares(verb, m.group(2)) or verb == "add-content" or {"-noclobber", "-append", "-a"} & set(named)):
            continue
        name = _value(named, "-lit", "-path", "-file") or (alone[0] if alone else "")
        if verb == "start-transcript" and not name or verb.startswith("tee") and _value(named, "-var"):
            continue
        out.append((os.path.join(name, named["-name"]) if named.get("-name") else name, None))
    for m in _COPY_VERB.finditer(cmd):
        verb = m.group(1).lower()
        named, alone = _parts(m.group(2), 99 if verb in _BY_SSH else 3)
        if not appends and _spares(verb, m.group(2)):
            continue
        what = [v for k, v in named.items() if v and k.startswith(("-lit", "-path"))]
        to = _value(named, "-dest", "-newn")
        if not to and len(what) + len(alone) > 1:
            to = alone.pop(1 if verb == "robocopy" else -1) if alone else ""
        if verb in _BY_SSH and (not to or _THERE.match(to)):  # only a word, or to another computer: that is sending
            continue
        if not (to or what or alone or _SPLAT.search(m.group(2))):  # only its name: robocopy /?
            continue
        out.append((to, what + alone))
    for m in _DOWNLOADS.finditer(cmd):
        names = [word(n) for n in _SAVED_AS.findall(m.group(2))]
        if m.group(1).lower() == "wget":
            names += [word(n) for n in re.findall(rf"(?<!\S)-[A-Za-z]*O[\s=]*({_QUOTED}|\S+)", m.group(2))]
        elif m.group(1).lower() == "curl" and re.search(rf"(?<!\S)(?:-{_CURL_FLAGS}O[A-Za-z]*|--remote-name)(?!\S)", m.group(2)):
            names += [re.split(r"[?#]", u)[0].rsplit("/", 1)[-1] for u in re.findall(r"https?://[^\s\"'/]+/([^\s\"']+)", m.group(2))]
        out += [(n, None) for n in names if n is not None]
    for m in _MAKES.finditer(cmd):
        verb, args = m.group(1).lower(), m.group(2)
        named, alone = _parts(args)
        name = ""
        if verb in _MADE_AS:
            hit = re.search(rf"(?<!\S)(?:{_MADE_AS[verb]})[\s=]+({_QUOTED}|\S+)", args)
            name = _clean(hit.group(1)) if hit else ""
        elif verb == "dd":
            name = next((w[3:] for w in _tokens(args) if w.startswith("of=")), "")
        elif verb == "compress-archive":
            name = (_value(named, "-dest") or (alone[-1] if len(alone) > 1 else "")) if appends or {"-force", "-update"} & set(named) else ""
        elif verb in ("7z", "7za", "rar", "zip"):  # they add to one that is there
            names = alone if verb == "zip" else alone[1:] if alone[:1] in (["a"], ["u"]) else []
            name = names[0] if appends and names else ""
        elif verb == "tar":
            letters, archive, _ = _tar(args)
            name = archive if "c" in letters else ""
        elif verb == "ffmpeg" and (appends or "-y" in named):
            made = _parts(re.sub(rf"(?<!\S)-i\s+(?:{_QUOTED}|\S+)", " ", args))[1]  # not what it only reads
            name = made[-1] if made else ""
        elif verb == "truncate" or verb == "magick" and len(alone) > 1 and alone[0].lower() != "identify":
            name = alone[-1] if alone else ""
        if name and name.lower() not in _NOWHERE and "://" not in name:
            out.append((name, None))
    code = cmd.replace('\\"', '"').replace('`"', '"')
    out += [(literal(m.group(1)), None) for rx in (_WRITES_FIRST, _OPENS_TO_WRITE, _WRITES_SECOND, _COPIES_TO) for m in rx.finditer(code)
            if m.group(1).strip() or rx is not _WRITES_FIRST]
    out += [(literal(m.group(1)), None) for m in _WRITES_SOMEWHERE.finditer(code)]
    if appends:
        out += [(literal(m.group(1) or m.group(2)), None) for rx in (_APPENDS, _PUTS_NEW) for m in rx.finditer(code)]
    return out


def _spelled(name: str, cwd: str) -> str:
    """$pwd, $env:X, %X% and ~ written out."""
    name = re.sub(r"^\$(?:pwd|\(pwd\)|\{pwd\})(?=[\\/]|$)", lambda m: cwd or "$", name, flags=re.I)
    name = re.sub(r"\$env:(\w+)|\$\{env:([^{}]+)\}|%([^%\n]+)%", lambda m: os.environ.get(m.group(1) or m.group(2) or m.group(3), m.group(0)), name, flags=re.I)
    return os.path.expanduser(re.sub(r"^\$home\b", "~", name, flags=re.I))  # ($path is no $env:Path: no os.path.expandvars)


def at(name: str, cwd: str = "") -> str | None:
    """The path a name in a command means; None when that cannot be known from here."""
    name = _spelled(name, cwd)
    if not name or re.search(r"[$%*?`]", name.removeprefix("\\\\?\\")):
        return None
    if re.match(r"//|\\\\(?![\w.-]{2,}\\[\w$ .-]+|[?.]\\)", name):  # //cdn.x/y.js, \\n\t: no shared folder, and asking Windows
        return None  # for one takes five seconds
    if PATH_LIKE.match(name):
        return name
    return os.path.join(cwd, name) if cwd else None


def places(command: str, cwd: str) -> list[str] | None:
    """Every folder this line is in at some point, cwd first; None when it goes somewhere that cannot be told."""
    out = [cwd]
    for m in _CHANGES_FOLDER.finditer(_filled_in(command)):
        to = at(_clean(m.group(1) or ""), out[-1])
        if to is None or m.group(1) == "-":
            return None
        out.append(os.path.normpath(to))
    return out


def _named(command: str, cwd: str) -> list[str]:
    cmd = _filled_in(command)
    words = [w[1:-1] for w in re.findall(r"'[^'\n]+'", cmd) + re.findall(r'"[^"\n]+"', cmd)] + re.findall(r"[^\s\"'(),;|=<>&]+", cmd)
    words = [w for w in dict.fromkeys(words) if len(w) < 260 and "\0" not in w]
    return list(dict.fromkeys(os.path.normpath(p) for f in places(command, cwd) or [cwd] for p in (at(w, f) for w in words) if p))


def named_files(command: str, cwd: str = "") -> list[str]:
    """The files that are there and that this command names, whatever it does with them."""
    return [p for p in _named(command, cwd) if os.path.isfile(p)]


def replaced_files(command: str, cwd: str = "", most: int = 50) -> list[str]:
    """The files that are there and that a copy into a folder puts others in place of, without naming them: copy /y 新\\*.* ."""
    out: list[str] = []
    for f in places(command, cwd) or [cwd]:
        for name, copied in writes_to(command):
            if not copied or not (folder := at(name, f)) or not os.path.isdir(folder):
                continue
            for c in copied:
                head, base = os.path.split(c.rstrip("\\/"))
                src = at(head, f) if head else f
                if src and not re.search(r"[*?]", base) and os.path.isdir(os.path.join(src, base)):  # robocopy 新 旧
                    src, base = os.path.join(src, base), "*"
                try:
                    names = fnmatch.filter(os.listdir(src), re.sub(r"\*\.\*$", "*", base)) if src and not _same(src, folder) else []
                except OSError:
                    continue
                out += [os.path.normpath(p) for n in names if os.path.isfile(p := os.path.join(folder, n))]
    return list(dict.fromkeys(out))[:most]


def _same(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def read_files(command: str, cwd: str = "", most: int = 500) -> list[str]:
    """Every path this command names, there or not, and what its wildcards stand for."""
    cmd, out = _filled_in(command), _named(command, cwd)
    words = re.findall(rf"{_QUOTED}|[^\s\"'(),;|=<>&]+", cmd)
    for w in dict.fromkeys(_clean(w) for w in words):
        if not re.search(r"[*?]", w) or len(w) > 260:
            continue
        for f in places(command, cwd) or [cwd]:
            folder, name = os.path.split(w)
            folder = at(folder, f) if folder else f
            if folder and not elsewhere(folder, cwd) and os.path.isdir(folder):
                with contextlib.suppress(OSError):
                    out += [os.path.join(folder, n) for n in itertools.islice(fnmatch.filter(os.listdir(folder), name), most)]
    return list(dict.fromkeys(out))


def taken_away(command: str, cwd: str = "") -> list[str]:
    """What this command deletes or moves away by name, a file or a whole folder, and what git puts back to an older state."""
    cmd, folders = _filled_in(command), places(command, cwd) or [cwd]
    names: list[str] = []
    for m in _COPY_VERB.finditer(cmd):
        if m.group(1).lower() in _MOVES:
            named, alone = _parts(m.group(2))
            names += [_value(named, "-lit", "-path")] + alone[:-1 if len(alone) > 1 else None]
    for m in _DELETE_VERB.finditer(cmd):
        named, alone = _parts(m.group(1))
        names += [_value(named, "-lit", "-path")] + alone
    out = [at(n, f) for n in names if n for f in folders]
    for folder, sub, args in git_calls(command, folders):
        there = lambda n, f=folder: not elsewhere(os.path.join(f, n), cwd) and os.path.exists(os.path.join(f, n))  # noqa: E731
        if folder and git_loses(sub, args, there)[0]:
            out += [os.path.join(folder, a) for a in args if not a.startswith("-") and there(a)] or [folder]
    return list(dict.fromkeys(os.path.normpath(p) for p in out if p))


def changed_paths(command: str, cwd: str = "") -> list[str]:
    """What this command writes, adds to, moves away or deletes, as far as it says which."""
    inside = _lines_inside(command)
    return list(dict.fromkeys(_changed(command, cwd) + (_changed(inside, cwd) if inside else [])))


def _changed(command: str, cwd: str) -> list[str]:
    here = lambda p: not elsewhere(p, cwd)  # noqa: E731
    folders = places(command, cwd) or [cwd]
    names, into = [], []
    for name, copied in writes_to(command, appends=True):
        names.append(name)
        into += [(name, os.path.basename(c.rstrip("\\/"))) for c in copied or []]
    out = [at(n, f) for n in names if n for f in folders]
    out += [os.path.join(d, n) for to, n in into for d in (at(to, f) for f in folders) if d and here(d) and os.path.isdir(d)]
    if SHELL_DELETE.search(command) or CODE_DELETES.search(command):
        out += [p for p in _named(command, cwd) if here(p) and os.path.exists(p)]
    return [os.path.normpath(p) for p in out if p] + taken_away(command, cwd)


def _unpacks_over(archive: str | None, folder: str | None, exists: Callable[[str], bool]) -> str | None:
    """The file in that folder that unpacking this would replace: "" = none, None = it cannot be told."""
    if folder and not exists(folder):
        return ""
    try:
        if not folder or not archive or not exists(archive):
            raise OSError
        if not os.listdir(folder) or os.path.isfile(archive) and os.listdir(folder) == [os.path.basename(archive)]:
            return ""
        if os.path.getsize(archive) > 50 * 1024 * 1024:
            raise OSError
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                inside = z.namelist()
        else:
            with tarfile.open(archive) as t:
                inside = t.getnames()
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        return None
    return next((n for n in inside if os.path.isfile(os.path.join(folder, n))), "")


def _unpacked(command: str, every: bool = False) -> list[tuple[str, str]]:
    """[(archive, the folder its files go to)] where files that are there would be replaced without a word. every: also where not."""
    out = []
    for m in _UNPACKS.finditer(_filled_in(command)):
        verb, words, (named, alone) = m.group(1).lower(), [_clean(w) for w in _tokens(m.group(2))], _parts(m.group(2))
        if verb == "expand-archive" and (every or "-force" in named):
            archive = _value(named, "-lit", "-path") or (alone[0] if alone else "")
            out.append((archive, _value(named, "-dest") or (alone[1] if len(alone) > 1 else ".")))
        elif verb == "tar":
            letters, archive, folder = _tar(m.group(2))
            if "x" in letters and (every or "k" not in letters):
                out.append((archive, folder))
        elif verb == "unzip" and (every or any(re.fullmatch(r"-[a-zA-Z]*o[a-zA-Z]*", w) for w in words)):
            files = [w for w in words if not w.startswith("-")]
            out.append((files[0] if files else "", words[words.index("-d") + 1] if "-d" in words[:-1] else "."))
        elif verb.startswith("7z") and words[:1] in (["x"], ["e"]) and (every or {"-y", "-aoa"} & set(words)):
            files = [w for w in words[1:] if not w.startswith("-")]
            out.append((files[0] if files else "", next((w[2:] for w in words if w.startswith("-o") and len(w) > 2), ".")))
    return out


def _is_empty(folder: str) -> bool:
    try:
        with os.scandir(folder) as names:
            return next(names, None) is None
    except OSError:
        return False


_MAYBE = "可能覆盖已有文件"


def _overwrites(command: str, exists: Callable[[str], bool], cwd: str, also: bool = True) -> str:
    """Why writing here is asked about: it replaces a file that is there, or it cannot be told from here. "" = it does not.
    also: what is written elsewhere, where nobody looks."""
    folders = places(command, cwd) if cwd else None
    if folders is None and not (cwd and not _CHANGES_FOLDER.search(command)):
        folders = [""]
    unsure, over = "", []
    for name, copied in writes_to(command):
        name = re.sub(r"^\$PWD(?:$|[\\/]+)", "", name, flags=re.I) or name and "."
        wheres = [w for w in dict.fromkeys(at(name, f) for f in folders) if w]
        if not wheres:
            begins = [os.path.dirname(re.split(r"[$%*?`(]", _spelled(name, f))[0] + "x") for f in folders]  # 备份\$($_.Name): the folder can be told
            if all(begins) and not any(p is None or exists(p) for p in (at(b, f) for b, f in zip(begins, folders))):
                continue  # it is not there yet: nothing to write over
            plain = PATH_LIKE.match(name) or "." in name or "/" in name or "\\" in name
            if copied is not None or plain or not name or "$" in name:
                unsure = unsure or _MAYBE + (f" {name}" if name and "$" not in name else "")
        if also and any(elsewhere(w, cwd) for w in wheres):
            unsure = unsure or f"{_MAYBE} {name}"
        for where in filter(exists, wheres):
            if copied is None or not os.path.isdir(where):
                over.append(name)
                continue
            if re.search(r"\brobocopy\b[^;|&\n]*\s/(?:mir|purge)\b|\brsync\b[^;|&\n]*\s--del", command, re.I):
                return f"会删掉 {name} 里多出来的文件"
            if _is_empty(where):
                continue
            each = [os.path.basename(x.rstrip("\\/")) for c in copied for x in dict.fromkeys((c, *c.split(","))) if x]  # a.txt,b.txt: two files (or one)
            inside = [None if re.search(r"[*?$%]", n) else os.path.join(where, n) for n in each]  # into a folder
            over += [os.path.normpath(p) for p in inside if p and exists(p)]
            if None in inside or not inside or re.search(r"\b(?:xcopy|robocopy|rsync)\b", command, re.I):  # (nothing named: it comes through the pipe)
                unsure = unsure or f"{_MAYBE} {name}"
    for archive, folder in _unpacked(command):
        for f in folders:
            into = at(folder, f)
            hit = None if also and into and elsewhere(into, cwd) else _unpacks_over(at(archive, f) if archive else None, into, exists)
            over += [hit] if hit else []
            unsure = unsure or (_MAYBE if hit is None else "")
    over = list(dict.fromkeys(over))
    return "会覆盖已有文件 " + " 和 ".join(over[:3]) + (f" 等 {len(over)} 个" if len(over) > 3 else "") if over else unsure


# ---------- git ----------

_GIT = re.compile(rf"(?<![\w.-])git(?:\.exe)?[\"']?\s+(?={_REST})", re.I)
_GIT_TAKES = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env", "--super-prefix"}
LOSES = "会丢掉没提交的改动"


def git_calls(command: str, folders: list[str]) -> list[tuple[str, str, list[str]]]:
    """[(the folder it works in, the git command, its arguments)] for every git call in the line."""
    line = re.sub(r"(?<=[\w.~^-])[\"']\s*,\s*[\"'](?=[\w./~^-])", " ", _filled_in(command))  # ["git", "reset", "--hard"]
    out = []
    for m in _GIT.finditer(line):
        words, where = [_clean(w) for w in _tokens(m.group(1))], ""
        while words and words[0].startswith("-"):
            flag = words.pop(0)
            if flag in _GIT_TAKES and words:
                where = words[0] if flag == "-C" else where
                words.pop(0)
        if words and "--help" not in words:
            out += [((at(where, f) or "") if where else f, words[0].lower(), words[1:]) for f in folders]
    return out


def git_loses(sub: str, args: list[str], there: Callable[[str], bool]) -> tuple[str | None, str]:
    """What this git command would throw away: (DELETE | OVERWRITE | None, the reason). there: is that name a file here?"""
    own, after = (args[:args.index("--")], args[args.index("--") + 1:]) if "--" in args else (args, [])
    names = [a for a in own if not a.startswith("-")]

    def has(letter: str, *long: str) -> bool:
        return any(a.split("=")[0] in long or letter and re.fullmatch(rf"-[A-Za-z]*{letter}[A-Za-z]*", a) for a in own)
    if sub == "clean":
        return (None, "") if has("n", "--dry-run") else (DELETE, "删除")
    if sub == "reset":
        return (DELETE, LOSES) if has("", "--hard", "--merge") else (None, "")
    if sub == "push":
        gone = has("f", "--force", "--mirror", "--prune") or has("d", "--delete") or any(n[0] in "+:" for n in names if n)
        return (DELETE, "会覆盖或删掉远端的提交") if gone and not has("n", "--dry-run") else (None, "")
    if sub == "branch":
        return (DELETE, "删除") if has("D") or has("d", "--delete") and has("f", "--force") else (None, "")
    if (sub, names[0].lower() if names else "") in (("stash", "drop"), ("stash", "clear"), ("worktree", "remove"), ("reflog", "expire"), ("reflog", "delete")):
        return DELETE, "删除"
    if sub in ("filter-branch", "filter-repo") or sub == "gc" and any(a in ("--prune=now", "--prune=all") for a in own) or sub == "update-ref" and has("d"):
        return DELETE, "删除"
    if sub == "checkout":
        if has("f", "--force", "--pathspec-from-file") or after:
            return OVERWRITE, LOSES
        if has("b") or has("B", "--orphan"):
            return None, ""
        paths = [n for n in names if n == "." or re.search(r"[*?]", n)] or len(names) > 1 or [n for n in names if there(n)]
        return (OVERWRITE, LOSES) if paths else (None, "")
    if sub == "switch" and has("f", "--force", "--discard-changes") or sub == "checkout-index" and has("f", "--force"):
        return OVERWRITE, LOSES
    if sub == "restore" and (not has("S", "--staged") or has("W", "--worktree")):
        return OVERWRITE, LOSES
    return None, ""


# ---------- what goes to another computer ----------

_ON_THIS_ONE = re.compile(r"localhost$|127\.|--1\.ipv6-literal\.net$|wsl\$$|wsl\.localhost$", re.I)
_SHARES = re.compile(r"(?:(?<!\\)(?:\\\\[\w.$@-]{2,}\\|\\{4}[\w.$@-]{2,}\\\\)|(?<![:\w/])//[\w.$@-]{2,}/)[^\\/\s\"'`,;|<>)]+|(?<![\w/])[A-Za-z]:(?=[\\/])")  # \\nas\photos (in code each \ is written twice), Z:
_IS_SET = re.compile(r"(?:\$\{?(\w+)\}?|(?:\b(?:set|export)\s+[\"']?|(?:^|[;&\n])[^\S\n]*)(\w+))\s*=(?!=)([^;&|\n]*)", re.I)  # $d = x, set d=x, d=x
_RENAMES = re.compile(r"(?<![\w.\-\\/:])(?:ren|rename-item|rni)(?=\s)[^;|&\n]*", re.I)  # stays in its folder
_ONLY_READS = re.compile(rf"(?<![\w.\-\\/:])(?:get-childitem|gci|dir|ls|get-content|gc|cat|type|test-path|get-item|gi|import-csv)(?=\s)(?:{_QUOTED}|[^;|&\n\"'<>)])*", re.I)
# where the files come from: what stands before the first | of a step that goes on with them, foreach ($f in Get-ChildItem x)
_COMES_FROM = re.compile(rf"(?:^|(?<=[;&\n{{(=]))((?:{_QUOTED}|[^;|&\n\"'{{}}=]){{0,400}}+)\|(?!\|)(?=\s*(?:[%?]|(?:where|foreach|sort|select|copy|cpi?|move|mv|mi)\b))", re.I)
_LISTING = re.compile(r"[\s(]*(?:get-childitem|gci|dir|ls|get-item|gi)(?![\w.-])(.*)", re.I | re.S)
_EACH = re.compile(rf"\bforeach\s*\(\s*\$(\w+)\s+in\s+((?:{_QUOTED}|[^;|&\n\"'{{}}]){{0,400}}+)", re.I)
_NO_TARGET = re.compile(rf"(?<![\w.-])(?:unzip|[ef]?grep|rg)(?:\.exe)?(?=\s){_REST}", re.I)  # their -o is no --out
_ONLY_A_FOLDER = re.compile(r"(?<![\w.\-\\/:])(?:new-item|ni)(?=\s)(?=[^;|\n]{0,500}\s-(?:it\w*|type)\s+[\"']?d)[^;|\n]*", re.I)
_TOLD_WHERE = re.compile(rf"(?<!\S)(?:-o|--?out[\w-]*|--(?:dest|target)[\w-]*)[\s=:]+({_QUOTED}|[^\s;|&\"']+)", re.I)  # --out, --output_dir, -OutDir


def elsewhere(path: str, cwd: str = "") -> bool:
    """\\\\nas\\x, a shared folder that is not the one the work itself is in. Nobody looks there before the user has said yes: that alone would
    knock at the other computer, with the user's name. (A drive that stands for a share is one the user has connected.)"""
    return bool(re.match(r"[\\/]{2}", path)) and share_of(path) not in ("", share_of(cwd))


def _program(names: str) -> str:
    """One of these as a line calls it: by its name, or with its folder before it and .exe behind."""
    return rf"(?:(?<![\w.\\/-])(?:{names})(?:\.exe|\.com)?|(?<=[\\/])(?:{names})\.(?:exe|com))[\"']?(?=\s){_REST}"


_COPIES_OVER = re.compile(_program("scp|pscp|rsync"), re.I)
_FTP = re.compile(_program("sftp|psftp|ftp|tftp|lftp|winscp|smbclient"), re.I)
_SHELLS_THERE = re.compile(_program("ssh|plink"), re.I)
_NETCAT = re.compile(_program("nc|ncat|netcat|socat"), re.I)
_LOOKS_FOR_ONE = re.compile(rf"(?<![\w.-])(?:winget|choco|scoop)(?:\.exe)?(?=\s){_REST}", re.I)  # winget search winscp
_PUT = re.compile(r"\b(?:m|re)?put\b|\bmirror\b[^\"'\n]{0,200}\s-R\b|\bsynchronize\s+remote\b", re.I)
_PIPED = re.compile(r"(?<!\|)\|(?!\|)\s*(?:&\s*)?(?:wsl(?:\.exe)?\s+)?(?:[\"'][^\"'\n|]*|[^\s;|&\"']*)$")  # what comes next gets what is before the |
_FED = re.compile(rf"{_QUOTED}|(?<![<\d&])(<)(?![<(])\s*\S")  # ssh lab < a.txt
_GIVES = re.compile(r"(?<![\w.\\/-])(?:(?:copy-item|cpi|copy|cp)\s[^;|\n]{0,500}\s-tos\w*|(?:croc|wormhole)(?:\.exe)?\s(?:[^;|&\n]*\s)?(?:send|tx)\b|ssh-copy-id\s)|\bsftp\.put\w*\(|\.stor(?:binary|lines)\(", re.I)
_RUNS_THERE = re.compile(r"(?<![\w.-])(?:(?:invoke-command|icm)\s[^;\n]{0,500}?(?<!\S)-(?:cn|comp\w*|host\w*|ses\w*)(?![\w-])|(?:(?:enter|new)-pssession|etsn|nsn)\s+[^\s;|]|"
                          r"copy-item\s[^;|\n]{0,500}\s-froms\w*|psexec(?:64)?(?:\.exe)?\s[^;|&\n]{0,200}\\\\\w|winrs(?:\.exe)?\s[^;|&\n]{0,200}[-/]r)", re.I)


def share_of(path: str) -> str:
    """The shared folder of another computer that a path is in (\\\\nas\\photos), or the drive that stands for one (Z:); "" on this computer."""
    p = paths.plain(re.sub(r"^\\{4}|^//", r"\\\\", path))  # (in code each is written twice)
    if m := re.match(r"\\\\([^\\/]+)[\\/]*([^\\/]*)", p):
        return "" if _ON_THIS_ONE.match(m[1]) or m[1].lower() == os.environ.get("COMPUTERNAME", "").lower() else f"\\\\{m[1]}\\{m[2]}".lower()
    drive = os.path.splitdrive(p)[0].upper()
    return drive if re.fullmatch(r"[A-Z]:", drive) and paths.drive_kind(drive + "\\") == 4 else ""


def _shares_in(text: str) -> list[str]:
    return [s for m in _SHARES.finditer(text) if (s := share_of(m.group(0)))]


def _shared(command: str, cwd: str) -> list[str]:
    """What this line writes or copies into another computer's shared folder, as the line calls it. Not what stays in the share that
    the work itself is in."""
    line, own = _filled_in(_RENAMES.sub(_blanks, _ONLY_A_FOLDER.sub(_blanks, command))), share_of(cwd)
    folders: list[str | None] = [*(places(line, cwd) or [None])]
    bare = _ONLY_READS.sub(_blanks, line)

    def told(m: re.Match) -> str:  # a text that only speaks of a share: one that begins with it is a path, and what stands behind -c is code
        runs = re.search(r"\s(?:-[a-z]{0,2}c(?:o\w*)?|-e|/[ck])\s+$", bare[max(0, m.start() - 40):m.start()], re.I)
        return m.group(0) if runs or re.match(r".(?:\\\\|[a-z]:)", m.group(0), re.I) else _blanks(m)
    named = set(_shares_in(re.sub(_QUOTED, told, bare))) - {own}
    said: dict[str, str | None] = {}  # {what $p is set to in this line: the share in it, "" when there is none, None when that is not said}
    for m in _IS_SET.finditer(line):
        p, value = (m.group(1) or m.group(2)).lower(), m.group(3)
        others = [said[q] for q in map(str.lower, re.findall(r"\$\{?(\w+)", value)) if said.get(q)]
        said[p] = said.get(p) or next(iter(_shares_in(value) + others), None if re.search(r"[({]\s*$", value) else "")

    def lies(name: str, folder: str | None) -> str | None:
        """The share it is in; "": here; None: the line does not say."""
        name, beside = _spelled(name, folder or ""), None if folder is None else share_of(folder)
        if re.match(r"[\\/]{2}", name):
            return share_of(name)
        if re.match(r"\$_\.(?:base)?name\b", name, re.I):
            return beside
        if m := re.match(r"\$\{?(\w+)|%(\w+)%", name):
            return said.get((m.group(1) or m.group(2)).lower())
        if m := re.match(r"(\w+):(?=[\\/]|$)", name):
            return share_of(name) or (None if len(m.group(1)) > 1 or paths.drive_kind(m.group(1) + ":\\") == 1 else "")  # (mapped in this very line)
        return None if not name or name[0] in "(`" or name[:2] == "$(" else beside

    def listed(words: str) -> set[str | None]:
        """Where the files of this listing are; None: it is none, or does not say."""
        if not (m := _LISTING.match(words)):
            return {None}
        given, alone = _parts(re.sub(r"(?<!\S)-(?:file|directory|hidden|readonly|system|name|force|recurse)(?!\S)", "", m.group(1), flags=re.I))
        return {lies(_value(given, "-lit", "-path") or (alone or ["."])[0], f) for f in folders}

    def one(found: set[str | None]) -> str | None:
        return next(iter(found)) if len(found) == 1 else None
    piped = one({w for m in _COMES_FROM.finditer(line) for w in listed(m.group(1))})
    each: dict[str, set[str | None]] = {}
    for m in _EACH.finditer(line):
        each.setdefault(m.group(1).lower(), set()).update(listed(m.group(2)))

    def source(name: str, folder: str | None) -> str | None:
        p = m.group(1).lower() if (m := re.match(r"\$\{?(\w+)\b(?!\.(?:base)?name\b)", name, re.I)) else ""
        return piped if p in ("_", "psitem") else one(each[p]) if p in each else lies(name, folder)

    def goes(name: str, copied: list[str] | None, folder: str | None) -> bool:
        to, was = lies(name, folder), [piped] if copied == [] else [source(c, folder) for c in copied or []]
        return bool(named - set(was)) if to is None else to != "" and (any(w != to for w in was) if was else to != own)
    puts = writes_to(line, appends=True) + [(folder, [archive] if archive else None) for archive, folder in _unpacked(line, every=True)]
    puts += [(_clean(m.group(1)), None) for m in _TOLD_WHERE.finditer(_NO_TARGET.sub(_blanks, line))]
    puts += [(kept[-1], kept[:-1]) for _, sub, args in git_calls(line, [cwd]) if sub == "clone" and len(kept := [a for a in args if not a.startswith("-")]) > 1]
    return [name for name, copied in puts if any(goes(name, copied, f) for f in folders)]


def _elsewhere(text: str) -> tuple[list[int], list[int]]:
    """(where the line gives something to a program that takes it to another computer, where it only connects to one)."""
    text = _LOOKS_FOR_ONE.sub(_blanks, text)
    there, connects = [m.start() for m in _GIVES.finditer(text)], [m.start() for m in _RUNS_THERE.finditer(text)]
    puts = _PUT.search(re.sub(r"`[nrt]", "  ", text))  # in what the program is given: "cd /data`nput a.txt" | sftp lab
    for m in _COPIES_OVER.finditer(text):
        words = [_spelled(w, ".") for w in _parts(m.group(1), 99)[1]]
        there_too, unknown = [bool(_THERE.match(w)) for w in words], [w[:1] in ("$", "%") for w in words]
        if _SPLAT.search(m.group(1)) or words and (there_too[-1] and len(words) > 1 or unknown[-1] and not any(there_too)):
            there.append(m.start())
        elif any(there_too + unknown):
            connects.append(m.start())
    for rx in (_FTP, _SHELLS_THERE, _NETCAT):
        for m in rx.finditer(text):
            named, words = _parts(m.group(1), 5)
            if any(re.fullmatch(_SAME_ONE, w, re.I) for w in words) or not (any(w[0].isascii() for w in words) or named.get("-s") or _SPLAT.search(m.group(1))):
                continue  # this computer, or only the program's name: | ssh | 远程登录 |, Get-Process winscp, ssh -V
            begins = max(text.rfind(c, 0, m.start()) for c in ";&\n") + 1
            if puts if rx is _FTP else _PIPED.search(text, begins, m.start()) or any(f.group(1) for f in _FED.finditer(m.group(1))):
                there.append(m.start())
            elif rx is not _NETCAT:
                connects.append(m.start())
    return there, connects


# ---------- everything a command is asked about ----------

# deleting without a delete verb: calls, tools, whole disks
CODE_DELETES = re.compile(
    r"\brmtree\(|\bos\.(?:remove|unlink|rmdir|removedirs)\b|\bfrom\s+os\s+import\b[^;\n]*\b(?:remove|unlink|rmdir|removedirs)\b|\.(?:unlink|rmdir)\(|"
    r"\b(?:rm|unlink|rmdir)Sync\(|\b(?:fs|fsp|promises)[\"')]*\.(?:rm|unlink|rmdir)\(|"
    r"(?:^|[;&|(\n][^\S\n]*|\b(?:npx|bunx|yarn|exec|dlx)\s+(?:-\S+\s+)*)(?:rimraf|del-cli)(?:@\S+)?\s|"
    r"\]::Delete\w*\b|\.Delete\(|\bdelete(?:file|folder|directory|subkey\w*)\(|invokeverb\(\s*[\"']delete|(?<![\w-])-delete(?![\w-])|\brsync\b[^;|&\n]*\s--del|"
    r"(?<![\w.-])(?:shred|sdelete|cipher)(?![\w.-])|(?<![\w.-])cleanmgr(?:\.exe)?\s[^;|&\n]*/(?:sagerun|verylowdisk|autoclean)|(?<![\w.-])wsl(?:\.exe)?\s[^;|&\n]*--unregister\b|"
    r"\bdocker(?:-compose)?\b[^;|&\n]*(?:\bprune\b|\bdown\b[^;|&\n]*\s(?:-v|--volumes)(?![\w-]))", re.I)
_EMPTIES_BIN = re.compile(r"clear-recyclebin|shemptyrecyclebin|(?<![\w.-])emptybin(?![\w.-])|\brecycle_bin\(\)\.empty\(", re.I)
_REGISTRY = re.compile(r"\b(?:hklm|hkcu|hkcr|hku|hkcc):|\bhkey_[a-z_]+|\bregistry::", re.I)
_SETS_ITEM = re.compile(r"(?<![\w.-])(?:(?:set|new|remove|rename|clear|copy|move)-item(?:property)?|sp|rp|si|ni|clp|rnp|cpp)(?![\w.-])", re.I)
_PIPED_INTO = re.compile(rf"\|\s*((?:ba|z|da|k)?sh|powershell|pwsh|python[\d.]*|py|node|perl|ruby|php|cmd)(?:\.exe)?(?![\w.\\/-]){_REST}", re.I)
_SENDS = re.compile(
    r"(?<![\w.\\/-])(?:bypy(?:\.exe)?\s+(?:upload|syncup)|(?:baidupcs-go|aliyunpan)(?:\.exe)?\s+(?:upload|sync|u)|(?:hf|huggingface-cli|modelscope)(?:\.exe)?\s+upload)(?![\w-])|"
    r"\bstart-bitstransfer\b[^;|\n]*\s-transfert\w*\s+[\"']?upload|\.send(?:mail|_message)\(|"
    r"\b(?:npm|yarn|pnpm|cargo)\s+publish\b|\bgh\s+(?:pr|issue|release|repo|gist|workflow|run|secret|variable|label|cache|project|ruleset)\s+"
    r"(?!(?:list|ls|view|status|diff|checks|checkout|clone|download|watch|verify)\b)[a-z]|\bgh\s+api\b[^;|&\n]*\s(?:-X|--method|-f|-F|--field|--raw-field|--input)|"
    r"send-mailmessage|\b(?:docker|podman|helm)\s+push\b|"
    r"\bgit\s[^;|&\n]*\bsend-email\b", re.I)
# programs for one's storage on the net: what they are told first says whether they send
_STORES = re.compile(rf"(?<![\w.\\/-])(rclone|twine|azcopy|obsutil|qshell|s3cmd|gsutil|ossutil(?:64)?|coscmd|coscli|aws\s+s3|gcloud\s+storage)(?:\.exe)?(?=\s){_REST}", re.I)
_ONLY_LOOKS = re.compile(r"(?:version|help|ls\w*|la|list\w*|q?download|get|cat|size|du|about|stat|check|info|config|jobs|env|login|logout|buckets|hash|presign)", re.I)
_BOTH_WAYS = {"cp", "copy", "copyto", "sync", "mv", "move", "moveto", "rsync"}
_SENDS_HTTP = re.compile(
    rf"\b(?i:curl)(?:\.exe)?\b[^|;\n]*\s(?:-{_CURL_FLAGS}[dFT]|-{_CURL_FLAGS}X\s*[\"']?(?i:post|put|patch|delete)\b)|"
    r"\b(?i:curl|wget)(?:\.exe)?\b[^|;\n]*\s--(?i:data|form|json|upload-file|post|body|(?:request|method)[\s=]+[\"']?(?:post|put|patch|delete)\b)|"
    r"\b(?i:iwr|irm|invoke-webrequest|invoke-restmethod|curl|wget)\b[^|;\n]*\s(?i:-m\w*\s+[\"']?(?:post|put|patch|delete)\b|-bo?d?y?(?![\w-])|-inf\w*|-form\b)|"
    r"(?i:\.upload(?:file|string|data|values)\w*\(|\b(?:requests|httpx|aiohttp|session|client|axios|http)\.(?:post|put|patch|delete)\(|"
    r"\bmethod\s*[:=]\s*[\"'](?:post|put|patch|delete)\b|\burlopen\([^)\n]*\bdata\s*=)")
_LIKE_A_FILE = re.compile(r"[\\/].*\.[a-z]\w{0,4}$|\.(?:txt|md|py|js|ts|json|csv|docx?|xlsx?|html?|css|toml|ya?ml)$", re.I)
_HOSTS = re.compile(r"https?://(\[[^\]\s]*\]|[^/\s\"'?:#]+)", re.I)
_STEP = rf"[^;|&\n]*"

_DANGERS: tuple[tuple[str, re.Pattern], ...] = (
    ("结束程序", re.compile(r"(?<![\w.-])(?:taskkill|tskill|stop-process|spps|pkill|killall|stop-service|spsv|restart-service)(?:\.exe)?(?![\w.-])|"
                        r"(?:^|[;&|({\n][^\S\n]*)kill(?=\s|$|[;|)}])|(?:\bforeach-object|\bforeach|%)\s+kill\b|\.(?:kill|terminate|closemainwindow)\(|"
                        rf"\bwmic\b[^|;\n]*\b(?:delete|terminate)\b|(?<![\w.-])wsl(?:\.exe)?\s{_STEP}(?:--shutdown|--terminate|\s-t\s)", re.I)),
    ("关机或重启", re.compile(r"(?<![\w.-])(?:shutdown|restart-computer|stop-computer|logoff)(?:\.exe)?(?![\w.-])", re.I)),
    ("改系统设置", re.compile(
        rf"(?<![\w.-])(?:reg(?:\.exe)?\s+(?:add|delete|import|copy|restore|load)|regedit|schtasks(?:\.exe)?\s{_STEP}/(?:create|delete|change|end|run)|"
        r"(?:(?:un)?register|set|start|stop)-scheduledtask|sc(?:\.exe)?\s+(?:\\\\\S+\s+)?(?:config|create|delete|stop|start|pause|failure|sdset|triggerinfo)|"
        r"(?:new|set|remove|suspend|resume|start)-service|"
        r"net1?(?:\.exe)?\s+(?:(?:stop|start|pause|continue)\s+[^\s;|&]+|(?:user|localgroup|group|share|use|accounts)\s+[^;|&\n]*(?:/[a-z]+|=\S*|\\\\\S*|[^\s;|&]\s+[^\s;|&]+))|"
        rf"netsh(?!{_STEP}\s(?:show|dump|help)\b(?!{_STEP}key=clear))|icacls(?:\.exe)?\s{_STEP}/(?:grant|deny|remove|reset|setowner|inheritance|setintegritylevel|substitute|restore)|"
        rf"takeown|cacls(?:\.exe)?\s{_STEP}/[a-z]|attrib(?:\.exe)?\s(?:{_STEP}\s)?[+-][a-z]|bcdedit|vssadmin|diskshadow|wbadmin(?:\.exe)?\s+(?!get\b)|(?:remove-(?:ciminstance|wmiobject)|rcim|rwmi)(?=\s|$)|setx|"
        r"powercfg(?:\.exe)?\s+[-/](?!(?:l|list|q|query|qh|a|availablesleepstates|batteryreport|energy|sleepstudy|getactivescheme|lastwake|waketimers|requests|devicequery|aliases|srumutil|"
        r"systemsleepdiagnostics|systempowerreport|provisioningxml|help|\?)(?![\w]))\w+|"
        rf"set-executionpolicy|(?:set|add|remove)-mppreference|(?:en|dis)able-\w+|dism(?:\.exe)?(?!{_STEP}/(?:get-|\?))|mountvol|"
        rf"fsutil(?!{_STEP}\b(?:query\w*|diskfree|\w*info|list)\b)|"
        r"(?:new|set|remove|add|rename|clear|reset|restart)-(?:localuser|localgroup\w*|netfirewall\w*|dnsclient\w*|netip\w*|netadapter\w*|netroute|netconnectionprofile|"
        r"timezone|date|acl|printer\w*|smb\w+|vpnconnection|psdrive(?=[^;|\n]*-persist)))(?![\w-])|"
        r"\[(?:system\.)?environment\]::setenvironmentvariable|registry\]::setvalue|\bwinreg\.(?:set|create|delete)\w+|\.(?:deletevalue|createsubkey)\(", re.I)),
    ("用管理员权限", re.compile(r"\brunas\b|(?<![\w.-])(?:sudo|gsudo)(?![\w.-])", re.I)),
    ("运行网上下载的或加密的代码", re.compile(
        r"(?<![\w.-])(?:iex|invoke-expression|mshta|regsvr32|rundll32|bitsadmin)(?:\.exe)?(?![\w.-])|"
        r"(?<![\w.-])certutil(?:\.exe)?\s+(?![-/](?:hashfile|dump|verify|\?)(?![\w-]))|\bdownload(?:string|file|data)\b|"
        r"\b(?:powershell|pwsh)\b[^|;\n]{0,4000}\s[-/\u2013-\u2015]e(?:c|nc|ncodedcommand)?\s+[\"']?[A-Za-z0-9+/=]{24,}", re.I)),
    ("安装或卸载程序", re.compile(
        rf"(?<![\w.-])(?:msiexec|winget(?:\.exe)?\s+(?:install|add|uninstall|remove|rm|import|configure|pin)|"
        r"winget(?:\.exe)?\s+(?:upgrade|update)\s+(?!--include-unknown\b|-u\b|--source\b)[^\s;|&]+|choco\s+(?:install|uninstall|upgrade)|cinst|cuninst|"
        r"scoop\s+(?:install|uninstall|update\s+\S+)|(?:add|remove)-appx\w+|(?:un)?install-(?:module|package|script|packageprovider)|"
        r"wsl(?:\.exe)?\s+--(?:install|update|import))(?![\w-])|(?:^|[\s\\/\"'])[\w.-]*(?:setup|installer)[\w.-]*\.(?:exe|msi)\b", re.I)),
    ("打开程序或窗口", re.compile(
        r"(?:^|[;&|(]\s*|\bcmd(?:\.exe)?\s+/[ck]\s+[\"']?)(?:start|start-process|saps|invoke-item|ii|explorer|notepad)(?:\.exe)?(?![\w.-])", re.I)),
)
ONLINE = "把东西发到网上"
_STARTUP = re.compile(r"\bstart ?menu[\\/]+programs[\\/]+startup(?![\w-])|\bshell:(?:common )?startup\b|\b(?:getfolderpath|specialfolders?)\b[^\w\n]{0,6}(?:common|allusers)?startup\b", re.I)
_PUTS = (_OUT_VERB, _COPY_VERB, _DOWNLOADS, _UNPACKS, _WRITES_FIRST, _WRITES_SECOND, _OPENS_TO_WRITE, re.compile(r"(?<![\w.-])(?:mklink|createshortcut)(?![\w.-])", re.I))


def _runs_what_is_piped(text: str) -> list[int]:
    """Where something is piped into a program that runs it as code (| python), not into a script of its own."""
    out = []
    for m in _PIPED_INTO.finditer(text):
        named, alone = _parts(m.group(2))
        if not [a for a in alone if a != "-"] or m.group(1).lower().endswith("sh") and "-s" in named:
            out.append(m.start(1))
    return out


def posts(text: str) -> list[int]:
    """Where a command or a piece of code gives something to an address. A server on this computer does not count."""
    hosts = [h.lower() for h in _HOSTS.findall(text)]
    here = bool(hosts) and all(h in ("localhost", "127.0.0.1", "[::1]", "0.0.0.0") for h in hosts)
    return [] if here else [m.start() for m in _SENDS_HTTP.finditer(text)]


def _sends(text: str) -> list[int]:
    """Where the line gives something to a service on the net."""
    out = [m.start() for m in _SENDS.finditer(text)] + posts(text)
    for m in _STORES.finditer(text):
        words = _parts(m.group(2), 99)[1]
        if words and not _ONLY_LOOKS.fullmatch(words[0]):
            there = [bool(re.match(r"[\w.-]{2,}:", w)) for w in words[1:]]
            if not (words[0].lower() in _BOTH_WAYS and any(there) and not there[-1]):  # s3://x/a.txt . is fetching
                out.append(m.start())
    return out


# what a shell is given in quotes to run, and what a program gives to one: cmd /c "…", powershell -Command "…", bash -lc '…', os.system('…'), subprocess.run(['…', '…'])
_RUNS_LINE = re.compile(rf"(?:(?<![\w.-])(?:cmd|powershell|pwsh|(?:ba|z)?sh)(?:\.exe)?[\"']?\s(?:(?:{_QUOTED}|[^;|&\n\"']){{0,300}}?\s)?(?://?[ck]|-c(?:o\w*)?|-[a-z]{{1,2}}c)\s*|"
                        rf"(?<![\w.-])(?:powershell|pwsh)(?:\.exe)?[\"']?\s+|\b(?:os\.(?:system|popen)|subprocess\.\w+|exec(?:sync)?)\(\s*[rbf]?)"
                        r"(?:\"((?:\\\"|`\"|\"\"|(?<=[\s=(,])\"[^\"\n]*\"|[^\"])*)\"|'((?:''|[^'])*)'|(\[[^\]\n]{0,2000}\]))", re.I)


def _lines_inside(command: str) -> str:
    """The line with nothing left in it but what is given there to a shell to run, each a line of its own; "" when there is none. As long as
    before: a place in it is a place in the line."""
    def item(m: re.Match) -> str:  # ['robocopy', r'C:\a b']
        if not m.group(2):
            return " "
        return " " * len(m.group(1)) + (m.group(2) if re.search(r"\s", m.group(2)) else f" {m.group(2)[1:-1]} ")
    out, end = [], 0
    for m in _RUNS_LINE.finditer(command):
        k, marks = m.lastindex, itertools.cycle((" %s", "%s "))
        if k == 3:
            text = re.sub(rf"([rbf]?)({_QUOTED})|[\[\],]", item, m.group(3))
        else:  # \"a b\" is "a b" to it
            text = re.sub(r"\\\"|`\"|\"\"" if k == 1 else "''", lambda q: next(marks) % q.group(0)[-1], m.group(k))
        out += ["\n" * (m.start(k) - end), text]
        end = m.end(k)
    return "".join(out)


def dangers(command: str, exists: Callable[[str], bool] | None = None, cwd: str = "", depth: int = 0) -> list[tuple[str | None, str, list[int]]]:
    """Everything this command is asked about, the worst first: (CLAUDE | DELETE | OVERWRITE | AUTOSTART | AWAY | None, why, the places in the
    line that do it). Errs toward asking; what a script file does cannot be seen from here."""
    look = exists or os.path.exists  # looked up per call, so a test can patch os.path.exists

    def exists(path: str) -> bool:
        return not elsewhere(path, cwd) and look(path)
    command = _GOES_ON.sub(_blanks, command or "")
    found: list[tuple[str | None, str, list[int]]] = []
    if starts_claude(command):
        found.append((CLAUDE, STARTS_CLAUDE_WHY, [m.start() for m in _CLAUDE_WORD.finditer(command)]))
    cmd = _without_words(command)
    texts = list(dict.fromkeys((cmd, _unescaped(cmd), _filled_in(cmd))))  # as written, without its quotes and escapes, with $p filled in

    def search(rx: re.Pattern) -> list[int] | None:
        there = [m.start() + len(m.group(0)) - len(m.group(0).lstrip(" ;|&(\n{")) for m in rx.finditer(cmd)]
        return there or ([] if any(rx.search(t) for t in texts[1:]) else None)
    for rx, why in ((SHELL_DELETE, "删除"), (CODE_DELETES, "删除"), (_EMPTIES_BIN, "清空回收站")):
        where = search(rx)
        if where is not None:
            found.append((DELETE, why, where))
    folders = places(cmd, cwd) or [""]
    for text in texts:
        for folder, sub, args in git_calls(text, folders):
            def there(name: str, f=folder) -> bool:
                return exists(os.path.join(f, name)) if f else bool(_LIKE_A_FILE.search(name))
            where = [m.start() for m in re.finditer(rf"\bgit\b[^;|&\n]*?(?<![\w-]){re.escape(sub)}(?![\w-])", cmd, re.I)]
            kind, why = git_loses(sub, args, there)
            if kind:
                found.append((kind, why, where))
            if sub == "push":
                found.append((None, ONLINE, where))

    def spots(names: list[str], instead: list[int] | None = None) -> list[int]:
        """Where these files stand in the line, and where the $p is used that holds one; else its first step that writes."""
        first = next(([m.start()] for rx in (_REDIRECT, _OUT_VERB, _COPY_VERB, _DOWNLOADS, _MAKES, _UNPACKS) for m in rx.finditer(cmd)
                      if not (_clean(m.group(2)).lower() in _NOWHERE if rx is _REDIRECT else _spares(m.group(1).lower(), m.group(2)))), [])
        there = [m.start() for n in names if n for m in re.finditer(re.escape(n), cmd)] or instead or first
        for m in _IS_SET.finditer(cmd):
            if any(m.start(3) <= p < m.end(3) for p in there[:200]):
                p = m.group(1) or m.group(2)
                there = there + [u.start() for u in re.finditer(rf"\$\{{?{p}\b|%{p}%", cmd, re.I) if u.start() > m.start()]
        return there
    shared = _shared(cmd, cwd)
    why = _overwrites(cmd, exists, cwd, also=not shared)
    if why:
        found.append((OVERWRITE, why, spots([n.partition(" 等 ")[0] for n in why.partition("文件 ")[2].split(" 和 ")])))
    there, connects = zip(*map(_elsewhere, texts))
    if any(there) or shared:
        found.append((AWAY, AWAY_WHY, there[0] + (spots(shared, [m.start() for m in _SHARES.finditer(cmd) if share_of(m.group(0))]) if shared else [])))
    elif any(connects):
        found.append((None, CONNECTS_WHY, connects[0]))
    if depth < 4:
        for inner in _decoded(cmd) or []:
            found += [(k, w, []) for k, w, _ in dangers(inner, look, cwd, depth + 1)]
        if depth < 2 and (inside := _lines_inside(cmd)):
            within = list(dict.fromkeys(folders))
            for f in within if len(within) < 4 else [""]:
                found += dangers(inside, look, f, depth + 1)
    where = search(_STARTUP)
    if where is not None and (any(rx.search(t) for rx in _PUTS for t in texts) or any(_clean(m.group(2)).lower() not in _NOWHERE for m in _REDIRECT.finditer(cmd))):
        found.append((AUTOSTART, AUTOSTART_WHY, where))
    if _REGISTRY.search(texts[-1]) and _SETS_ITEM.search(cmd):
        found.append((None, "改系统设置", [m.start() for m in _SETS_ITEM.finditer(cmd)]))
    for label, rx in _DANGERS:
        where = search(rx)
        if where is not None:
            found.append((None, label, where))
    for label, finds in (("运行网上下载的或加密的代码", _runs_what_is_piped), (ONLINE, _sends)):
        where = finds(cmd)
        if where or any(finds(t) for t in texts[1:]):
            found.append((None, label, where))
    if any(why.startswith(OVERWRITES) for _, why, _ in found):  # said once, the surest way
        found = [f for f in found if not f[1].startswith(_MAYBE)]
    elif any(why.startswith(_MAYBE + " ") for _, why, _ in found):
        found = [f for f in found if f[1] != _MAYBE]
    rank = (CLAUDE, DELETE, OVERWRITE, AUTOSTART, AWAY, None)
    out: dict[str, tuple[str | None, str, list[int]]] = {}
    for kind, why, where in sorted(found, key=lambda f: rank.index(f[0])):
        if why in out:
            out[why][2].extend(w for w in where if w not in out[why][2])
        else:
            out[why] = (kind, why, list(dict.fromkeys(where)))
    return list(out.values())


def shell(command: str, exists: Callable[[str], bool] | None = None, cwd: str = "") -> tuple[str | None, str]:
    """A shell / PowerShell command in 通透模式: does it delete, write onto a file that is there, or put something on another
    computer? cwd: where it runs, for the names in it that are relative; without it those are asked about."""
    return next(((kind, why) for kind, why, _ in dangers(command, exists, cwd) if kind), (None, ""))


def shell_dangers(command: str, exists: Callable[[str], bool] | None = None, cwd: str = "") -> str:
    """In a few words, everything this command is asked about before it runs ("" = an everyday one)."""
    return "、".join(why for _, why, _ in dangers(command, exists, cwd))


def quoted(command: str, found: list[tuple[str | None, str, list[int]]], room: int = 80) -> str:
    """The command as the question says it: whole when it is short, else the steps the question is about."""
    def short(text: str) -> str:
        return " ".join(text.split()).strip("|& ")
    command = _GOES_ON.sub(_blanks, command)
    if len(short(command)) <= room:
        return short(command)
    parts: dict[str, set[int]] = {}  # {a step: which of the reasons it is about}
    places_ = sorted({w for _, _, where in found for w in where})
    for step in re.finditer(rf"(?:{_QUOTED}|\|(?!\|)|[^;|&\n])+", command):
        here = [w for w in places_ if step.start() <= w < step.end()]
        if not here:
            continue
        text = short(step.group(0))
        if len(text) > room:  # one long step: how it begins, and from the word it is about
            word = short(command[here[0]:step.end()])
            text = (short(command[step.start():here[0]])[:room // 2] + " … " if here[0] > step.start() + 3 else "") + word[:room] + ("…" if len(word) > room else "")
        parts.setdefault(text, set()).update(i for i, (_, _, where) in enumerate(found) if set(here) & set(where))
    if not parts:
        return short(command)[:room] + "…"
    shown = list(parts)
    if len(parts) > 3:  # of each reason in turn, the step that does it before one that only says where to
        does = {t: any(rx.search(t) for rx in (_COPY_VERB, _OUT_VERB, _REDIRECT, _MAKES, _DOWNLOADS, _UNPACKS)) for t in parts}
        turns = itertools.zip_longest(*(sorted((t for t in parts if i in parts[t]), key=lambda t: not does[t]) for i in range(len(found))))
        first = list(dict.fromkeys(t for turn in turns for t in turn if t))[:3]
        shown = [t for t in parts if t in first]
    return "… " + " … ".join(shown) + (f" …等 {len(parts)} 步" if len(parts) > 3 else "")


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
    return "、".join(why for _, why, _ in dangers(line) if why != "打开程序或窗口")


MODIFIERS = {"ctrlleft": "ctrl", "ctrlright": "ctrl", "control": "ctrl", "shiftleft": "shift", "shiftright": "shift",
             "altleft": "alt", "altright": "alt", "option": "alt", "winleft": "win", "winright": "win", "command": "win",
             "del": "delete"}


def keys_of(facts: dict) -> list[str]:
    """The keys of a step with left / right modifier names folded ("ctrlleft+d" is Ctrl+D)."""
    return [MODIFIERS.get(str(k).lower(), str(k).lower()) for k in facts.get("keys") or []]


def _deletes(text: str) -> bool:
    return bool(SHELL_DELETE.search(text)) or any(git_loses(sub, args, lambda name: False)[0] == DELETE for _, sub, args in git_calls(text, [""]))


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


def _where_to(changes: list[dict]) -> tuple[str | None, str]:
    """For files that are moved or new: nothing is written over, and all of it can be taken back. What is left is where they go."""
    real = paths.Real()
    ends = [(real.of(str(c.get("path") or c.get("to") or "")), real.of(str(c.get("to") or c.get("path") or ""))) for c in changes]
    share = lambda p: os.path.splitdrive(p)[0] if p.startswith("\\\\") else ""  # noqa: E731
    if any(share(to) not in ("", share(was)) for was, to in ends):
        return AWAY, AWAY_WHY
    starts = [real.at(p) for p in paths.startup_folders()]
    return (AUTOSTART, AUTOSTART_WHY) if any((to + os.sep).startswith(s + os.sep) for _, to in ends for s in starts) else (None, "")


def classify(action: str, question: str = "", detail: str = "", facts: dict | None = None,
             exists: Callable[[str], bool] | None = None) -> tuple[str | None, str]:
    """(DELETE | OVERWRITE | … | None, the reason to say first). Facts win; otherwise the texts are scanned."""
    exists = exists or os.path.exists
    facts = facts or {}
    kind = str(facts.get("kind") or "")
    if kind == "steps":  # several steps behind one question: the worst of them
        found = [r for r in (classify(action, "", "", f, exists) for f in facts.get("steps") or []) if r[0]]
        rank = (SEND, CLAUDE, DELETE, OVERWRITE, AUTOSTART, AWAY)
        return min(found, key=lambda r: rank.index(r[0]), default=(None, ""))
    if kind == "own_tool":
        strong = str(facts.get("strong") or "")
        return (DELETE if strong == "删除" else OUTSIDE, strong) if strong else (None, "")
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
        if _deletes(text) or _runs_typed(str(facts.get("window") or ""), str(facts.get("program") or "")) and (CODE_DELETES.search(text) or _EMPTIES_BIN.search(text)):
            return DELETE, "删除（输入的是删除命令）"
        if _runs_typed(str(facts.get("window") or ""), str(facts.get("program") or "")) and any(k == AWAY for k, _, _ in dangers(text, exists)):
            return AWAY, AWAY_WHY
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
    if kind == "move_files":
        return _where_to(facts.get("changes") or [])
    if kind == "delete_files":
        return DELETE, "删除"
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
        found = _where_to(facts["changes"])
        return (OVERWRITE, "不在这个对话的文件夹里") if not found[0] and any(c.get("kind") == "outside" for c in facts["changes"]) else found
    if kind == "permissions":
        return None, ""
    # no facts: the texts
    text = f"{question}\n{detail}"
    if _words_delete(text) or _deletes(detail or ""):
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
    for kind, why in ((SEND, SENDS_WHY), (CLAUDE, STARTS_CLAUDE_WHY), (AUTOSTART, AUTOSTART_WHY), (AWAY, AWAY_WHY)):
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
