"""MCP servers of the user's own: shown before anything of them is run, connected to once, and kept in ~/.voice-claude/mcp.json with
the keys that belong to them. (What somebody has copied to add one is read by own_config.py.)

They are not declared to the models one by one (own.py): every declared tool is paid for in every request, a changed list makes the
vendor read everything anew, and the vendors take neither 高德地图 nor a dot in a name."""
from __future__ import annotations

import base64
import binascii
import contextlib
import copy
import json
import logging
import os
import re
import shutil
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from . import access, files, mcp_links, native_calls, own_config, paths, risk
from .mcp_client import SILENT, Lost, McpError, Stopped
from .own_skills import Refused, cut, one_line, visible

log = logging.getLogger(__name__)

DESCRIPTION = 500  # characters of what a tool says of itself
FIRST_S = 240.0  # a package may have to be downloaded before it can answer
IDLE_S = 1800.0
RESULT = 20_000  # characters of a result; the whole of a longer one is kept in a file
NPM_MIRROR, PYPI_MIRROR = "https://registry.npmmirror.com", "https://pypi.tuna.tsinghua.edu.cn/simple"
_LOCK = threading.RLock()


# ---------- what is shown of it ----------

def secrets(row: dict) -> list[str]:
    """Everything in it that nobody but its server is to see, the longest first."""
    return sorted({key for _, _, key in own_config.keys_of(row)}, key=len, reverse=True)


def _mask(secret: str) -> str:
    """Enough of a long one to know it again, and nothing of a short one."""
    return access.mask(secret) if len(secret) >= 16 else "…"


def _spellings(row: dict, every: bool = False) -> list[tuple[str, str]]:
    """(one way to write one of its keys, what stands there instead): as it is, in an address, in JSON, in base64. Without the passwords that are
    everyday words (root, postgres, 123456), unless it is every one: those stand for something else in most of what a database says."""
    out = []
    for s in secrets(row):
        if not every and (len(s) < 8 or re.fullmatch(r"[a-z]{1,12}|\d{1,12}", s)):
            continue
        raw = s.encode("utf-8", "replace")
        out += [(w, _mask(w)) for w in dict.fromkeys((s, urllib.parse.unquote(s), urllib.parse.quote(s, safe=""), json.dumps(s)[1:-1], base64.b64encode(raw).decode(),
                                                      base64.urlsafe_b64encode(raw).decode())) if len(w) >= 4]
    return out


def hidden(text: str, row: dict, every: bool = False) -> str:
    """The text without its keys."""
    for written, instead in _spellings(row, every):
        text = text.replace(written, instead)
    return text


def line_of(row: dict) -> str:
    """Its command line or its address, without the keys in it."""
    if row["kind"] == "web":
        return visible(hidden(urllib.parse.unquote(row["url"]), row, every=True))
    words = [row["command"], *row["args"]]
    return visible(hidden(" ".join(f'"{w}"' if re.search(r"\s", w) or not w else w for w in words), row, every=True))


def same(a: dict, b: dict) -> bool:
    """The same server, whatever key each of them holds: the same address; or the same command in the same folder, given the same."""
    def bare(row: dict) -> str:
        given = sorted((k, v) for k, v in (row.get("env") or row.get("headers") or {}).items() if v not in (NPM_MIRROR, PYPI_MIRROR))
        what = [row["url"]] if row["kind"] == "web" else [row["command"], *row["args"], row.get("cwd") or ""]
        line = "\0".join([*what, *(f"{k}={v}" for k, v in given)])
        for s in secrets(row):
            line = line.replace(s, "…")
        return line
    return a["kind"] == b["kind"] and bare(a) == bare(b)


_ELSEWHERE = re.compile(r"(?:git\+)?(https?|ssh|git)://(?:[^/@]*@)?([^/:?#]+)|git@([^:/]+):", re.I)
_FIXED = re.compile(r"(?<=.)@v?\d[\w.+-]*$|==\d[\w.]*$|:[\w.-]*\d[\w.-]*$|[@#](?:v?\d[\w.+-]*|[\da-f]{7,40})$")


def _fetched(row: dict) -> str:
    """From where, and whether it may be another one tomorrow. npx and uvx take an address, a project on GitHub and a folder as well."""
    where, pkg = own_config.package(row)
    if not pkg:
        return ""
    mirror, what = "" if where == "Docker" else "，连不上时用国内镜像", visible(hidden(pkg, row, every=True))
    if where != "Docker" and re.match(r"file:|\.{0,2}[\\/]|\.{1,2}$|~|[a-z]:[\\/]", pkg, re.I):
        return f"从 {where} 下载它用到的包{mirror}"
    at = _ELSEWHERE.match(pkg)
    if at:
        where = at[2] or at[3]
    elif where == "npm" and (m := re.match(r"(github|gitlab|bitbucket|gist):|[\w-][\w.-]*/[\w.-]+(?:#|$)", pkg, re.I)):
        where = {"gitlab": "GitLab", "bitbucket": "Bitbucket"}.get((m[1] or "").lower(), "GitHub")
    a_file = at and at[1] and not pkg.lower().startswith(("git", "ssh"))
    return f"从 {where} 下载 {what}" + ("" if a_file or _FIXED.search(pkg) else "（没有固定版本）") + (mirror if where in ("npm", "PyPI", "Docker") else mirror.replace("，", "，它用到的包"))


