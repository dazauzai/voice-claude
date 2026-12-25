"""What somebody has copied to add an MCP server: a piece of JSON or TOML, an address, a command line, a page of a README. It is
read the way it was meant, and nothing of it is run. Then: what in it is still to be filled in, and what in it is a key."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import shlex
import tomllib
import urllib.parse
from pathlib import Path
from typing import Any, Iterable

from . import mcp_links, native_calls
from .own_skills import Refused, one_line

NAME, MOST = 40, 60_000  # characters of a name, of a configuration


# ---------- JSON as people copy it ----------

_SPACES = "\u00a0\u2002\u2003\u2009\u200b\u202f\u3000\ufeff"  # what Word and web pages indent with
_ONE_BACKSLASH = re.compile(r"(?:^|[=\s;,])[A-Za-z]:\\(?!\\)|^\\\\[\w.-]+\\(?!\\)")  # a path as Windows shows it; JSON wants each of them twice


def _string(text: str, i: int) -> tuple[str, int]:
    """The string that begins at i, and where it ends. ValueError: it does not."""
    plain = re.compile(r"[^\"“”\n]*").match(text, i + 1)
    if _ONE_BACKSLASH.search(plain[0]):  # (D:\notes\temp would become a line break and a tab)
        return json.dumps(plain[0], ensure_ascii=False), plain.end() + 1
    out, pretty, i = ['"'], text[i] != '"', i + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            out.append(text[i:i + 2])
            i += 2
            continue
        i += 1
        if c == '"' or pretty and c in "“”":
            return "".join(out) + '"', i
        out.append(c)
    raise ValueError


def _piece(text: str, i: int) -> tuple[Any, int]:
    """What stands in the brackets that open at i, and where they close. Read without comments, with pretty quotation marks, a comma too
    many, or the last brackets not copied. ValueError: they cannot be read; its argument is where to go on, 0 when they never close."""
    out, opened, value = [], [], None
    while i < len(text):
        c = text[i]
        if c in "\"“”":
            try:
                words, i = _string(text, i)
            except ValueError:
                raise ValueError(0) from None
            out.append(words)
            continue
        if c == "#" or text.startswith("//", i):
            i = at if (at := text.find("\n", i)) >= 0 else len(text)
            continue
        if text.startswith("/*", i):
            i = at + 2 if (at := text.find("*/", i)) >= 0 else len(text)
            continue
        if c in "{[":
            opened.append("}" if c == "{" else "]")
        elif c in "}]":
            opened.pop()
        out.append({"，": ",", "：": ":"}.get(c, " " if c in _SPACES else c))
        i += 1
        if not opened:
            break
    if len(opened) > 4:
        raise ValueError(0)
    whole = "".join(out) if not opened else "".join(out).rstrip(", \n\t") + "".join(reversed(opened))
    for t in (whole, native_calls._tidied(whole)):
        with contextlib.suppress(ValueError, RecursionError):
            value = json.loads(t)
            break
    if value is None:
        raise ValueError(0 if opened else i)
    return value, i


_ADDRESSES = ("url", "serverUrl", "server_url", "httpUrl", "http_url", "sseUrl", "baseUrl", "base_url", "endpoint")
_BOXES = ("mcpServers", "mcp_servers", "servers", "context_servers", "mcp")


def _is_one(spec: Any) -> bool:
    return isinstance(spec, dict) and (bool(spec.get("command")) or any(isinstance(spec.get(k), str) for k in _ADDRESSES))


def _specs(data: Any, boxed: bool = False) -> list[tuple[str, dict]]:
    """boxed: it is what such a box holds, so that a server may be called "mcp" itself."""
    if isinstance(data, list):
        return [x for d in data for x in _specs(d)]
    if not isinstance(data, dict):
        return []
    if _is_one(data):
        return [(str(data.get("name") or data.get("title") or data.get("id") or ""), data)]
    for box in () if boxed else _BOXES:
        if isinstance(data.get(box), (dict, list)):
            return _specs(data[box], box != "mcp")
    return [(name, spec) for name, spec in data.items() if _is_one(spec)]


def _in_json(text: str) -> tuple[list[tuple[str, dict]], bool]:
    """(every server that stands in it, whatever is written before, between and after them; is there something that cannot be read)"""
    if not re.search(r"[\"\s=;,][A-Za-z]:\\(?!\\)|\"\\\\[\w.-]+\\(?!\\)", text):
        with contextlib.suppress(ValueError, RecursionError):
            return _specs(json.loads(text)), False  # nothing is wrong with it
    out: list[tuple[str, dict]] = []
    i, broken = 0, False
    for _ in range(200):
        m = re.compile(r"[{\[]").search(text, i)
        if not m:
            break
        try:
            value, end = _piece(text, m.start())
        except ValueError as e:
            broken = broken or text[m.start()] == "{"
            if not e.args[0]:
                break
            i = e.args[0]
            continue
        found = _specs(value)
        if len(found) == 1 and not found[0][0] and (before := re.search(r"[\"“”]([^\"“”\n]{1,60})[\"“”]\s*[:：]\s*$", text[i:m.start()])):  # "name": {…}, without what is around it
            found = [(before[1], found[0][1])]
        out += found
        i = end
    return out, broken


# ---------- command lines ----------

def _words(line: str) -> list[str]:
    """A command line as Windows reads it: a backslash is a letter like any other."""
    try:
        lexer = shlex.shlex(line, posix=False, punctuation_chars=False)
        lexer.whitespace_split, lexer.commenters = True, ""
        return [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "\"'" else re.sub(r"=([\"'])(.*)\1$", r"=\2", w) for w in lexer]
    except ValueError:
        return line.split()


_STARTERS = {"npx", "uvx", "uv", "node", "python", "python3", "py", "pythonw", "docker", "podman", "bunx", "bun", "deno", "pipx", "java", "dotnet", "go", "pnpm", "yarn", "cmd", "powershell",
             "pwsh", "npm"}
_RUNNERS = r"^(?:npx|bunx|pnpx|(?:pnpm|yarn)\s+dlx)\s+(?:(?:-y|--yes)\s+)?"
_INSTALLS = re.compile(r"^(?:npm|pnpm|yarn|bun)\s+(?:i|install|add|ci|test|(?:run\s+)?build)\b|^(?:python[\d.]*\s+-m\s+)?pip[\d.]*\s+install\b|^uv\s+(?:tool\s+install|pip|add|sync|venv|init)\b|"
                       r"^(?:winget|choco|scoop|brew|apt)\b|^git\s+clone\b|^(?:docker|podman)\s+(?:build|pull|compose|login)\b|^python[\d.]*\s+-m\s+venv\b|^\S+\s+(?:-v|-V|--version)$|"
                       + _RUNNERS + r"\S+\s+(?:install|add|init|setup)\b", re.I)
_SKILLS = re.compile(_RUNNERS + r"(?:skills|add-skill|openskills)(?:@\S+)?\s", re.I)
_PAGES = re.compile(r"^(?:[\w-]+\.)?(?:github\.com|gitee\.com|npmjs\.com|pypi\.org|modelscope\.cn|smithery\.ai|mcp\.so|mcpmarket\.\w+|glama\.ai|csdn\.net|zhihu\.com|juejin\.cn|baidu\.com)$", re.I)
_ADDED_BY = re.compile(r"^(?:claude|codex|gemini|qwen)\s+mcp\s+add(?:-json)?\s+", re.I)
_TAKES = {"--timeout", "--client-id", "--callback-port", "--description", "--include-tools", "--exclude-tools", "--startup-timeout", "--tool-timeout", "--bearer-token-env-var"}


def _from_cli(line: str) -> tuple[str, dict]:
    """claude mcp add … as it stands in many a README: only read, never run."""
    line = _ADDED_BY.sub("", line)
    if (at := line.find("{")) >= 0 and re.match(r"\S+\s+(?:-\S+\s+\S+\s+)*['\"]?$", line[:at]):  # add-json
        got, _ = _in_json(line[at:])
        return line.split()[0], got[0][1] if got else {}
    words, env, head, plain, spec = _words(line), {}, {}, [], {}
    i = 0
    while i < len(words):
        w = words[i]
        flag, eq, value = w.partition("=")
        if w == "--":
            plain += words[i + 1:]
            break
        if flag in ("-t", "--transport", "-s", "--scope", "-e", "--env", "-H", "--header", "--url", *_TAKES):
            if not eq:
                i += 1
                value = words[i] if i < len(words) else ""
            if flag in ("-t", "--transport"):
                spec["type"] = value
            elif flag in ("-e", "--env"):
                k, _, v = value.partition("=")
                env[k] = v
            elif flag in ("-H", "--header"):
                k, _, v = value.partition(":")
                head[k.strip()] = v.strip()
            elif flag == "--url":
                spec["url"] = value
            elif flag == "--bearer-token-env-var":
                head["Authorization"] = f"Bearer ${{{value}}}"
        elif w.startswith("-") and len(plain) < 2:
            pass
        else:
            plain.append(w)
        i += 1
    name, rest = (plain[0], plain[1:]) if plain else ("", [])
    if rest and re.match(r"https?://", rest[0]):
        spec["url"] = rest[0]
    elif rest and "url" not in spec:
        spec.update(command=rest[0], args=rest[1:])
    return name, {**spec, "env": env, "headers": head}


def _started_by(line: str) -> dict | None:
    """The command that starts a server, when this line is one."""
    words = _words(line)
    if not words or _INSTALLS.match(line):
        return None
    first = re.sub(r"\.(?:exe|cmd|bat)$", "", Path(words[0]).name.lower())
    a_file = Path(words[0]).suffix.lower() in (".exe", ".cmd", ".bat", ".py", ".js") and not elsewhere(words[0]) and Path(os.path.expanduser(words[0])).is_file()
    return {"command": words[0], "args": words[1:]} if first in _STARTERS or a_file else None


# ---------- all of it ----------

def elsewhere(path: str) -> bool:
    """On another computer: only to ask whether it is there would knock at that one, and Windows would show it who you are."""
    return bool(re.match(r"[\\/]{2}(?:(?![?.][\\/])|[?.][\\/]UNC[\\/])", path, re.I))


def parse(text: str) -> list[dict[str, Any]]:
    """What it is that they want to add: one entry per server, with `holes` where something is still to be filled in."""
    text = text.strip().lstrip("\ufeff").strip()
    if not text:
        raise Refused("还没有填。")
    if len(text) > MOST:
        raise Refused("太长了：只贴 MCP 的那一段配置。")
    trouble: Refused | None = None
    boxes = [b.strip() for b in re.findall(r"```[^\n`]*\n(.*?)```", text, re.S) if b.strip()]  # a piece of a README: one of its boxes is it
    for box in sorted(boxes, key=lambda b: not re.search(r"\{|\bmcp\s+add|\[mcp", b)):  # a configuration before what installs or builds something
        try:
            return _parsed(box)
        except Refused as e:
            trouble = trouble or e
    if trouble is not None:
        raise trouble
    return _parsed(text)


_LABEL = re.compile(r"^(?:[^:：`]{0,24}[^\x00-\x7f`：][^:：`]{0,24}[:：]|[\w ]{1,24}:(?=\s*`?https?://))\s*")  # SSE 地址：https://…


def _parsed(text: str) -> list[dict[str, Any]]:
    specs: list[tuple[str, dict]] = []
    joined = re.sub(r"[ \t]+[\\`^][ \t]*\r?\n[ \t]*", " ", text)  # a line that goes on in the next
    lines = [re.sub(r"^(?:\$|>|PS[^>]*>)\s+", "", _LABEL.sub("", x.strip()).strip("`。，；")) for x in joined.splitlines()]
    lines = [x for x in lines if x and not x.startswith("#")]
    if re.search(r"(?m)^\s*\[\[?(?:mcp_servers|mcpServers|servers)\b", text):
        try:
            specs = _specs(tomllib.loads(text))
        except tomllib.TOMLDecodeError as e:
            raise Refused(f"这段配置读不懂（{e}）。") from e
    elif added := [m.start() for m in re.finditer(r"(?m)^\s*(?:(?:\$|>|PS[^>]*>)\s+)?(?=(?:claude|codex|gemini|qwen)\s+mcp\s+add)", joined)]:
        for a, b in zip(added, [*added[1:], len(joined)]):
            one = re.sub(r"^\s*(?:(?:\$|>|PS[^>]*>)\s+)?", "", joined[a:b])
            specs.append(_from_cli(one if re.match(r"\S+\s+mcp\s+add-json", one, re.I) else one.splitlines()[0]))
        if not all(_is_one(spec) for _, spec in specs):
            raise Refused("这条命令里的配置不完整，读不懂：整条复制过来。")
    elif "{" in text:
        specs, broken = _in_json(text)
        if not specs and (broken or text[0] in "{[\"“" or "mcpServers" in text):
            raise Refused("这段配置不完整，读不懂：从第一个 { 到最后一个 } 都复制过来。" if broken else "这段配置里没有 MCP 工具：要有 command（启动命令）或者 url（网址）。")
    if not specs and len(only := [x for x in lines if re.match(r"https?://\S+$", x)]) == 1:
        specs = [("", {"url": only[0]})]
    if not specs and any(_SKILLS.match(x) for x in lines):
        raise Refused("这条命令装的是技能，不是 MCP 工具：把那个技能下载下来，再加它的文件夹或 zip。")
    if not specs and len(starts := [s for x in lines if (s := _started_by(x))]) == 1:
        specs = [("", starts[0])]
    if not specs and any(_INSTALLS.match(x) for x in lines):
        raise Refused("这是安装命令，不是启动命令：贴它的 MCP 配置，或者启动它的那条命令（多半是 npx、uvx、node 或 python 开头）。")
    if not specs:
        raise Refused("看不懂这段：贴 MCP 的配置（{\"mcpServers\": …}）、网址，或者启动命令。")
    if len(specs) > 20:
        raise Refused("一次最多加 20 个。")
    out: list[dict[str, Any]] = []
    for name, spec in specs:
        row = _entry(name, spec)
        row["name"] = _free(row["name"], [r["name"] for r in out])
        out.append(row)
    return out


def _free(name: str, taken: Iterable[str]) -> str:
    used, out, n = {t.lower() for t in taken}, name, 2
    while out.lower() in used:
        out, n = f"{name[:NAME - len(str(n)) - 1]} {n}", n + 1
    return out


def clean_name(name: str) -> str:
    return one_line(re.sub("[「」]", " ", name))[:NAME].strip()


def _entry(name: str, spec: dict) -> dict[str, Any]:
    command, args = spec.get("command"), spec.get("args") if spec.get("args") is not None else spec.get("arguments")
    env, head = spec.get("env") or spec.get("environment") or {}, spec.get("headers") or spec.get("http_headers") or {}
    if isinstance(command, dict):  # (Zed)
        args, env, command = command.get("args") or args, command.get("env") or env, command.get("path") or command.get("command")
    args = _words(args) if isinstance(args, str) else [str(a) for a in args or []]
    if isinstance(command, list):
        command, args = str(command[0]), [str(a) for a in command[1:]] + args
    url = next((str(spec[k]).strip() for k in _ADDRESSES if isinstance(spec.get(k), str) and spec[k].strip()), "")
    env, head = ({str(k): "" if v is None else str(v) for k, v in d.items()} if isinstance(d, dict) else {} for d in (env, head))
    if command:
        command = str(command).strip().strip('"')
        if not args and " " in command and not elsewhere(command) and not Path(command).exists():
            command, *args = _words(command)
        command, args = _unwrapped(command, args)
        row: dict[str, Any] = {"kind": "run", "command": command, "args": args, "env": env, "cwd": str(spec.get("cwd") or "")}
        if any(re.match(r"[A-Za-z]:[^\\/]*[\x00-\x1f]", a) for a in (command, *args)):
            raise Refused("里面的路径读不对：把 \\ 都写成 \\\\，或者写成 /。")
    elif url:
        u = urllib.parse.urlsplit(url)
        if u.scheme.lower() not in ("http", "https") or not u.hostname:
            raise Refused(f"网址要以 https:// 开头：{url[:80]}")
        if _PAGES.match(u.hostname) and not mcp_links.looks_old(url) and not re.search(r"mcp/?$", u.path):
            raise Refused(f"这是 {u.hostname} 的网页，不是 MCP 的网址：打开它，把上面的配置（mcpServers 那一段）复制过来。")
        said = str(spec.get("type") or spec.get("transport") or spec.get("transportType") or "").lower()
        row = {"kind": "web", "url": url, "headers": head, "old": True if "sse" in said else False if "http" in said else None}
    else:
        raise Refused(f"「{name}」里没有启动命令，也没有网址。" if name else "没有启动命令，也没有网址。")
    if any(len(text) > 4000 for _, _, text in _strings(row)):
        raise Refused("有一项太长了，读不懂：只贴 MCP 的那一段配置。")
    row["name"] = clean_name(str(spec.get("name") or "")) or clean_name(name) or clean_name(_called(row)) or "MCP"  # (Cherry Studio: under a number of its own, with the name inside)
    row["holes"] = _holes(row)
    return row


def _unwrapped(command: str, args: list[str]) -> tuple[str, list[str]]:
    """cmd /c npx … is npx …; and npx does not wait for a yes that nobody can give it."""
    stem = re.sub(r"\.(?:exe|cmd|bat)$", "", Path(command).name.lower())
    if stem == "cmd":
        rest = list(args)
        while rest and re.fullmatch(r"/[a-z](?::\w+)?", rest[0], re.I):
            rest.pop(0)
        rest = _words(rest[0]) if len(rest) == 1 and " " in rest[0] else rest
        if rest and not any(re.search(r"[&|<>^%]", a) for a in rest):
            return _unwrapped(rest[0], rest[1:])
    if stem == "npx" and not {"-y", "--yes"} & set(args):
        args = ["-y", *args]
    return command, args


def package(row: dict) -> tuple[str, str]:
    """("npm" | "PyPI" | "Docker" | "", what it fetches from there)"""
    stem, args = re.sub(r"\.(?:exe|cmd|bat)$", "", Path(row["command"]).name.lower()), list(row["args"])
    where = {"npx": "npm", "bunx": "npm", "uvx": "PyPI", "pipx": "PyPI", "docker": "Docker", "podman": "Docker"}.get(stem, "")
    if stem in ("npx", "bunx", "uvx"):
        named = {"npx": ("-p", "--package"), "bunx": ("-p", "--package"), "uvx": ("--from",)}[stem]
        takes = {"--python", "-p", "--with", "--index", "--index-url", "--default-index", "-i", "--registry", "-c", "--call"}
        i = 0
        while i < len(args):
            flag, eq, value = args[i].partition("=")
            if flag in named:
                return where, value if eq else args[i + 1] if i + 1 < len(args) else ""
            if not args[i].startswith("-"):
                return where, args[i]
            i += 2 if flag in takes and not eq else 1
    elif stem == "pipx" and args[:1] == ["run"]:
        return where, next((a for a in args[1:] if not a.startswith("-")), "")
    elif where == "Docker" and "run" in args:
        takes = {"-e", "--env", "-v", "--volume", "-p", "--publish", "--name", "--network", "--mount", "-w", "--workdir", "--env-file", "-u", "--user", "--entrypoint"}
        i = args.index("run") + 1
        while i < len(args):
            if not args[i].startswith("-"):
                return where, args[i]
            i += 2 if args[i] in takes else 1
    return "", ""


def _called(row: dict) -> str:
    """A name for one that came without."""
    if row["kind"] == "web":
        parts = [p for p in (urllib.parse.urlsplit(row["url"]).hostname or "").split(".") if p not in ("www", "mcp", "api", "com", "cn", "net", "org", "io", "ai", "dev", "app")]
        return parts[-1] if parts else ""
    if "@smithery/cli" in " ".join(row["args"]) and "run" in row["args"][:-1]:
        return row["args"][row["args"].index("run") + 1].split("/")[-1]
    pkg = package(row)[1] or next((Path(a).stem for a in row["args"] if Path(a).suffix.lower() in (".py", ".js", ".mjs", ".ts")), "") or Path(row["command"]).stem
    pkg = re.split(r"(?<=.)[\[<>=~!#?]", re.sub(r"(?<=.)@[^/]*$", "", pkg).split("/")[-1].split(":")[0])[0]
    pkg = re.sub(r"(?<=.)\.(?:git|tgz|tar\.gz|whl)$", "", pkg)
    return re.sub(r"^(?:mcp-server-|server-|mcp-)|(?:-mcp-server|-mcp|-server)$", "", pkg) or pkg


# ---------- what in it is a key ----------

_KEY_WORD = re.compile(r".*(?:key|token|secret|password|passwd|passphrase|pwd|credential)s?|pass|pw|auth|authorization|cookie|session|signature|ak|sk|pat", re.I)
_SETTING = re.compile(r"true|false|yes|no|on|off|none|null|auto|default|basic|bearer|oauth2?|enabled|disabled|\d{1,5}|https?://[^\s?#@]+|(?:[A-Za-z]:|[~.]{0,2})[\\/].*", re.I)


def called_a_key(name: str) -> bool:
    """Going by its name: API_KEY, accessToken, 授权码; not author, keyword, AUTH_TYPE."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)
    return bool(re.search("授权码|密码|密钥|口令|令牌|凭证", name)) or any(map(_KEY_WORD.fullmatch, words)) and words[-1].lower() not in ("type", "mode", "scheme", "method", "enabled", "provider")


