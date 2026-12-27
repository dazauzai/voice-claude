"""File and shell work for the native engine (engine_native.py): the parts that must not damage anything.

- Text keeps its encoding and its line endings: a GBK or CRLF file edited here changes only where it was edited.
- Files that hold keys or logins are never read, searched, edited or written; voice-claude's own data is changed only
  through its tools; the running program's protected core only through self_dev.
- A command can be stopped at any moment, and its whole process tree goes with it.
"""
from __future__ import annotations

import base64
import codecs
import io
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import access, office, paths, risk, self_dev

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_TEXT_BYTES = 20 * 1024 * 1024
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
               ".bmp": "image/bmp"}
IMAGE_EDGE = 1568  # pixels on the long side: what vision models look at anyway


class NotText(ValueError):
    """The file is binary, too large, or in an encoding that cannot be written back unchanged."""


# ---------- text files ----------

POWERSHELL = (".ps1", ".psm1", ".psd1")  # Windows PowerShell reads them as GBK when there is no BOM


@dataclass
class TextFile:
    raw: bytes
    text: str  # as in the file, its own line endings included
    encoding: str  # a codec that turns `text` back into `raw` (after the BOM)
    bom: bytes = b""
    powershell: bool = False  # one of POWERSHELL

    @property
    def newline(self) -> str:
        """The file's line ending: the one most of its lines use."""
        crlf = self.text.count("\r\n")
        return "\r\n" if crlf and crlf * 2 >= self.text.count("\n") else "\n"

    def encode(self, text: str) -> bytes:
        """NotText when the file's encoding has no such characters (an emoji in a GBK file): the programs that read it
        would show rubbish there, and everywhere if the file became UTF-8."""
        if self.powershell and self.encoding == "utf-8" and self.text.isascii() and not text.isascii():
            return codecs.BOM_UTF8 + text.encode("utf-8")
        enc = "gbk" if self.encoding == "gb18030" and _has(self.text, "gbk") else self.encoding
        if not _has(text, enc):
            odd = list(dict.fromkeys(c if c.isprintable() else f"U+{ord(c):04X}" for c in text if not _has(c, enc)))
            raise NotText(f"它是 {enc.upper()} 编码，写不了 {' '.join(odd[:10])}：换掉这些字，或者先把文件转成 UTF-8")
        return self.bom + text.encode(enc)


def _has(text: str, encoding: str) -> bool:
    try:
        text.encode(encoding)
        return True
    except UnicodeEncodeError:
        return False