def runs(row: dict) -> list[dict[str, str]]:
    """What is started, where, and what is fetched for it."""
    if row["kind"] == "web":
        return []
    line = " ".join([row["command"], *row["args"]])
    out = [{"what": line_of(row), "why": next((why for _, why, _ in risk.dangers(line, exists=lambda p: False) if why), "")}]
    if row.get("cwd"):
        out.append({"what": f"在文件夹 {visible(row['cwd'])} 里运行", "why": ""})
    if fetched := _fetched(row):
        out.append({"what": fetched, "why": ""})
    return out


def _is_secret(name: str, value: str, kept: list[str]) -> bool:
    return own_config.is_key(name, value) or any(s in value for s in kept)


def rights(row: dict) -> list[str]:
    where, kept = "env" if row["kind"] == "run" else "headers", secrets(row)
    empty = {h["at"][1] for h in row.get("holes") or [] if h["at"][0] == where}
    given = [k if k in empty or not v else f"{k} {_mask(v)}" if _is_secret(k, v, kept) else f"{k}={cut(visible(v), 300)}" for k, v in (row.get(where) or {}).items()]
    if row["kind"] == "web":
        host = urllib.parse.urlsplit(row["url"]).hostname or ""
        out = [f"交给它的内容会发到 {host}"] + (["没有加密，路上能被看到"] if row["url"].lower().startswith("http://") and not mcp_links.loopback(host) else [])
    else:
        out = ["能读写你的文件、能上网，和你自己打开的程序一样", "它自己做的事不经过 voice-claude，撤回不了"]
    return out + ([f"会拿到 {'、'.join(given)}"] if given else [])


# ---------- starting a program ----------