def is_key(name: str, value: str) -> bool:
    """Called one, and not only a setting: AUTH_TYPE=bearer, MAX_TOKENS=8000, KEY_FILE=C:/a.json."""
    return called_a_key(name) and bool(value) and (not _SETTING.fullmatch(value) or bool(re.search(r"pass|pwd|secret|密码|口令", name, re.I)))


def random(text: str) -> bool:
    """It looks like a key, whatever it is called: nobody has thought up such a word."""
    if len(text) < 12 or not re.fullmatch(r"[\w~.+=%-]+", text, re.A):
        return False
    turns = [(len(w), len(re.findall(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", w))) for w in re.split(r"[^A-Za-z0-9]+", text)]
    return any(n >= 3 or n and size >= 20 for size, n in turns)


def keys_in(text: str) -> list[tuple[str, str]]:
    """(what it is called, the key) for each that stands in a longer text: NAME=value, Name: value, "name": "value", postgres://me:password@…,
    …/hook/3f2a9c8b7d6e4f, …?access_token=…"""
    out = []
    for m in re.finditer(r"(?<![\w.-])([\w.-]+)[\"']?\s*[:=]\s*", text):
        value = re.compile(r"[\"']?(?:(?:Bearer|Basic|Token)\s+)?([^\s\"',;&{}]{4,})", re.I).match(text, m.end())
        if value and is_key(name := m[1].lstrip("-"), value[1]):
            out.append((name, value[1]))
    out += [("密码", a or b) for a, b in re.findall(r"://[^/\s:@]*:([^/\s@]+)@|(?<![\w.-])[\w.-]+:([^\s@]+)@(?:tcp|unix)\(", text)]
    for url in re.findall(r"[a-z][a-z\d+.-]{0,20}://[^\s\"']+", text, re.I):
        with contextlib.suppress(ValueError):
            u = urllib.parse.urlsplit(url)
            out += [(k, v) for k, _, v in (p.partition("=") for p in u.query.split("&")) if random(v)]
            out += [("网址里的 key", p) for p in u.path.split("/") if random(p)]
    return list({v: (k, v) for k, v in reversed(out)}.values())[::-1]


def keys_of(row: dict) -> list[tuple[list, str, str]]:
    """(where it stands, what it is called, the key) for everything in an entry that nobody but its server is to see."""
    out: list[tuple[list, str, str]] = []
    where = "env" if row["kind"] == "run" else "headers"
    started = " ".join([row["command"], *row["args"]]) if row["kind"] == "run" else ""
    for k, v in (row.get(where) or {}).items():
        v = re.sub(r"^(?:Bearer|Basic|Token)\s+", "", v, flags=re.I)
        whole = is_key(k, v) and not (v in started and re.search(r"[\s\"'()|;<>`]", v))  # (what is started is to be seen, whatever else it is called)
        inside = [] if whole else keys_in(v)
        out += [([where, k], name, key) for name, key in inside] or ([([where, k], k, v)] if whole or random(v) else [])
    if row["kind"] == "web":
        out += [(["url"], name, key) for name, key in keys_in(row["url"])]
    for i, a in enumerate(row.get("args") or []):
        flag = row["args"][i - 1] if i else ""
        if flag.startswith("-") and "=" not in flag and not a.startswith("-") and is_key(flag, a):
            out.append((["args", i], flag.lstrip("-"), a))
        elif inside := keys_in(a):
            out += [(["args", i], name, key) for name, key in inside]
        elif random(a) and a != package(row)[1]:
            out.append((["args", i], flag.lstrip("-") if flag.startswith("--") else "key", a))
    holes = {x for h in row.get("holes") or [] for x in (h["hint"], h["part"])}
    return [x for x in out if len(x[2]) >= 4 and x[2] not in holes and urllib.parse.unquote(x[2]) not in holes]


# ---------- what is still to be filled in ----------

_CJK = r"\u3400-\u9fff\uff00-\uffef"
_YOURS = "您的|你的|您在|你在|您自己|你自己|替换|这里|此处|在这儿"
_HOLE = re.compile(
    rf"\$\{{[^{{}}]+\}}|\{{\{{[^{{}}]+\}}\}}|<[^<>\s=][^<>=]*>|[^\s\"'=&?/\\:;,]{{0,60}}(?:{_YOURS})[^\s\"'=&?/\\]*|"
    r"(?<![A-Za-z0-9])(?:your|my|replace|insert|enter|paste)[-_ ](?:[A-Za-z0-9]+[-_ ])*(?:key|token|secret|id|password|pwd|path|dir|url|name|here|me|account|value|credentials?)(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])[A-Z0-9_]{0,60}(?:_HERE|YOUR_[A-Z0-9_]+)(?![A-Za-z0-9])|"
    r"(?:(?<![A-Za-z0-9])[A-Za-z]{2,12}[-_])?(?:x{4,}|\*{3,}|\.{3,}|…+)|(?<![A-Za-z0-9])(?:[A-Za-z]{2,12}[-_])?x{3}(?![A-Za-z0-9])|(?<![A-Za-z0-9])changeme(?![A-Za-z0-9])|\{[A-Za-z_][\w -]*\}", re.I)
_TO_WRITE = re.compile(r"[^\s\"'=&?/\\:;,]{0,60}(?:申请|填写|填入|填上)[^\s\"'=&?/\\]*")  # (a folder may be called 申请材料)
_YOUR = re.compile(r"(?<![A-Za-z0-9-])your[-_]?[a-z]+(?:[-_][a-z]+)*(?![A-Za-z0-9-])", re.I)  # your-domain.example.net, YourApiKey; not of what is to be run: a package may be called so
_NOTHING = re.compile(r"(?:Bearer\s+)?([x*.…_-]{2,}|key|token|string|value|api[-_ ]?key|\$\w+|%\w+%)", re.I)  # all there is, where a key belongs
_PATH_HOLE = re.compile(r"path[\\/]to[\\/]|[\\/](?:username|your[-_]?(?:user)?name|yourname|you)(?=[\\/]|$)", re.I)


def _strings(row: dict) -> list[tuple[list, str, str]]:
    """(where it stands, what it is called, the text) of everything that may have a hole."""
    if row["kind"] == "web":
        return [(["url"], "", row["url"]), *((["headers", k], k, v) for k, v in row["headers"].items())]
    out = [(["command"], "启动命令", row["command"]), (["cwd"], "文件夹", row["cwd"]), *((["env", k], k, v) for k, v in row["env"].items())]
    for i, a in enumerate(row["args"]):
        flag, eq, _ = a.partition("=")
        before = row["args"][i - 1] if i else ""
        out.append((["args", i], flag.lstrip("-") if eq and a.startswith("-") else before.lstrip("-") if before.startswith("--") else f"第 {i + 1} 个参数", a))
    return out


def _whole(text: str, m: re.Match) -> str:
    """With the sign or the brackets that belong to it: $MY_KEY, [YOUR_KEY], %MY_KEY%."""
    for left, right in (("[", "]"), ("(", ")"), ("%", "%"), ("$", "")):
        if text[:m.start()].endswith(left) and text[m.end():].startswith(right):
            return text[m.start() - 1:m.end() + len(right)]
    return m[0]


def _hole_in(at: list, name: str, text: str) -> str | None:
    """What is to be replaced in it; "" = all of it, for there is nothing; None = nothing."""
    where, value = at[0], text.strip()
    if where in ("args", "command", "cwd") and _PATH_HOLE.search(text):
        return text
    if where in ("env", "headers"):
        if not value or where == "headers" and value.lower() in ("bearer", "basic", "token"):
            return ""
        if called_a_key(name) and ((m := _NOTHING.fullmatch(value)) or value.lower() == name.lower()):
            return m[1] if m else text
    path = re.match(r"(?:[A-Za-z]:|~)?[\\/]", text)
    for hole in (_HOLE, *([] if path else [_TO_WRITE]), *([_YOUR] if where in ("env", "headers") else [])):
        if m := hole.search(text):
            if where == "env" and re.match(r"https?://[^/\s]*$", text[:m.start()]):  # in the name of a host: such an address is typed in as a whole
                return text
            return _whole(text, m).removeprefix("Bearer ")
    if where in ("env", "headers") and called_a_key(name) and re.search(f"[{_CJK}]", text):
        return re.sub(r"^Bearer\s+", "", text, flags=re.I)
    return None


def _holes_in_address(text: str) -> list[tuple[str, str]]:
    """(what is to be replaced, what it is called)"""
    u, out = urllib.parse.urlsplit(text), []
    out += [(m[0], m[0]) for m in [_YOUR.search(u.netloc) or _HOLE.search(u.netloc)] if m]
    for part in filter(None, u.path.split("/")):
        if m := _HOLE.search(plain := urllib.parse.unquote(part)) or _TO_WRITE.search(plain):
            out.append((m[0] if m[0] in part else part, m[0].strip("<>${}")))
    for pair in re.split(r"[&;]", u.query):
        k, eq, v = pair.partition("=")
        plain = urllib.parse.unquote(v)
        if eq and (_HOLE.search(plain) or _TO_WRITE.search(plain) or called_a_key(k) and (not v or _NOTHING.fullmatch(plain) or re.search(f"[{_CJK}]", plain))):
            out.append((pair, k))
    return out


def _holes(row: dict) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for at, name, text in _strings(row):
        part = None if at[0] == "url" else _hole_in(at, name, text)
        for part, label in _holes_in_address(text) if at[0] == "url" else [] if part is None else [(part, name)]:
            hint = part.partition("=")[2] if at[0] == "url" and "=" in part else part
            out.append({"id": str(len(out)), "at": at, "part": part, "label": label, "hint": urllib.parse.unquote(hint)[:60],
                        "secret": called_a_key(label) or called_a_key(hint), "optional": at[0] == "env" and not text})
    return out


def typed(value: Any) -> str:
    """Without what comes along when it is copied from a page."""
    return str(value or "").strip("\u200b\ufeff\u00a0 \t\r\n")


def _put(text: str, part: str, value: str) -> str:
    """value in the place of part. A key that is typed in as a whole has its beginning only once, also where that stood there already (tvly-YOUR_KEY)."""
    at = text.find(part) if part else len(text)
    before = re.search(r"[A-Za-z0-9_-]*[-_]$", text[:at])
    twice = next((n for n in range(len(before[0]), 0, -1) if value.startswith(before[0][-n:])), 0) if before else 0
    return text[:at - twice] + value + text[at + len(part):]


def fill(row: dict, given: dict[str, str]) -> dict[str, Any]:
    """The entry with what the user has typed in, ready to be used."""
    out = copy.deepcopy(row)
    for h in out.pop("holes", []):
        value = typed(given.get(h["id"]))
        if not value:
            if h["optional"]:
                continue
            raise Refused(f"还差 {h['label']}。")
        if re.search(r"[\r\n]", value):
            raise Refused(f"{h['label']} 只能是一行。")
        where, key = (out, h["at"][0]) if len(h["at"]) == 1 else (out[h["at"][0]], h["at"][1])
        if h["at"][0] == "url":
            quoted = urllib.parse.quote(value, safe="-._~")
            where[key] = where[key].replace(h["part"], f"{h['label']}={quoted}", 1) if "=" in h["part"] else _put(where[key], h["part"], quoted)
        elif scheme := re.match(r"(?:Bearer|Basic|Token)\b", where[key], re.I) if h["at"][0] == "headers" else None:
            value = re.sub(rf"^{scheme[0]}\s+", "", value, flags=re.I)
            where[key] = _put(where[key], h["part"], value) if h["part"] else f"{scheme[0]} {value}"
        else:
            where[key] = _put(where[key], h["part"], value)
    for k, v in (out.get("headers") or {}).items():
        if not re.fullmatch(r"[\x20-\x7e]*", k + v):
            raise Refused(f"{k} 里有不能用的字：重新复制一次，不要带中文和空格。")
    if out["kind"] == "web":
        out["url"] = mcp_links.sound(out["url"])
    return out