def decode(raw: bytes) -> TextFile:
    """The bytes as text, in a way that writes back byte for byte; NotText when that is not possible."""
    for bom, enc in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(bom):
            try:
                return TextFile(raw, raw[len(bom):].decode(enc), enc, bom)
            except UnicodeDecodeError as e:
                raise NotText("编码认不出") from e
    if b"\x00" in raw[:8192]:
        raise NotText("不是文本文件")
    for enc in ("utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if text.encode(enc) == raw:
            return TextFile(raw, text, enc)
    raise NotText("编码认不出")


def read_text(path: Path) -> TextFile:
    size = path.stat().st_size
    if size > MAX_TEXT_BYTES:
        raise NotText(f"文件太大（{size // (1024 * 1024)} MB）")
    f = decode(path.read_bytes())
    f.powershell = path.suffix.lower() in POWERSHELL
    return f


def new_file_bytes(path: Path, text: str) -> bytes:
    """A new file: UTF-8 with \\n, except where Windows itself needs otherwise (cmd scripts want CRLF, a PowerShell
    script a BOM)."""
    ext = path.suffix.lower()
    text = text.replace("\r\n", "\n")
    if ext in (".bat", ".cmd", *POWERSHELL):
        text = text.replace("\n", "\r\n")
    if ext in POWERSHELL and not text.isascii():
        return codecs.BOM_UTF8 + text.encode("utf-8")
    return text.encode("utf-8")


def rewritten_bytes(old: TextFile, text: str) -> bytes:
    """The whole new content of an existing file, in its encoding and with its line endings."""
    return old.encode(text.replace("\r\n", "\n").replace("\n", old.newline))


def replaced(old: TextFile, old_text: str, new_text: str, every: bool = False) -> str:
    """The file's text with old_text replaced. ValueError says what is wrong (not there, or there more than once).
    Line endings do not matter when looking for it, and each place keeps its own."""
    if not old_text:
        raise ValueError("old_text 不能为空。")
    text, put = old.text, new_text.replace("\r\n", "\n")
    find = re.compile("\r?\n".join(re.escape(s) for s in old_text.replace("\r\n", "\n").split("\n")))
    n = sum(1 for _ in find.finditer(text))
    if not n:
        raise ValueError("没有找到 old_text：要和文件里一字不差（空格和缩进也算），先用 read_file 看一眼原文。")
    if n > 1 and not every:
        raise ValueError(f"old_text 在文件里有 {n} 处：多带几行上下文让它只剩一处，或者全部替换用 replace_all=true。")

    def there(m: re.Match) -> str:
        nl = text.find("\n", m.start())  # the first line end in it, or else the one behind it
        crlf = text[nl - 1] == "\r" if nl > 0 else old.newline == "\r\n"
        return put.replace("\n", "\r\n") if crlf else put
    return find.sub(there, text)


# ---------- where the tools may not go ----------

def _norm(p: Path | str) -> str:
    """One spelling for one file: \\\\?\\C:\\x and \\\\localhost\\C$\\x are C:\\x."""
    s = os.path.abspath(str(p))
    s = re.sub(r"^\\\\[?.]\\(?:UNC\\)?", lambda m: "\\\\" if "UNC" in m.group(0).upper() else "", s, flags=re.I)
    s = re.sub(r"^\\\\[^\\]+\\([a-z])\$(?=\\|$)", r"\1:", s, flags=re.I)
    return os.path.normcase(s)


def _inside(p: str, folder: Path | str) -> bool:
    f = _norm(folder)
    return p == f or p.startswith(f.rstrip("\\/") + os.sep)


_SECRET_NAMES = {".credentials.json", ".git-credentials", ".netrc", "_netrc", ".pgpass", "id_rsa", "id_dsa", "id_ecdsa",
                 "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk", "login data", "cookies"}
KEY_FILE = "这个文件里是密钥或登录信息，不能读也不能改。"
OWN_DATA = "这是 voice-claude 自己的数据，用它的工具改（设置、权限、人设、记录都有对应的工具），不要用命令改。"
CORE = "这是正在运行的 voice-claude 的核心文件，不能直接改：用 self_dev_start 开隔离工作区。"


def secret_file(path: Path | str) -> bool:
    """Does this file hold keys or a login? (voice-claude's keys, Claude Code, Codex, SSH, git, cloud and browser logins)"""
    p, home = _norm(path), Path.home()
    name = os.path.basename(p).partition(":")[0].rstrip(". ")  # auth.json::$DATA, "auth.json " are the same file
    p = os.path.join(os.path.dirname(p), name)
    if name in _SECRET_NAMES:
        return True
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    files = [paths.AUTH_FILE, paths.AUTH_FILE.with_suffix(".tmp"), paths.OWN_TOOLS_FILE, paths.OWN_TOOLS_FILE.with_suffix(".tmp"), paths.OWN_TOOLS_FILE.with_suffix(".bad"), paths.DAEMON_INFO, codex / "auth.json", home / ".claude.json",
             home / ".aws" / "credentials", home / ".docker" / "config.json", home / ".npmrc", home / ".pypirc"]
    if any(p == _norm(f) for f in files):
        return True
    if _inside(p, claude) and name.endswith(".key"):
        return True
    appdata = os.environ.get("APPDATA")
    if appdata and _inside(p, Path(appdata) / "Claude"):
        return True
    return _inside(p, home / ".ssh") and not name.endswith(".pub") and name not in ("config", "known_hosts", "known_hosts.old")


def refuse_read(path: Path | str) -> str:
    return KEY_FILE if secret_file(path) else ""


def refuse_write(path: Path | str) -> str:
    """Why this file may not be written, whatever the user's permissions say; "" when it may be asked about."""
    if secret_file(path):
        return KEY_FILE
    p = _norm(path)
    if _inside(p, paths.HOME_DIR):
        if not any(_inside(p, d) for d in (paths.MANAGER_DIR, paths.SCRATCH_DIR, paths.CLIPS_DIR, self_dev.self_dev_dir() / "worktree")):
            return OWN_DATA
    if _inside(p, paths.REPO_DIR):
        rel = os.path.relpath(p, _norm(paths.REPO_DIR)).replace("\\", "/")
        if rel in {x.lower() if os.name == "nt" else x for x in self_dev.PROTECTED_PATHS}:
            return CORE
    return ""


def refuse_move(path: Path | str) -> str:
    """The same for what is moved, renamed, or in the place it would go to: a folder with any of it inside stays too."""
    real = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    why = refuse_write(real)
    if why or not os.path.isdir(real):
        return why
    p, claude = _norm(real), os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    if any(_inside(_norm(Path(paths.REPO_DIR) / x), p) for x in self_dev.PROTECTED_PATHS):
        return CORE
    if _inside(_norm(paths.HOME_DIR), p):
        return OWN_DATA
    return "这个文件夹里有密钥或登录信息，不能动。" if any(_inside(f, p) for f in (*_secret_folders(), _norm(claude))) else ""


def outside(path: Path | str, cwd: str) -> bool:
    """A new file here is not part of the line's work: not under its folder, the temp folder or the self_dev copy."""
    p = paths.real(path)
    return not any(_inside(p, paths.real(d)) for d in (cwd, tempfile.gettempdir(), self_dev.self_dev_dir() / "worktree", paths.SCRATCH_DIR))


# the same files named in a command line (the shell could read them without the file tools)
_SECRET_IN_COMMAND = re.compile(
    r"\.voice-claude[\\/]+(?:auth|daemon|mcp)\.(?:json|tmp|bad)|(?<![\w-])auth\.json|\.credentials\.json|\.git-credentials|"
    r"[\\/]\.ssh[\\/]+(?!config\b|known_hosts\b)[\w.-]+(?<!\.pub)(?=[\s\"']|$)|(?<![\w-])id_(?:rsa|dsa|ecdsa|ed25519)(?![\w.-])|"
    r"\.claude[\\/]+sessions[\\/]+[^\s\"']*\.key|\bgit\s+credential(?:-[\w-]+)?\s+(?:fill|get)\b", re.I)
# what opens, copies or packs a file (dir and Test-Path only say that it is there)
_OPENS = re.compile(
    r"(?<![\w.-])(?:get-content|gc|cat|type|more|less|head|tail|copy|cp|cpi|copy-item|xcopy|robocopy|move|mv|mi|move-item|compress-archive|tar|zip|7z\w?|rar|scp|"
    r"rsync|curl|iwr|irm|invoke-\w+|import-\w+|select-string|sls|findstr|[ef]?grep|rg|python[\d.]*|py|node|base64|certutil|format-hex|fhx)"
    r"(?:\.exe)?(?![\w.-])|\]::(?:read|open|copy|move)", re.I)
KEYS_IN_COMMAND = "这条命令碰到存密钥或登录信息的文件，没有执行。"


def _secret_folders() -> list[str]:
    home, appdata = Path.home(), os.environ.get("APPDATA")
    return [_norm(p) for p in (paths.HOME_DIR, home / ".ssh", home / ".aws", home / ".codex", *([Path(appdata) / "Claude"] if appdata else []))]


def _near(path: str, cwd: str) -> bool:
    """Not in another computer's shared folder (unless the work or voice-claude itself is in it): this runs before the user is asked, and only
    to look for a file would knock there."""
    return not risk.elsewhere(path, cwd) or risk.share_of(path) in map(risk.share_of, (str(paths.HOME_DIR), str(paths.REPO_DIR)))


def refuse_command(command: str, cwd: str = "") -> str:
    """Why this command is not run, whatever the user's permissions say: it names a file with keys in it, or it changes
    a file the file tools may not change."""
    command = command or ""
    if _SECRET_IN_COMMAND.search(command):
        return KEYS_IN_COMMAND
    if _OPENS.search(command):
        gone_to = [os.path.realpath(f) for f in (risk.places(command, cwd) or [])[1:] if _near(f, cwd)]  # going there is no reading
        named = risk.read_files(command, cwd)
        if any(os.path.basename(p).lower() in _SECRET_NAMES for p in named if not _near(p, cwd)):
            return KEYS_IN_COMMAND
        for p in (os.path.realpath(p) for p in named if _near(p, cwd) and os.path.exists(p)):
            if (_norm(p) in _secret_folders() and p not in gone_to) if os.path.isdir(p) else secret_file(p):
                return KEYS_IN_COMMAND
    why = next(filter(None, (refuse_write(os.path.realpath(p)) for p in risk.changed_paths(command, cwd) if _near(p, cwd))), "")
    if not why:  # a whole folder with them in it
        gone = [os.path.realpath(p) for p in risk.taken_away(command, cwd) if _near(p, cwd) and os.path.isdir(p)]
        if any(_inside(_norm(Path(paths.REPO_DIR) / x), p) for p in gone for x in self_dev.PROTECTED_PATHS):
            return CORE
        if any(_inside(_norm(paths.HOME_DIR), p) for p in gone):
            return OWN_DATA
    return why


# a command that may change files that it does not name: it runs a script or a program, or writes something
_DOES = re.compile(r"(?<![\w.-])(?:python[\d.]*w?|pyw?|node|bun|deno|ruby|perl|php|rscript|powershell|pwsh|[cw]script|bash|sh|cmd|soffice|set-content|add-content|out-file|export-\w+)(?![\w-])"
                   r"|-comobject|\]::write|\.save(?:as)?\b|>|\.(?:py|ps1|bat|cmd|js|vbs|sh|r)\b", re.I)
_SCRIPTS = frozenset((".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".bat", ".cmd", ".sh", ".vbs", ".r", ".rb", ".php", ".pl"))
_GOES_THROUGH = re.compile(r"\b(?:i?r?glob|listdir|scandir|iterdir|walk|readdir(?:sync)?|get-childitem|gci|list\.files|filesystemobject)\b|\*\.\w|\bdir\s|\bfor\s+(?:/r\s+)?%", re.I)
_CELLS_AND_WORDS = office.TYPES | {".csv", ".tsv"}  # what is told of cell by cell (changed.py)
_WRITES = re.compile(r"save|write|to_(?:excel|csv)|['\"](?:[wax][bt]?\+?[bt]?|r[bt]?\+[bt]?)['\"]|copy|move|rename|replace|remove|unlink|delete|rmtree|\brm(?:sync)?\(|\.cp(?:sync)?\(|appendfile|truncate|tofile|inplace|convert|comobject|dispatch|subprocess|popen|system"
                     r"|exec|spawn|put_|putcsv|(?:set|add|clear|export|new|out)-\w|import_module|__import__|require\(\s*['\"]\.|from\s+['\"]\.", re.I)
_TO_NOWHERE = re.compile(r"(?:\d|\*|&)?>+\s*(?:&\s*\d|\$null\b|nul\b|/dev/null)|=>|->|<=|>=", re.I)
_OFFICE = re.compile(r"comobject|win32com|comtypes|xlwings|createobject|activexobject|getactiveobject|pywpsrpc", re.I)
_AND_BELOW = re.compile(r"\brglob\b|\bwalk\b|\*\*|-recurse\b|recursive\s*[=:]\s*true|/r\s+%|/s\b", re.I)


def _code_of(command: str, cwd: str) -> tuple[list[str], dict[str, None], bool]:
    """(the command and the scripts that it runs, with their own modules; the folders that a name in them can start from; could all of it be read?)"""
    here = [p for p in risk._named(command, cwd)[:200] if _near(p, cwd)]
    bases = dict.fromkeys([*(risk.places(command, cwd) or [cwd]), *(p for p in here if os.path.isdir(p))])
    texts, whole, todo, seen = [command], True, [p for p in here if Path(p).suffix.lower() in _SCRIPTS and os.path.isfile(p)], set()
    for name in re.findall(r"\s-m\s+([\w.]+)", command):  # python -m tools.fix
        todo += [f for end in (".py", "/__main__.py") if os.path.isfile(f := os.path.join(cwd, name.replace(".", os.sep) + end))]
    while todo:
        p = todo.pop(0)
        if (key := _norm(p)) in seen:
            continue
        seen.add(key)
        try:
            if len(texts) > 5 or os.path.getsize(p) > 256 * 1024:
                raise NotText
            texts.append(read_text(Path(p)).text)
        except (OSError, NotText):
            whole = False
            continue
        whole = whole and p.lower().endswith((".py", ".pyw", ".js", ".mjs", ".cjs", ".ts"))  # (in a shell's script one ">" is enough)
        bases[folder := os.path.dirname(p)] = None
        own = re.findall(r"^[^\S\n]*(?:from|import)\s+(\w+)", texts[-1], re.M) if p.lower().endswith((".py", ".pyw")) else []
        todo += [f for name in dict.fromkeys(own) for f in (os.path.join(folder, f"{name}.py"), os.path.join(folder, name, "__init__.py")) if os.path.isfile(f)]
    return texts, bases, whole


def drives_office(command: str, cwd: str) -> bool:
    """Does it work through Excel, Word or WPS itself? What such a program saves then is the command's."""
    return any(map(_OFFICE.search, _code_of(command, cwd)[0]))


def beside(name: str) -> tuple[str, ...]:
    """The small file that Excel, Word, WPS or LibreOffice puts beside one of that name while it is open."""
    return f"~${name}", f"~${name[1:]}", f"~${name[2:]}", f".~{name}", f".~lock.{name}#"


def open_in_office(p: Path) -> bool:
    """Does Excel, Word or WPS have it open? They put a small file beside it, and nobody else can write to it."""
    if not any((p.parent / n).exists() for n in beside(p.name)):
        return False
    try:
        with open(p, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def documents_of(command: str, cwd: str, most: int = 60) -> list[str]:
    """The tables, Word files and slides that a command may change without naming them: its script names them, or goes through the folder
    that they lie in. None when it plainly only reads: somebody else may save them in the meantime."""
    if not _DOES.search(command):
        return []
    texts, bases, whole = _code_of(command, cwd)
    if whole and not any(map(_WRITES.search, texts)) and ">" not in _TO_NOWHERE.sub("", command):
        return []
    found = [m for t in texts for m in re.findall(r"'([^'\n]{1,260})'|\"([^\"\n]{1,260})\"|([^\s\"'(),;|=<>&]{2,260})", t)]
    words = dict.fromkeys((a or b or c).replace("\\\\", "\\") for a, b, c in found if a or b or re.search(r"[\\/.]|[^\x00-\x7f]", c))
    named = [w for w in words if Path(w).suffix.lower() in _CELLS_AND_WORDS and not re.search(r"[*?]", w)][:200]
    heads = [w for w in dict.fromkeys(re.split(r"[\\/]?[^\\/]*[*?]", w, maxsplit=1)[0] for w in words) if len(w) > 1 and w.strip(". ")][:400]  # 账本/*.xlsx
    folders = [f for w in heads for b in [*bases] for f in [os.path.normpath(os.path.join(b, w))] if _near(f, cwd) and os.path.isdir(f)][:20]
    out = dict.fromkeys(p for b in [*bases, *folders] for w in named for x in (w, os.path.basename(w)) for p in [os.path.normpath(os.path.join(b, x))] if _near(p, cwd) and os.path.isfile(p))
    if any(_GOES_THROUGH.search(t) for t in texts):
        deep, until = any(_AND_BELOW.search(t) for t in texts), time.monotonic() + 1
        for b in dict.fromkeys([*folders, *bases]):
            for folder, below, names in os.walk(b):
                below[:] = [d for d in below if deep and not d.startswith(".") and d not in ("node_modules", "site-packages", "__pycache__")]
                out.update(dict.fromkeys(os.path.join(folder, n) for n in names if os.path.splitext(n)[1].lower() in _CELLS_AND_WORDS and not n.startswith("~$")))
                if len(out) >= most or time.monotonic() > until:
                    return list(out)[:most]
    return list(out)[:most]


def held_now(command: str, cwd: str, room: int) -> list[tuple[Path, bytes]]:
    """What the files this command names, copies others over, or changes with a script, hold before it runs (up to `room` bytes in all), so
    that what it does to them can be shown and taken back. Not those that are only in the cloud: reading would download them."""
    out, some = [], {}
    for p in [*risk.named_files(command, cwd)[:50], *risk.replaced_files(command, cwd), *documents_of(command, cwd)]:  # (what it names first: there may not be room for all)
        some.setdefault(os.path.normcase(p), Path(p))
    for p in some.values():
        try:
            st = p.stat()
            if st.st_size <= room and not getattr(st, "st_file_attributes", 0) & 0x401000 and not secret_file(p):  # offline, recall
                out.append((p, p.read_bytes()))
                room -= st.st_size
        except OSError:
            continue
    return out


# ---------- pictures ----------

def load_image(path: Path) -> str:
    """A picture file as a data: URL, made smaller when it is larger than a vision model looks at."""
    raw = path.read_bytes()
    mime = IMAGE_TYPES.get(path.suffix.lower(), "image/png")
    return shrink_image(raw, mime)


def shrink_image(raw: bytes, mime: str = "image/png") -> str:
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            if max(im.size) > IMAGE_EDGE or mime == "image/bmp" or len(raw) > 4 * 1024 * 1024 or getattr(im, "is_animated", False):  # (GPT takes none that moves)
                im = im.convert("RGB")
                im.thumbnail((IMAGE_EDGE, IMAGE_EDGE))
                out = io.BytesIO()
                im.save(out, "JPEG", quality=88)
                raw, mime = out.getvalue(), "image/jpeg"
    except ImportError:  # pragma: no cover
        pass
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


# ---------- commands ----------

def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, creationflags=CREATE_NO_WINDOW)
    else:  # pragma: no cover
        try:
            os.killpg(pid, 9)
        except OSError:
            pass


def decode_output(raw: bytes) -> str:
    """Program output line by line: UTF-8 where it is, else the console's own encoding (GBK on a Chinese Windows; one
    command can mix both)."""
    oem, out = "oem" if os.name == "nt" else "utf-8", []
    for line in raw.split(b"\n"):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            out.append(line.decode(oem, errors="replace"))
    return "\n".join(out).replace("\r\n", "\n").replace("\r", "\n")


def shell_argv(command: str, shell: str = "") -> list[str] | str:
    if os.name != "nt":  # pragma: no cover
        return ["/bin/sh", "-c", command]
    if (shell or "").lower() == "cmd":
        return f'cmd.exe /d /s /c "{command}"'  # one string: cmd does its own quoting
    script = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command
    # PowerShell reports a failed program in $LASTEXITCODE only: hand it on
    script += "\nif ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }"
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]


def run_command(command: str, cwd: str, timeout: float, stop: threading.Event, shell: str = "",
                keep: int = 200_000, meanwhile: Callable[[], Any] = lambda: None) -> tuple[int | None, str, str]:
    """(exit code, output, why it ended early: "" | "stopped" | "timeout"). Ends with its whole process tree. meanwhile: done again and again
    while it runs."""
    env = {k: v for k, v in access.without_host_session(dict(os.environ)).items()
           if k not in ("VOICECLAUDE_PORT", "VOICECLAUDE_LINE")}
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(shell_argv(command, shell), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW,
                            **({} if os.name == "nt" else {"start_new_session": True}))
    head, tail, lock = bytearray(), bytearray(), threading.Lock()

    def read():
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                return
            with lock:  # the beginning and the end are kept: that is where the errors are
                room = keep // 2 - len(head)
                if room > 0:
                    head.extend(chunk[:room])
                    chunk = chunk[room:]
                tail.extend(chunk)
                if len(tail) > keep // 2:
                    del tail[:len(tail) - keep // 2]

    reader = threading.Thread(target=read, daemon=True, name="native-shell-out")
    reader.start()
    deadline, ended = time.monotonic() + timeout, ""
    while proc.poll() is None:
        if stop.is_set() or time.monotonic() > deadline:
            ended = "stopped" if stop.is_set() else "timeout"
            kill_tree(proc.pid)
            break
        meanwhile()
        stop.wait(0.05)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass
    reader.join(1.5)  # a program it left running may keep the pipe open: do not wait for that one
    if not reader.is_alive():
        proc.stdout.close()
    with lock:
        out = decode_output(bytes(head) + bytes(tail))
    return proc.returncode, re.sub(r"\A(?:[^\S\n]*\n)+", "", out).rstrip(), ended  # (a table can begin with blanks)