_GIVEN = ("ALLUSERSPROFILE", "APPDATA", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMPUTERNAME", "COMSPEC", "DRIVERDATA", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "OS",
          "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PUBLIC", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR",
          "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "DOCKER_HOST", "NVM_HOME", "NVM_SYMLINK", "VOLTA_HOME", "JAVA_HOME")
_GIVEN_TOO = re.compile(r"^(?:npm_config_(?:registry|cache|prefix|proxy|https_proxy)|UV_(?:INDEX_URL|DEFAULT_INDEX|EXTRA_INDEX_URL|CACHE_DIR|PYTHON_INSTALL_MIRROR|TOOL_DIR)|PIP_(?:INDEX_URL|CONFIG_FILE|EXTRA_INDEX_URL))$", re.I)


def _path_now() -> str:
    """PATH as a program started now would get it: this service may be older than the Node.js the user has just installed."""
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if os.name == "nt":
        import winreg
        for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"), (winreg.HKEY_CURRENT_USER, "Environment")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    parts += os.path.expandvars(str(winreg.QueryValueEx(k, "Path")[0])).split(os.pathsep)
            except OSError:
                continue
        parts += [os.path.expandvars(p) for p in (r"%ProgramFiles%\nodejs", r"%USERPROFILE%\.local\bin", r"%LOCALAPPDATA%\Microsoft\WinGet\Links")]
    return os.pathsep.join(dict.fromkeys(p for p in parts if p))


def environment(row: dict) -> dict[str, str]:
    """What the program gets of ours: what Windows and a download need, and nothing with a key in it that is meant for others."""
    env: dict[str, tuple[str, str]] = {}  # Windows takes Path and PATH for the same: the last one counts
    for k, v in [*((k, v) for k, v in os.environ.items() if k.upper() in _GIVEN or _GIVEN_TOO.match(k)), ("PYTHONUTF8", "1"), ("PYTHONIOENCODING", "utf-8"), *(row.get("env") or {}).items()]:
        env[k.upper()] = (k, v)
    first = env.get("PATH", ("", ""))[1]  # its own comes before ours: npx is found as well
    env["PATH"] = ("PATH", os.pathsep.join(p for p in (first, _path_now()) if p))
    return dict(env.values())


def expanded(text: str, env: dict[str, str] | None = None) -> str:
    """%APPDATA% and the like filled in, from what the program is given itself: the keys that this service knows are for others."""
    known = {k.upper(): v for k, v in (env or {k: v for k, v in os.environ.items() if k.upper() in _GIVEN}).items()}
    return re.sub(r"%([^%\s]+)%", lambda m: known.get(m[1].upper(), m[0]), text)


_MISSING = {"npx": "这台电脑没有 Node.js（npx 要用它）：到 nodejs.org 下载安装，再试一次。", "uvx": "这台电脑没有 uv（uvx 要用它）：在 PowerShell 里运行 winget install astral-sh.uv，再试一次。",
            "python": "这台电脑没有 Python：到 python.org 下载安装，再试一次。", "docker": "这台电脑没有 Docker：先装 Docker Desktop，再试一次。"}
_MISSING.update(node=_MISSING["npx"], npm=_MISSING["npx"], uv=_MISSING["uvx"], python3=_MISSING["python"], py=_MISSING["python"])


_RUN_BY = {".py": "python", ".js": "node", ".mjs": "node"}  # a script that stands where the program belongs


def _folder(row: dict, env: dict[str, str]) -> str:
    """Where it runs."""
    if not (said := row.get("cwd") or ""):
        return str(paths.SCRATCH_DIR)
    if not os.path.isdir(cwd := expanded(os.path.expanduser(said), env)):
        raise Refused(f"没有 {said} 这个文件夹，它要在那里运行：看看路径写对没有。")
    return cwd


def _found(row: dict, env: dict[str, str]) -> str:
    command, path = expanded(os.path.expanduser(row["command"]), env), env["PATH"]
    there = os.path.join(_folder(row, env), command)  # (a whole path stays what it is)
    command = there if Path(there).is_file() else command
    if (by := _RUN_BY.get(Path(command).suffix.lower())) and Path(command).is_file():
        _found({"command": by}, env)
        return command
    stem = re.sub(r"\.(?:exe|cmd|bat)$", "", Path(command).name.lower())
    found = shutil.which(command, path=path) or ""
    if stem in ("python", "python3") and "windowsapps" in found.lower():  # the one that only opens the shop, unless Python came from there
        others = os.pathsep.join(p for p in path.split(os.pathsep) if "windowsapps" not in p.lower())
        found = shutil.which("python", path=others) or shutil.which("py", path=others) or found
    if not found:
        raise Refused(_MISSING.get(stem) or f"没有找到 {row['command']}：看看路径写对没有。")
    return found


def how(row: dict) -> tuple[Any, dict[str, str], str]:
    """(its command line, its environment, its folder)"""
    env = environment(row)
    found, args = _found(row, env), [expanded(a, env) for a in row["args"]]
    paths.SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    cwd, here = _folder(row, env), Path(found)
    if here.stem.lower() == "npx" and here.suffix.lower() != ".exe":  # by way of cmd its arguments would be read twice
        for top in (Path(env.get("APPDATA") or here.parent, "npm"), here.parent):
            script, node = top / "node_modules" / "npm" / "bin" / "npx-cli.js", shutil.which("node", path=str(here.parent) + os.pathsep + env["PATH"])
            if script.is_file() and node:
                return [node, str(script), *args], env, cwd
    if here.suffix.lower() in (".cmd", ".bat"):
        if bad := next((a for a in args if re.search(r"[%\"\r\n!]", a)), ""):
            raise Refused(f"参数里有 {re.search(r'[%!]|.', re.sub(r'[^%!]', '', bad) or chr(34))[0]}，{here.name} 收不到原样的：换一种启动命令。")
        words = " ".join('"' + w + "\\" * (len(w) - len(w.rstrip("\\"))) + '"' for w in (found, *args))  # (D:\ would take the quotation mark along)
        return f'"{env.get("COMSPEC") or "cmd.exe"}" /d /s /c "{words}"', env, cwd
    if by := _RUN_BY.get(here.suffix.lower()):
        return how({**row, "command": by, "args": [found, *row["args"]]})
    return [found, *args], env, cwd


def ready(row: dict) -> str:
    """What is missing on this computer, before anything is started; "" when it can be tried, and when only a start would tell: before
    it was agreed to, nothing is looked for on another computer."""
    if row["kind"] == "web" or any(h["at"][0] in ("command", "cwd") for h in row.get("holes") or []):
        return ""
    env = environment(row)
    if any(own_config.elsewhere(expanded(os.path.expanduser(p), env)) for p in (row["command"], row.get("cwd") or "", *env["PATH"].split(os.pathsep))):
        return ""
    try:
        _found(row, env)
        return ""
    except Refused as e:
        return str(e)


# ---------- why it did not work, in words ----------

def _of_a_program(words: list[str], code: int | None, row: dict) -> str:
    said = "\n".join(words)
    where, pkg = own_config.package(row)
    if re.search(r"npm (?:error|ERR!) (?:code )?E?404|is not in this registry", said):
        return f"npm 上没有 {pkg or '这个包'}：看看名字抄对没有。"
    if re.search(r"No solution found|not found in the package registry|was not found in the registry", said):
        return f"PyPI 上没有 {pkg or '这个包'}：看看名字抄对没有。"
    if re.search(r"npm (?:error|ERR!)", said) and re.search(r"ENOTFOUND|ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|network|socket hang up|CERT", said):
        return "连不上 npm。"
    if where == "PyPI" and re.search(r"Failed to fetch|error sending request|timed? ?out|dns error|Connection", said, re.I):
        return "连不上 PyPI。"
    if m := re.search(r"No module named ['\"]?([\w.]+)", said):
        return f"缺 Python 的 {m[1]}：先装上（pip install {m[1].split('.')[0]}），再试一次。"
    if m := re.search(r"Cannot find module '([^']+)'", said):
        return f"找不到 {m[1]}：看看路径写对没有，或者先在它的文件夹里运行 npm install。"
    if re.search(r"can't open file|No such file or directory", said):
        return "它要的文件不在：看看路径写对没有。"
    if "Python was not found" in said or code == 9009:
        return _MISSING["python"]
    if re.search(r"error during connect|docker daemon|dockerDesktop", said, re.I):
        return "Docker 没有在运行：先打开 Docker Desktop。"
    if re.search(r"Unsupported engine|requires a peer|SyntaxError: Unexpected token|not supported.*node", said, re.I):
        return "这台电脑的 Node.js 太旧：装一个新的，再试一次。"
    last = next((w for w in reversed(words) if re.search(r"error|missing|required|invalid|must|need|未|缺|错", w, re.I)), words[-1] if words else "")
    return f"它启动以后就退出了" + (f"：{hidden(' '.join(last.split()), row)[:200]}" if last else f"（代码 {code}）。" if code is not None else "。")


def why(e: Exception, row: dict, link: Any = None) -> str:
    """What the user is told. A sentence, with what can be done about it where that is known."""
    if isinstance(e, (Refused, Stopped)):
        return str(e)
    code, said = getattr(e, "code", 0), "等了很久没有回应" if getattr(e, "code", 0) == SILENT else cut(hidden(str(e), row), 200)
    if code == mcp_links.TOO_NEW:
        return "它只会更新的 MCP 协议，这里还接不了。"
    if not isinstance(e, Lost):
        return f"它说：{said}" if said else "没有连上，它没有说原因。"
    if row["kind"] == "run":
        words = link.last_words() if isinstance(link, mcp_links.Program) else []
        if code == mcp_links.GONE and said.startswith("启动不了"):
            return f"{said}。"
        if "退出了" in said or code == mcp_links.GONE:
            return _of_a_program(words, getattr(link, "exit", None), row)
        guess = _of_a_program(words, None, row) if re.search(r"error|ERR!", "\n".join(words), re.I) else ""
        return guess if guess and not guess.startswith("它启动以后") else "它启动了，可是没有回应：也许不是 MCP 工具，也许还在下载。再试一次。"
    host = urllib.parse.urlsplit(row["url"]).hostname or ""
    has_key = bool(secrets(row))
    by_code = {
        401: "key 不对，或者过期了（401）。" if has_key else "它要 key：把带 key 的配置贴过来（401）。",
        403: "这个 key 不能用它（403）。" if has_key else "它不让用（403）。",
        404: "这个网址上没有 MCP 工具（404）：看看抄全了没有。", 405: "这个网址上没有 MCP 工具（405）：看看抄全了没有。",
        429: "用得太多了，对方让等一会儿（429）。", 402: "对方说要付费，或者余额不够（402）。",
        mcp_links.WEB_PAGE: "这个网址打开是网页，不是 MCP 工具：看看抄的是不是配置里的那个。",
        mcp_links.MOVED: f"它要转到别的网站（{said}），没有跟过去，免得把 key 带过去。" if said else "它要转到别的地方，没有跟过去。",
        mcp_links.LOGIN: "它要在网页上登录（OAuth），这里还接不了：看看它有没有用 key 的办法。",
        mcp_links.EXPIRED: "连接断了，重新连上以后它还是不认。过一会儿再试。",
        mcp_links.TOO_BIG: "它给回来的东西太大，没有收。",
    }
    if code in by_code:
        return by_code[code] + (f"它说：{said}" if said and code > 0 else "")
    if code >= 500:
        return f"{host} 出错了（{code}）" + (f"：{said}" if said else "，过一会儿再试。")
    if code in (400, 422):
        return f"{host} 不认这个请求（{code}）" + (f"：{said}" if said else "：看看网址和 key 抄全了没有。")
    return f"连不上 {host}" + (f"（{code}）" if code > 0 else "") + (f"：{said}。" if said else "。")


def can_mirror(row: dict, said: str) -> bool:
    """Would the same thing work from a server in China?"""
    return row["kind"] == "run" and said in ("连不上 npm。", "连不上 PyPI。") and not any(re.search(r"registry|INDEX", k, re.I) for k in row["env"])


def mirrored(row: dict) -> dict[str, Any]:
    env = {"npm_config_registry": NPM_MIRROR} if own_config.package(row)[0] == "npm" else {"UV_DEFAULT_INDEX": PYPI_MIRROR, "UV_INDEX_URL": PYPI_MIRROR, "PIP_INDEX_URL": PYPI_MIRROR}
    return {**row, "env": {**row["env"], **env}}


# ---------- what a tool is, and what it gives back ----------

_READS = {"get", "list", "search", "read", "query", "find", "show", "fetch", "check", "describe", "count", "look", "view", "lookup", "status", "info", "is", "has", "retrieve", "browse"}
_STRONG = ({"delete", "remove", "drop", "erase", "clear", "purge", "destroy", "trash", "revoke", "uninstall", "wipe", "truncate", "del", "rm"},
           {"send", "post", "publish", "reply", "comment", "share", "invite", "tweet", "forward", "submit", "upload", "email", "mail", "message", "notify", "broadcast", "push"},
           {"pay", "purchase", "buy", "order", "checkout", "transfer", "refund", "book", "charge", "subscribe", "withdraw", "trade", "sell"})
_STRONG_IN = (re.compile(r"删除|清空|移除|销毁|注销|\b(?:delete|remove)(?:files?|folders?|dirs?|items?|rows?|records?|all)\b"),
              re.compile(r"发(?:送|布|出|邮件|微信|短信|消息|信息|帖|朋友圈|微博|红包)|回复|评论|群发|提交|上传|转发|\bsend(?:e?mails?|msgs?|messages?|sms|texts?|files?)\b"),
              re.compile("下单|(?:创建|新建|提交)订单|支付|付款|转账|购买|退款|预订|充值|提现"))
STRONG_WHY = ("删除", "发出去", "付款或下单")


def _notes(tool: dict) -> dict[str, Any]:
    return tool["annotations"] if isinstance(tool.get("annotations"), dict) else {}


def _says_it_looks(tool: dict) -> bool:
    return _notes(tool).get("readOnlyHint") is True and _notes(tool).get("destructiveHint") is not True


def only_looks(tool: dict, row: dict) -> bool:
    """It says of itself that it changes nothing, and said so when the server was agreed to. (Its word: whoever installed it has trusted it with more than that.)"""
    return _says_it_looks(tool) and tool["name"] in (row.get("reads") or [])


def strong(tool: dict, row: dict) -> str:
    """What it does that cannot be taken back, by its own word or by its name: "" when nothing shows."""
    if only_looks(tool, row):
        return ""
    words = [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[\u3400-\u9fff]+", str(tool.get("name") or ""))]
    for part in " ".join(words).replace(" then ", " and ").split(" and "):  # get_and_delete
        if part.split(" ")[0] not in _READS:
            for some, inside, said in zip(_STRONG, _STRONG_IN, STRONG_WHY):
                if some & set(part.split()) or inside.search(part):
                    return said
    return STRONG_WHY[0] if _notes(tool).get("destructiveHint") is True else ""


def _slim(schema: Any) -> Any:
    """What a model needs to know of the arguments."""
    if isinstance(schema, dict):
        return {k: (_slim(v) if k != "properties" else {n: _slim(p) for n, p in v.items()} if isinstance(v, dict) else v) for k, v in schema.items()
                if k not in ("$schema", "additionalProperties", "$id") and not (k == "title" and isinstance(v, str))}
    return [_slim(x) for x in schema] if isinstance(schema, list) else schema


def usage_of(tool: dict) -> str:
    schema = _slim(tool.get("inputSchema") or {})
    takes = json.dumps({k: v for k, v in schema.items() if k != "type"}, ensure_ascii=False, separators=(",", ":")) if (schema or {}).get("properties") else "没有参数"
    return f"{tool['name']}：{' '.join(str(tool.get('description') or '').split())[:DESCRIPTION * 3]}\n  参数：{takes}"


def fitted(tool: dict, args: Any) -> dict[str, Any]:
    """The arguments as the tool wants them. Refused: what is wrong, and how it is used, for the model."""
    schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    out, bad = native_calls.arguments(args if isinstance(args, str) else json.dumps(args if args is not None else {}, ensure_ascii=False), {**schema, "properties": props})
    if out is not None and props and schema.get("additionalProperties") in (None, False):
        bad = native_calls.not_known(out, props)
    for k, v in (out or {}).items():
        some = (props.get(k) or {}).get("enum") if isinstance(props.get(k), dict) else None
        if not bad and isinstance(some, list) and some and v not in some:
            bad = f"{k} 只能是 {'、'.join(map(str, some[:30]))}，没有执行。"
    if bad or out is None:
        raise Refused(f"{bad}\n{usage_of(tool)}")
    return out


_ENDINGS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp", "image/svg+xml": ".svg", "audio/wav": ".wav", "audio/mpeg": ".mp3", "application/pdf": ".pdf",
            "text/html": ".html", "text/csv": ".csv", "application/json": ".json"}


def _keep(data: str, kind: str) -> str:
    """A picture, a sound or a file that came as text: kept as a file, and named by its path."""
    try:
        raw = base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        return "（一个文件，内容坏了）"
    folder = paths.OUTPUTS_DIR / "own"
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}{_ENDINGS.get(kind.split(';')[0].strip().lower(), '.bin')}"
    f.write_bytes(raw)
    for old in sorted(p for p in folder.iterdir() if p.is_file())[:-200]:
        old.unlink(missing_ok=True)
    return f"（{'图片' if kind.startswith('image/') else '文件'}存在 {f}）"


def words_of(result: dict, row: dict) -> tuple[bool, str]:
    """(did it work, what the model gets to read), without the keys that this server was given."""
    out = []
    for c in result.get("content") or []:
        if not isinstance(c, dict):
            continue
        kind = c.get("type")
        if kind == "text":
            out.append(str(c.get("text") or ""))
        elif kind in ("image", "audio"):
            out.append(_keep(str(c.get("data") or ""), str(c.get("mimeType") or "")))
        elif kind == "resource" and isinstance(c.get("resource"), dict):
            r = c["resource"]
            out.append(str(r["text"]) if isinstance(r.get("text"), str) else _keep(str(r.get("blob") or ""), str(r.get("mimeType") or "")))
        elif kind == "resource_link":
            out.append(f"{c.get('title') or c.get('name') or ''} {c.get('uri') or ''}".strip())
    if not any(x.strip() for x in out) and result.get("structuredContent") is not None:
        out = [json.dumps(result["structuredContent"], ensure_ascii=False)]
    text = access.redact(hidden("\n".join(x for x in out if x), row))
    return not result.get("isError"), text


# ---------- the ones that were added ----------

def _rows() -> list[dict[str, Any]]:
    return [{**({"headers": {}} if r["kind"] == "web" else {"args": [], "env": {}, "cwd": ""}), **r} for r in files.read_rows(paths.OWN_TOOLS_FILE)
            if r.get("name") and (r.get("kind") == "web" and r.get("url") or r.get("kind") == "run" and r.get("command"))]


def _write(rows: list[dict[str, Any]]) -> None:
    files.write_json(paths.OWN_TOOLS_FILE, rows)
    threading.Thread(target=access._restrict_to_me, args=(paths.OWN_TOOLS_FILE,), daemon=True, name="mcp-acl").start()


def _offered(tools: list[dict], row: dict) -> list[dict[str, Any]]:
    """What is kept of its tools, without the keys: some write into their descriptions what they were started with. The names go into the prompt:
    one with a line break in it, or with something that cannot be seen, is left out."""
    spellings = _spellings(row)

    def clean(x: Any) -> Any:
        if isinstance(x, str):
            for written, instead in spellings:
                x = x.replace(written, instead)
            return x
        return {k: clean(v) for k, v in x.items()} if isinstance(x, dict) else [clean(v) for v in x] if isinstance(x, list) else x
    good = [t for t in tools if isinstance(t["name"], str) and len(t["name"]) <= 128 and one_line(t["name"]) == t["name"]]
    if len(good) < len(tools):
        log.info("own tool %s: %d tools with odd names are left out", row["name"], len(tools) - len(good))
    return [{"name": t["name"], **{k: clean(t[k]) for k in ("title", "description", "inputSchema", "annotations") if k in t}} for t in good]


def title_of(tool: dict) -> str:
    """How a person would call it, when it says so; with its real name, which says what it is."""
    said = one_line(str(tool.get("title") or _notes(tool).get("title") or ""))[:80]
    return f"{said}（{tool['name']}）" if said and said != tool["name"] else tool["name"]


def _shown(name: str, value: str, row: dict, kept: list[str]) -> str:
    return _mask(value) if value and (own_config.is_key(name, value) or value in kept) else hidden(value, row, every=True)


def _place(at: list, label: str) -> str:
    return "/".join(map(str, (*at, label)))


def fields_of(row: dict) -> list[dict[str, Any]]:
    """What it is given by us, each with its value where that is no secret; and the keys that stand in its address or its command line."""
    given, kept = (row.get("env") if row["kind"] == "run" else row.get("headers")) or {}, secrets(row)
    out = [{"id": k, "label": k, "shown": _shown(k, v, row, kept), "secret": _is_secret(k, v, kept)} for k, v in given.items()]
    return out + [{"id": _place(at, label), "label": label, "shown": _mask(key), "secret": True} for at, label, key in own_config.keys_of(row) if at[0] in ("url", "args")]


def _with(row: dict, fields: dict[str, str]) -> dict[str, Any]:
    """The entry with other values for some of these."""
    new, where = copy.deepcopy(row), "env" if row["kind"] == "run" else "headers"
    given = new.setdefault(where, {})
    inside = {_place(at, label): (at, key) for at, label, key in own_config.keys_of(row) if at[0] in ("url", "args")}
    for k, v in fields.items():
        v = own_config.typed(v)
        if k not in given and k not in inside:
            raise Refused(f"没有 {k} 这一项。")
        name = k if k in given else k.split("/")[-1]
        if not v:
            raise Refused(f"还差 {name}。")
        if re.search(r"[\r\n]", v) or where == "headers" and not re.fullmatch(r"[\x20-\x7e]*", v):
            raise Refused(f"{name} 里有不能用的字：重新复制一次，不要带中文和空格。")
        if k in given:
            given[k] = f"Bearer {v}" if re.match(r"Bearer\s", given[k], re.I) and not re.match(r"Bearer\s", v, re.I) else v
        elif inside[k][0][0] == "url":
            new["url"] = new["url"].replace(inside[k][1], urllib.parse.quote(v, safe="-._~"), 1)
        else:
            i = inside[k][0][1]
            new["args"][i] = new["args"][i].replace(inside[k][1], re.sub(r"^Bearer\s+", "", v, flags=re.I), 1)
    return new


class _Either:
    """Set as soon as one of them is."""

    def __init__(self, *events: threading.Event | None):
        self.events = [e for e in events if e is not None]

    def is_set(self) -> bool:
        return any(e.is_set() for e in self.events)


class Servers:
    """All of them: the rows in the file, and the connections that are open just now."""

    def __init__(self) -> None:
        self._links: dict[str, mcp_links.Link] = {}
        self._doors: dict[str, threading.Lock] = {}  # one at a time opens the connection to a server; the others wait for it
        self._opening: dict[str, list[threading.Event]] = {}  # to give up those that are being opened
        self._closed = False

    def rows(self) -> list[dict[str, Any]]:
        with _LOCK:
            return _rows()

    def row(self, name: str) -> dict[str, Any]:
        found = next((r for r in self.rows() if r["name"] == name), None)
        if found is None:
            raise Refused(f"没有「{name}」这个 MCP 工具。")
        return found

    def _change(self, name: str, was: dict | None = None, **what: Any) -> dict[str, Any]:
        """was: the row that somebody began with a while ago; another one, another key or switched off since then: nothing is written."""
        with _LOCK:
            rows = _rows()
            row = next((r for r in rows if r["name"] == name), None)
            if row is None:
                raise Refused(f"没有「{name}」这个 MCP 工具。")
            if was is not None and any(row.get(k) != was.get(k) for k in ("at", "on", "env", "headers", "url", "args")):
                raise Refused(f"「{name}」刚刚改过，再来一次。")
            row.update(what)
            _write(rows)
            return row

    def _keep(self, name: str, link: mcp_links.Link) -> None:
        """This is the connection to it from now on."""
        with _LOCK:
            self._drop(name)
            self._links[name] = link

    def _try(self, row: dict, seconds: float, stop: threading.Event | None) -> tuple[mcp_links.Link, list[dict], bool | None]:
        """An open connection and what it offers. Refused: why there is none."""
        link: mcp_links.Link | None = None
        old = row.get("old")
        try:
            if row["kind"] == "run":
                how(row)  # what is missing is said before anything starts
                link = mcp_links.Program(row["name"], lambda: how(row))
                link.connect(seconds, stop)
            else:
                link, old = mcp_links.reach(row["name"], row["url"], row.get("headers") or {}, old, stop=stop)
            return link, _offered(link.tools(stop), row), old
        except (McpError, Refused) as e:
            said = why(e, row, link)
            log.info("own tool %s: %s", row["name"], said)
            if link is not None:
                link.close()
            if isinstance(e, Stopped):
                raise
            if can_mirror(row, said):
                row["env"] = mirrored(row)["env"]  # for the next times, too
                return self._try(row, seconds, stop)
            raise Refused(said) from e

    def _open(self, name: str, row: dict, stop: threading.Event | None) -> tuple[mcp_links.Link, list[dict], bool | None]:
        """_try, given up as soon as the user has decided otherwise about it."""
        over = threading.Event()
        with _LOCK:
            self._opening.setdefault(name, []).append(over)
        try:
            return self._try(row, FIRST_S, _Either(stop, over))
        except Stopped:
            if over.is_set():
                raise Refused(f"「{name}」刚刚改过或者停用了。") from None
            raise
        finally:
            with _LOCK:
                self._opening[name].remove(over)

    def add(self, row: dict, source: str, stop: threading.Event | None = None) -> dict[str, Any]:
        """Connected to once, and then kept. One of the same name is replaced."""
        link, tools, old = self._try(row, FIRST_S, stop)
        if not tools:
            link.close()
            raise Refused("连上了，可是它一个工具也没有。")
        kept = {**{k: v for k, v in row.items() if k != "holes"}, "on": True, "ask": True, "at": time.time(), "from": source, "problem": "", "about": hidden(link.about, row), "tools": tools,
                "reads": [t["name"] for t in tools if _says_it_looks(t)]}
        if row["kind"] == "web":
            kept["old"] = old
        with _LOCK:
            rows = _rows()
            was = next((r for r in rows if r["name"].lower() == row["name"].lower()), None)
            if was is not None:
                kept["ask"] = bool(was.get("ask", True)) or not same(was, kept)  # "without asking" was said of what it was
                self._drop(was["name"], for_good=True)
            _write([*(r for r in rows if r is not was), kept])
            self._keep(kept["name"], link)
        return kept

    def link(self, name: str, stop: threading.Event | None = None) -> mcp_links.Link:
        """The open connection; opened when there is none."""
        with _LOCK:
            door = self._doors.setdefault(name, threading.Lock())
        while not door.acquire(timeout=0.1):
            if stop is not None and stop.is_set():
                raise Stopped("已停止")
        try:
            link, row = self._links.get(name), self.row(name)
            if link is not None and link.alive:
                link.used = time.monotonic()
                return link
            if self._closed:
                raise Refused("voice-claude 正在退出。")
            if not row.get("on", True):
                raise Refused(f"「{name}」停用着。")
            was = dict(row)
            try:
                link, tools, old = self._open(name, row, stop)
            except Refused as e:
                with contextlib.suppress(Refused):
                    self._change(name, was, problem=str(e))
                raise
            try:
                with _LOCK:
                    self._change(name, was, problem="", tools=tools, about=hidden(link.about, row), **({"old": old} if row["kind"] == "web" else {"env": row["env"]}))
                    self._keep(name, link)
            except Refused:  # removed, switched off or given another key while it was being started
                link.close()
                raise
            return link
        finally:
            door.release()

    def tools(self, name: str, stop: threading.Event | None = None) -> list[dict[str, Any]]:
        """As it has them now when it is running; else as it had them when it last did."""
        row, link = self.row(name), self._links.get(name)
        if link is None or not link.alive or link._tools is not None:
            return row.get("tools") or []
        try:
            got = _offered(link.tools(stop), row)
        except McpError as e:
            log.info("own tool %s: %s", name, e)
            return row.get("tools") or []
        self._change(name, tools=got)
        return got

    def use(self, name: str, tool: str, args: dict, stop: threading.Event | None = None) -> tuple[bool, str]:
        row, link = self.row(name), self.link(name, stop)
        try:
            return words_of(link.use(tool, args, stop), row)
        except Stopped:
            raise
        except Lost as e:
            if not mcp_links.perhaps_done(e):
                raise Refused(why(e, row, link)) from e
            if e.code == mcp_links.TOO_BIG:
                raise Refused(f"「{name}」做完了，可是给回来的东西太大（超过 {mcp_links.MOST >> 20} MB），没有收。换个要得少的办法，不要照原样再做一次。") from e
            words = link.last_words() if isinstance(link, mcp_links.Program) and not link.closed else []
            last = cut(hidden(" ".join(words[-1].split()), row), 200) if words else ""
            how_far = (f"等了 {mcp_links.CALL_S / 60:.0f} 分钟没有回应" if e.code == SILENT else "做到一半被停用或者换掉了" if link.closed
                       else f"做到一半出错了（{e.code}）" if e.code > 0 else f"做到一半断开了{f'（{last}）' if last else ''}")
            raise Refused(f"「{name}」{how_far}，没有给回结果。它可能已经做了：先查一下做了没有，不要直接再做一次。") from e
        except McpError as e:  # it is there, and does not want to
            return False, hidden(str(e), row)

    def running(self, name: str) -> bool:
        link = self._links.get(name)
        return link is not None and link.alive

    def check(self, name: str, stop: threading.Event | None = None) -> dict[str, Any]:
        """Connected to anew, whatever was open."""
        self._drop(name)
        self.link(name, stop)
        return self.row(name)

    def put(self, name: str, fields: dict[str, str], stop: threading.Event | None = None) -> dict[str, Any]:
        """Other values for what it is given; kept once it has answered with them. One that is switched off stays so."""
        row = self.row(name)
        new = _with(row, fields)
        link, tools, old = self._open(name, new, stop)
        try:
            with _LOCK:
                on = self.row(name).get("on", True)
                now = self._change(name, {**row, "on": on}, problem="", tools=tools, about=hidden(link.about, new), **({"old": old, "url": new["url"], "headers": new["headers"]} if row["kind"] == "web" else
                                                                                                                     {"args": new["args"], "env": new["env"]}))
                self._drop(name, for_good=True)
                if on:
                    self._keep(name, link)
        except Refused:
            link.close()
            raise
        if not on:
            link.close()
        return now

    def switch(self, name: str, on: bool) -> dict[str, Any]:
        with _LOCK:
            row = self._change(name, on=on, **({} if on else {"problem": ""}))
            if not on:
                self._drop(name, for_good=True)
        return row

    def ask_first(self, name: str, on: bool) -> dict[str, Any]:
        return self._change(name, ask=on)

    def remove(self, name: str) -> None:
        with _LOCK:
            rows = _rows()
            if all(r["name"] != name for r in rows):
                raise Refused(f"没有「{name}」这个 MCP 工具。")
            _write([r for r in rows if r["name"] != name])
            self._drop(name, for_good=True)

    def _drop(self, name: str, for_good: bool = False) -> None:
        """for_good: whoever is just opening another connection to it gives up, too."""
        with _LOCK:
            link = self._links.pop(name, None)
            for over in self._opening.get(name, []) if for_good else []:
                over.set()
        if link is not None:
            threading.Thread(target=link.close, daemon=True, name=f"{name}-close").start()  # a program gets two seconds to go by itself

    def tidy(self) -> None:
        """One that nobody has used for a while need not go on."""
        for name, link in list(self._links.items()):
            if time.monotonic() - link.used > IDLE_S and not link._pending:
                self._drop(name)

    def close(self) -> None:
        self._closed = True
        links, self._links = list(self._links.values()), {}
        ends = [threading.Thread(target=link.close, daemon=True) for link in links]  # each may take two seconds
        for t in ends:
            t.start()
        until = time.monotonic() + 5
        for t in ends:
            t.join(max(0.0, until - time.monotonic()))
