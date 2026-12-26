"""How voice-claude reaches Claude ("接入"): either the user's own, logged-in Claude Code (subscription) or an
Anthropic API key. Keys live in ~/.voice-claude/auth.json (this user only, never in the repo).

voice-claude never implements a claude.ai login itself (docs/architecture.md).
A subscription is used only by running the user's own Claude Code CLI; an API key is handed to Claude Code
through ANTHROPIC_API_KEY. Users without Claude Code installed get the copy bundled with the claude-agent-sdk
package."""
from __future__ import annotations

import getpass
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import files, network, paths, testing
from .mcp_links import loopback

log = logging.getLogger(__name__)

API_KEY_ENV = "ANTHROPIC_API_KEY"
CREATE_NO_WINDOW = 0x08000000
METHODS = {"api_key": "API key", "subscription": "Claude 订阅（自己的 Claude Code）", "none": "还没接入",
           "deepseek_key": "DeepSeek API key", "openai_key": "OpenAI API key"}


@dataclass
class AccessStatus:
    ok: bool
    method: str  # "api_key" | "subscription" | "none"
    message: str  # spoken / shown to the user
    claude: str = ""  # path of the Claude Code program that will be used
    account: str = ""  # e-mail / subscription type for the subscription method; masked key for api_key
    provider: str = "claude"  # who answers: claude / deepseek / kimi / openai
    provider_name: str = ""
    model: str = ""  # the model id lines on this provider use

    def as_dict(self) -> dict:
        return asdict(self)


# ---------- the key file ----------

def load_auth(path: Path | None = None) -> dict:
    path = path or paths.AUTH_FILE
    try:
        d = json.loads(files.read_text(path))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _restrict_to_me(path: Path) -> None:
    """Windows: remove inherited permissions, grant only this user. Best effort (the home dir is private anyway)."""
    try:
        user = getpass.getuser()
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW, timeout=10)
    except Exception:
        log.debug("could not tighten permissions on %s", path, exc_info=True)


def save_auth(data: dict, path: Path | None = None) -> None:
    path = path or paths.AUTH_FILE
    files.write_json(path, data)
    # Every save: the replacement file comes with the folder's inherited permissions. icacls can take seconds, so
    # it runs off the caller's thread (the access page must not hang on "保存"); the folder is the user's own.
    threading.Thread(target=_restrict_to_me, args=(path,), daemon=True, name="auth-acl").start()


# what looks like a key, in a tool's arguments, its output or a file (in JSON a line break before it is \n, in letters)
KEYS = re.compile(r"(?:\b|(?<=\\[nrt]))(sk-(?:ant-|proj-)?|ghp_|gho_|github_pat_|xox[abp]-|AKIA|AIza)[A-Za-z0-9_\-]{12,}", re.ASCII)  # (是sk-…, too)


def redact(text: str) -> str:
    """Text on its way to a model or a file, without the keys saved here or set in the environment."""
    values = [v for v in load_auth().values() if isinstance(v, str)]
    values += [v for k, v in os.environ.items() if re.search(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)$", k, re.I)]
    for v in values:
        if len(v) >= 12 and v in text:
            text = text.replace(v, "（密钥，已隐藏）")
    return text


def mask(key: str) -> str:
    return f"…{key[-4:]}" if len(key) >= 8 else "…"


def valid_key_shape(key: str) -> bool:
    k = key.strip()
    return k.startswith("sk-ant-") and len(k) > 20 and " " not in k


def api_key() -> str:
    """The configured Anthropic key: auth.json first, then the environment (so {env:...} style use works too)."""
    return provider_key("claude")


# ---------- providers: who answers. Claude Code runs Claude, Codex a ChatGPT plan, our own engine (engine_native.py) the other API keys. ----------

DEEPSEEK_ANTHROPIC_URL = "https://api.deepseek.com/anthropic"
PROVIDER_ORDER = ("claude", "deepseek", "kimi", "openai")
CLAUDE_MODELS = {"opus": "opus", "sonnet": "sonnet", "fable": "claude-fable-5-2"}  # spoken name -> Claude Code model
GATEWAY_MIN_VERSION = "1.106.2"  # LiteLLM; far above the 1.82.7 / 1.82.8 supply-chain incident of March 2026


@dataclass
class Provider:
    id: str
    name: str
    key_name: str  # field in auth.json
    key_prefix: str  # what a key of theirs starts with
    key_hint: str
    base_url: str = ""  # Anthropic-compatible endpoint; "" = Anthropic itself
    model: str = ""  # what new lines (and the manager) use
    deep_model: str = ""  # Claude Code's opus slot
    small_model: str = ""  # Claude Code's haiku slot (titles, summaries, subagents)
    models: dict[str, str] = field(default_factory=dict)  # spoken name -> model id
    via: str = "direct"  # "direct" | "litellm" (the translation gateway for OpenAI-format providers)
    thinking: bool = True  # False -> MAX_THINKING_TOKENS=0: faster answers, which voice likes
    installed: bool = True  # engine / translation layer present
    install_hint: str = ""
    url: str = ""  # where to get a key
    host: str = ""  # the vendor's API host, for the cheap reachability probe ("" = do not probe)
    methods: tuple = ("key",)  # how this vendor can be reached: "login" (the user's own CLI login) and/or "key"
    login_command: str = ""  # what the access page's "登录…" button runs

    def as_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "model": self.model, "models": list(self.models),
                "model_ids": dict(self.models),
                "installed": self.installed, "install_hint": self.install_hint, "key_prefix": self.key_prefix,
                "url": self.url, "subscription": "login" in self.methods, "methods": list(self.methods),
                "login_command": self.login_command,
                "fields": [{"key": "api_key", "label": f"{self.name} API key", "secret": True, "hint": self.key_hint}]}


def _defaults() -> dict[str, Provider]:
    # Model ids per the vendors' own pages, December 2026.
    return {
        "claude": Provider("claude", "Claude（Anthropic）", "anthropic_api_key", "sk-ant-",
                           "sk-ant- 开头；有自己登录的 Claude Code 可以不填",
                           models=dict(CLAUDE_MODELS),
                           url="https://console.anthropic.com/settings/keys", methods=("login", "key"),
                           login_command="claude auth login"),
        "deepseek": Provider("deepseek", "DeepSeek（深度求索）", "deepseek_api_key", "sk-", "platform.deepseek.com 申请，sk- 开头",
                             base_url=DEEPSEEK_ANTHROPIC_URL, model="deepseek-flash", deep_model="deepseek-v4-pro",
                             small_model="deepseek-flash", models={"flash": "deepseek-flash", "pro": "deepseek-v4-pro"},
                             via="native", url="https://platform.deepseek.com/api_keys", host="api.deepseek.com"),
        # Per Moonshot's own guide: native OpenAI-compatible route works directly in China with zero Claude Code wrapper.
        # Overseas accounts: base_url = https://api.moonshot.ai/anthropic (or chat_url = https://api.moonshot.ai/v1/chat/completions).
        "kimi": Provider("kimi", "Kimi（月之暗面）", "kimi_api_key", "sk-", "platform.kimi.com（原 moonshot.cn）申请，sk- 开头",
                         base_url="https://api.moonshot.cn/anthropic", model="kimi-k3", deep_model="kimi-k3.1-pro",
                         small_model="kimi-k3.1-pro-highspeed",  # the k2 models are being switched off (December 2026)
                         models={"k3": "kimi-k3", "pro": "kimi-k3.1-pro", "fast": "kimi-k3.1-pro-highspeed"},
                         via="native", url="https://platform.kimi.com/console/api-keys", host="api.moonshot.cn"),
        "openai": Provider("openai", "GPT（OpenAI）", "openai_api_key", "sk-", "platform.openai.com 申请，sk- 开头",
                           model="gpt-6.1-sol", deep_model="gpt-6.1-sol", small_model="gpt-6-luna",
                           models={"sol": "gpt-6.1-sol", "luna": "gpt-6-luna", "astra": "gpt-6-astra"}, via="native",
                           url="https://platform.openai.com/api-keys", host="api.openai.com", methods=("login", "key"),
                           login_command="codex login"),  # login = the user's own Codex (ChatGPT plan) as the engine
    }


def vendor(pid: str, cfg=None) -> str:
    """The provider's short spoken name: "DeepSeek", not "DeepSeek（深度求索）"."""
    try:
        return provider_for(pid, cfg).name.split("（")[0].strip()
    except KeyError:
        return pid or "Claude"


# A request the vendor refused for a reason that waiting does not fix: retrying (Claude Code retries 401 ten times
# over three minutes) only keeps the user waiting in silence.
LASTING_API_STATUSES = {401, 402, 403}


# what native_api.py found out about an address of the user's own (a relay)
NO_OTHER_WAY = "no_responses_api"  # the model wants to be asked by an interface it does not have
WEB_PAGE = "web_page"  # it gives a page for people, not an answer


def out_of_credit(status: int, kind: str, raw: str) -> bool:
    """The account's money or quota is used up: waiting does not help. (Kimi answers so with 403 or 429 and the type
    exceeded_current_quota_error, OpenAI with 429 and insufficient_quota or credit_balance_exhausted.)"""
    low = f"{kind} {raw}".lower()
    return status == 402 or "余额" in raw or any(w in low for w in ("insufficient balance", "billing", "quota", "account balance", "credit_balance"))


def at_its_limit(kind: str) -> bool:
    """OpenAI: what the account, a project or the key may use up is used up; waiting does not help here either. (The type that
    comes with it may still be insufficient_quota.)"""
    return "spend_limit_exceeded" in kind or "usage_limit_exceeded" in kind


def words_refused(status: int, kind: str, raw: str) -> bool:
    """The vendor does not take the words themselves: sent again with the conversation they are refused again."""
    low = f"{kind} {raw}".lower()  # (a tool of the user's may be called ..._policy: that word counts only as a code)
    return status == 400 and ("_policy" in kind.lower() or any(w in low for w in ("content exists risk", "content_filter", "high risk", "content_policy", "invalid_prompt")))


def api_error_line(pid: str, status: int, kind: str = "", raw: str = "", method: str = "", retrying: bool = False,
                   cfg=None) -> str:
    """What the window shows and says when the vendor refuses a request: label, state, action. `kind` is Claude Code's
    word for it (authentication_failed, rate_limit, ...) or the vendor's error type, `raw` the text that came with it,
    `retrying` that it is being tried again."""
    v = vendor(pid, cfg)
    low = f"{kind} {raw}".lower()
    if at_its_limit(low):
        return f"{v} 的用量到了上限：在它的网站上调高后再说。"
    if out_of_credit(status, kind, raw):
        return f"{v} 余额不足，充值后再说。"
    if words_refused(status, kind, raw):
        return f"{v} 不收这段内容（内容审查），换个说法再试。"
    if status == 401 or "authentication" in low or "invalid api key" in low or "invalid x-api-key" in low:
        if pid in ("", "claude") and method != "api_key":
            return "Claude 登录失效：设置 → AI 服务商，重新登录。"
        return f"{v} 的 API key 无效：设置 → AI 服务商，换一个。"
    if NO_OTHER_WAY in kind:
        return f"{v} 这个模型要用新接口，你的中转站没有：换一个模型，或者换一家中转站。"
    if WEB_PAGE in kind:
        return f"{v} 的地址给回来的是网页，不是接口：看看配置里的 base_url，一般以 /v1 结尾。"
    if "misalignment_policy" in low:  # (not to be sent again by itself, and the conversation cannot go on there)
        return f"{v} 的安全审查停掉了这个对话：看看它做过什么，要接着做就开新对话。"
    if status == 403 and ("country" in low or "countries" in low):
        return f"{v} 在这个地区用不了：设置 → AI 服务商，换一家。"
    if not retrying and ("model_not_found" in low or status == 404 and "model" in low):  # (a relay says so too while it is busy)
        return f"{v} 没有这个模型，或者你的账号用不了它：换一个模型。"
    if status == 403 or "permission" in low:
        return f"{v} 拒绝了这个 API key：设置 → AI 服务商，换一个。"
    if status == 429 or "rate_limit" in low or "rate limit" in low:
        return f"{v} 限流了，正在重试。" if retrying else f"{v} 限流了：过一会儿再说。"
    if status >= 500 or "overloaded" in low or "server_error" in low:
        return f"{v} 服务器忙，正在重试。" if retrying else f"{v} 服务器忙：过一会儿再说。"
    if retrying:
        return f"{v} 出错了（{status or kind or '没有状态码'}），正在重试。"
    detail = " ".join(raw.split())[:80]
    return f"{v} 出错了：{detail}" if detail else f"{v} 出错了（{status or '没有状态码'}）。"


# The running translation gateway (voiceclaude/gateway.py) registers itself here so env_overrides can point
# Claude Code at it.
GATEWAY: Any = None


def venv_python() -> str:
    """This environment's console python.exe: the service runs under pythonw.exe, which returns at once with no output
    when pasted into a terminal."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        return str(exe.with_name("python.exe"))
    return str(exe)


def pip_install_hint() -> str:
    """The one install command, for THIS environment (a plain `pip install` in a terminal would install into the
    global Python and the page would keep saying 'install it')."""
    return f'"{venv_python()}" -m pip install "litellm[proxy]>={GATEWAY_MIN_VERSION}"'


def gateway_install_hint(problem: str) -> str:
    """A full sentence for the AI 服务商 page: the translation layer GPT's key route needs, and how to get it. The
    installer only adds a missing LiteLLM; an old or incomplete one needs the pip command."""
    if paths.LAUNCHER_PYTHON.exists():  # its Python has no pip
        return f"翻译层{problem}：用启动器装的这一份装不了它。去掉配置里的 via = \"litellm\"，OpenAI 的 key 可以直接用。"
    if problem == "还没装":
        return f"翻译层{problem}：再运行一次 install.bat --with-gpt，或在命令行运行 {pip_install_hint()}（装好不用重启）。"
    return f"翻译层{problem}：在命令行运行 {pip_install_hint()} 更新（装好不用重启）。"


def _vtuple(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.+-]", v)[:3])


def gateway_problem() -> str:
    """Why the translation layer cannot run: "" when LiteLLM's proxy is installed and new enough."""
    import importlib
    import importlib.metadata
    import importlib.util
    importlib.invalidate_caches()  # a package installed a minute ago must count without a restart
    if importlib.util.find_spec("litellm") is None:
        return "还没装"
    try:
        v = importlib.metadata.version("litellm")
    except importlib.metadata.PackageNotFoundError:
        v = "0"
    if _vtuple(v) < _vtuple(GATEWAY_MIN_VERSION):
        return f"装的版本太旧（{v}，要 {GATEWAY_MIN_VERSION} 以上）"
    if importlib.util.find_spec("uvicorn") is None or importlib.util.find_spec("fastapi") is None:
        return "装的不是 proxy 版（缺 fastapi / uvicorn）"
    return ""


def gateway_installed() -> bool:
    return not gateway_problem()


def gateway_endpoint() -> tuple[str, str] | None:
    """(base_url, token) of the running translation gateway, or None."""
    return GATEWAY.endpoint() if GATEWAY is not None else None


def known_provider(pid: str) -> bool:
    return pid in _defaults()


CLAUDE_URL, CHATGPT_URL = "https://api.anthropic.com", "https://chatgpt.com"  # where Claude Code and Codex go with a login of their own


def address(pid: str, cfg=None) -> tuple[str, bool]:
    """Where a provider's requests go, "" when Claude Code or Codex knows that itself; and whether they go by the proxy that is
    set in Windows (Claude Code goes by the environment only)."""
    p = provider_for(pid, cfg)
    if p.via == "native":
        from . import native_api
        return native_api.chat_url(pid, cfg), True
    own = p.base_url if urlsplit(p.base_url).hostname == p.host else ""
    return own or (f"https://{p.host}" if p.host else ""), p.via == "litellm"


def check_reach(pid: str, cfg=None) -> tuple[bool, str]:
    """Does a request get through to this provider? Else what is in the way, which shows here in seconds instead of after
    minutes of retries. (Claude's own route is not looked at: Claude Code handles its own endpoints.)"""
    url, windows = address(pid, cfg) if known_provider(pid) else ("", True)
    return network.check(url, vendor(pid, cfg), windows) if url else (True, "")


def tell_network(pid: str, cfg=None, method: str = "") -> tuple[bool, str]:
    """「查一下网络」: is the way to this provider open, and does it take the key? (Asked for the list of its models, which
    costs nothing.) method: how it is signed in to (AccessStatus)."""
    from . import native_api
    v, own_login = vendor(pid, cfg), method == "codex_login"
    url, windows = address(pid, cfg)
    if own_login or not url:
        url, windows = (CHATGPT_URL, True) if own_login else (CLAUDE_URL, False)
    network.look_anew()
    there, why = network.check(url, v, windows)
    if not there:
        return False, why
    via = network.way(url, windows)
    fine = f"连得上 {v}{f'（走代理 {via.address}）' if via.host else ''}"
    if own_login or provider_for(pid, cfg).via != "native":
        return True, f"{fine}。"
    if not provider_key(pid):
        return False, f"{fine}。还没填 API key：设置 → AI 服务商。"
    e = native_api.list_models(pid, cfg)
    if e is None:
        return True, f"{fine}，API key 能用。"
    if e.status <= 0:
        return False, f"网是通的，可是 {v} 没有回答：过一会儿再说。" if e.status == 0 else e.raw
    if e.status >= 500 or e.status in (401, 402) and "scope" not in e.raw.lower():  # (a key can be good for asking only)
        return False, "网是通的，" + api_error_line(pid, e.status, e.kind, e.raw, method=f"{pid}_key", cfg=cfg)
    return True, f"{fine}。"


def provider_for(pid: str, cfg=None) -> Provider:
    """The built-in description of a provider with the user's [providers.<id>] overrides applied."""
    p = _defaults()[pid]
    over = dict((getattr(cfg, "providers", None) or {}).get(pid, {})) if cfg is not None else {}
    for k in ("model", "deep_model", "small_model", "base_url", "via", "host"):
        if over.get(k):
            setattr(p, k, str(over[k]))
    if over.get("base_url") and not over.get("host"):
        p.host = urlsplit(str(over["base_url"])).hostname or p.host
    if isinstance(over.get("models"), dict):
        p.models = {str(k): str(v) for k, v in over["models"].items()}
    if "thinking" in over:
        p.thinking = bool(over["thinking"])
    if p.via == "litellm":
        problem = gateway_problem()
        if problem:
            p.installed, p.install_hint = False, gateway_install_hint(problem)
    return p


class _StayHere(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _Proxies(urllib.request.ProxyHandler):
    """A program on this computer is never asked by a proxy: one on another computer would look for it there."""

    def proxy_open(self, req, proxy, type):
        return None if loopback(urlsplit(req.full_url).hostname or "") else super().proxy_open(req, proxy, type)


def opener(*handlers) -> urllib.request.OpenerDirector:
    """For a request that carries a key: sent on to another address, urllib would take the key along, also without
    encryption. Here that is an HTTPError. (Made for each request: it goes by the proxy the computer uses now.)"""
    return urllib.request.build_opener(_StayHere, _Proxies, *handlers)


def provider_key(pid: str, path: Path | None = None) -> str:
    """Only auth.json — and, for Claude alone, the ANTHROPIC_API_KEY variable, kept for older setups. The DEEPSEEK_API_KEY /
    OPENAI_API_KEY variables a user may have on their machine are deliberately NOT read: the keys this program uses
    are the ones the user gave this program."""
    p = _defaults().get(pid)
    if p is None:
        return ""
    key = str(load_auth(path).get(p.key_name) or "").strip()
    if not key and pid == "claude":
        key = os.environ.get(API_KEY_ENV, "").strip()
    return key


def valid_provider_key(pid: str, key: str) -> bool:
    k = key.strip()
    if pid == "claude":
        return valid_key_shape(k)
    return k.startswith("sk-") and len(k) >= 20 and k.isascii() and not re.search(r"\s", k)


def set_provider_key(pid: str, key: str, path: Path | None = None) -> tuple[bool, str]:
    p = _defaults().get(pid)
    if p is None:
        return False, f"没有叫 {pid} 的厂商（可选：claude、deepseek、kimi、openai）"
    key = key.strip()
    if not valid_provider_key(pid, key):
        return False, f"{p.name} 的 key 样子不对（应以 {p.key_prefix} 开头，中间没有空格）。"
    data = load_auth(path)
    data[p.key_name] = key
    save_auth(data, path)
    log.info("%s key saved (%s)", pid, mask(key))
    return True, f"{p.name} 的 key 存好了（{mask(key)}）。"


def clear_provider_key(pid: str, path: Path | None = None) -> tuple[bool, str]:
    p = _defaults().get(pid)
    if p is None:
        return False, f"没有叫 {pid} 的厂商"
    data = load_auth(path)
    data.pop(p.key_name, None)
    save_auth(data, path)
    return True, f"{p.name} 的 key 删掉了。"


# ---------- the MiniMax voice: a key for reading aloud, not an AI 服务商 ----------

MINIMAX_KEY_FIELD, MINIMAX_GROUP_FIELD = "minimax_api_key", "minimax_group"  # in auth.json; its T2A API needs both


def minimax_key(path: Path | None = None) -> tuple[str, str]:
    """(key, GroupId) for MiniMax's speech API; "" where not given. Only auth.json, as for the providers."""
    data = load_auth(path)
    return str(data.get(MINIMAX_KEY_FIELD) or "").strip(), str(data.get(MINIMAX_GROUP_FIELD) or "").strip()


def set_minimax_key(key: str, group: str, path: Path | None = None) -> tuple[bool, str]:
    key, group = key.strip(), group.strip()
    if len(key) < 20 or any(c.isspace() for c in key):
        return False, "MiniMax 的 key 样子不对（一长串，中间没有空格）。"
    if not group.isdigit():
        return False, "MiniMax 的 GroupId 样子不对（应是一串数字）。"
    data = load_auth(path)
    data[MINIMAX_KEY_FIELD], data[MINIMAX_GROUP_FIELD] = key, group
    save_auth(data, path)
    log.info("minimax key saved (%s)", mask(key))
    return True, f"MiniMax 的 key 存好了（{mask(key)}）。"


def clear_minimax_key(path: Path | None = None) -> tuple[bool, str]:
    data = load_auth(path)
    data.pop(MINIMAX_KEY_FIELD, None)
    data.pop(MINIMAX_GROUP_FIELD, None)
    save_auth(data, path)
    return True, "MiniMax 的 key 删掉了。"


# ---------- the Fish Audio voice: a key for reading aloud, not an AI 服务商 ----------

FISH_KEY_FIELD = "fish_api_key"  # in auth.json


def fish_key(path: Path | None = None) -> str:
    return str(load_auth(path).get(FISH_KEY_FIELD) or "").strip()


def set_fish_key(key: str, path: Path | None = None) -> tuple[bool, str]:
    key = key.strip()
    if len(key) < 20 or any(c.isspace() for c in key):
        return False, "Fish Audio 的 key 样子不对（一长串，中间没有空格）。"
    data = load_auth(path)
    data[FISH_KEY_FIELD] = key
    save_auth(data, path)
    log.info("fish audio key saved (%s)", mask(key))
    return True, f"Fish Audio 的 key 存好了（{mask(key)}）。"


def clear_fish_key(path: Path | None = None) -> tuple[bool, str]:
    data = load_auth(path)
    data.pop(FISH_KEY_FIELD, None)
    save_auth(data, path)
    return True, "Fish Audio 的 key 删掉了。"


# ---------- web search: a Bocha key (Bing and Baidu need none) ----------

SEARCH_KEY_FIELD = "bocha_api_key"


def search_api_key(path: Path | None = None) -> str:
    return str(load_auth(path).get(SEARCH_KEY_FIELD) or "").strip()


def set_search_api_key(key: str, path: Path | None = None) -> tuple[bool, str]:
    key = key.strip()
    if len(key) < 12 or any(c.isspace() for c in key):
        return False, "博查的 key 样子不对（一长串，中间没有空格）。"
    data = load_auth(path)
    data[SEARCH_KEY_FIELD] = key
    save_auth(data, path)
    log.info("search key saved (%s)", mask(key))
    return True, f"博查的 key 存好了（{mask(key)}）。"


def clear_search_api_key(path: Path | None = None) -> tuple[bool, str]:
    data = load_auth(path)
    data.pop(SEARCH_KEY_FIELD, None)
    save_auth(data, path)
    return True, "搜索的 key 删掉了。"


# ---------- finding Claude Code ----------

def bundled_claude() -> str | None:
    """The Claude Code binary that ships inside the claude-agent-sdk pip package, if installed."""
    try:
        import claude_agent_sdk  # type: ignore
    except Exception:
        return None
    p = Path(claude_agent_sdk.__file__).parent / "_bundled" / ("claude.exe" if os.name == "nt" else "claude")
    return str(p) if p.is_file() else None


def find_claude_binary(command: str = "claude") -> str | None:
    """The user's own Claude Code first (it carries their login), then the SDK's bundled copy."""
    found = shutil.which(command) if command else None
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "claude.exe"
    if local.exists():
        return str(local)
    return bundled_claude()


def auth_status(claude: str, timeout: float = 15.0) -> dict | None:
    """`claude auth status` as a dict (loggedIn, authMethod, email, subscriptionType), or None if unknown. Never under
    a unit-test runner: a test must not start the machine's real Claude Code (tests pass their own `status`)."""
    if testing.under_test_runner():
        return None
    try:
        r = subprocess.run([claude, "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=CREATE_NO_WINDOW)
        start = r.stdout.find("{")
        return json.loads(r.stdout[start:]) if start >= 0 else None
    except Exception:
        log.debug("claude auth status failed", exc_info=True)
        return None


# Every line loads the bundled skills (skills/ in the repository) with --plugin-dir, there since plugins shipped in
# Claude Code 2.0.13 (October 2025). The user's own claude may be older: its lines then start without them.
MIN_CLAUDE_VERSION = (2, 0, 13)
SHOW_THINKING = ("--thinking-display", "summarized")  # current models hand out nothing of it unasked
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")
_version_cache: dict[str, bool] = {}  # program path -> plugins_supported, asked once per process
_summaries_cache: dict[str, bool] = {}  # and thinking_shown


def _claude_says(binary: str, timeout: float, *args: str) -> subprocess.CompletedProcess | None:
    """None when it does not answer, and always under a unit-test runner (a test must not start the machine's real Claude Code)."""
    if testing.under_test_runner():
        return None
    try:
        return subprocess.run([binary, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=CREATE_NO_WINDOW)
    except Exception:
        log.debug("claude %s failed", args, exc_info=True)
        return None


def claude_version(binary: str, timeout: float = 10.0) -> tuple[int, ...] | None:
    """`<binary> --version` as (major, minor, patch); None when it fails or prints no version."""
    r = _claude_says(binary, timeout, "--version")
    m = _VERSION.search(r.stdout or "") if r is not None and r.returncode == 0 else None
    return tuple(int(g) for g in m.groups()) if m else None


def plugins_supported(binary: str) -> bool:
    """Can this Claude Code load the bundled skills (--plugin-dir)? A version that cannot be read counts as too old."""
    if binary not in _version_cache:
        v = claude_version(binary)
        _version_cache[binary] = v is not None and v >= MIN_CLAUDE_VERSION
        log.info("claude %s at %s: bundled skills %s", ".".join(map(str, v)) if v else "(version unknown)", binary,
                 "on" if _version_cache[binary] else "off")
    return _version_cache[binary]


def thinking_shown(binary: str) -> bool:
    """Can this Claude Code be told to hand out what Claude thinks (in summaries)? An older one does not start with that option,
    and with --version it takes any. So it is asked for a value that is none: whoever knows the option names those that are."""
    if binary not in _summaries_cache:
        r = _claude_says(binary, 10.0, SHOW_THINKING[0], "?", "--version")
        _summaries_cache[binary] = r is not None and r.returncode != 0 and SHOW_THINKING[1] in (r.stderr or "")
    return _summaries_cache[binary]


# ---------- the decision ----------

def detect(command: str = "claude", *, find=find_claude_binary, status=auth_status, key: str | None = None) -> AccessStatus:
    key = api_key() if key is None else key
    claude = find(command)
    if key:
        if not valid_key_shape(key):
            return AccessStatus(False, "none", "API key 的样子不对（应以 sk-ant- 开头），请重新粘贴。", claude or "")
        if not claude:
            return AccessStatus(False, "none", "有 API key，但没装 Claude Code：装官方 Claude Code，或" + paths.engine_hint() + "。")
        src = "，来自环境变量 ANTHROPIC_API_KEY，「AI 服务商」页清不掉它" if os.environ.get(API_KEY_ENV, "").strip() == key and not load_auth().get("anthropic_api_key") else ""
        return AccessStatus(True, "api_key", f"用 API key（{mask(key)}{src}）接入。", claude, mask(key))
    if not claude:
        return AccessStatus(False, "none", "没装 Claude Code：装官方 Claude Code 并登录，或" + paths.engine_hint() + "。")
    st = status(claude)
    if st and st.get("loggedIn"):
        who = st.get("email") or ""
        kind = st.get("subscriptionType") or st.get("authMethod") or ""
        return AccessStatus(True, "subscription", f"用你自己的 Claude Code 登录接入（{who} {kind}）。".replace("  ", " "), claude, f"{who} {kind}".strip())
    return AccessStatus(False, "none", "Claude Code 装了但没登录：在「AI 服务商」页登录，或填任一家的 API key。", claude)


def codex_login_state() -> tuple[str, str, str]:
    """(state, codex exe, the status line): state is logged_in / not_logged_in / not_installed. The ChatGPT
    subscription reaches us only as the user's own `codex login`; we never touch ~/.codex ourselves."""
    from . import engine_codex
    exe = engine_codex.find_codex()
    if not exe:
        return "not_installed", "", ""
    ok, line = engine_codex.login_status(exe)
    return ("logged_in" if ok else "not_logged_in"), exe, line


def start_claude_login(command: str = "claude") -> dict:
    """`claude auth login` in a console of its own (it talks to the user there and in the browser)."""
    if testing.under_test_runner():
        return {"ok": False, "message": testing.REFUSAL}
    claude = find_claude_binary(command)
    if not claude:
        return {"ok": False, "message": "没装 Claude Code。"}
    try:
        subprocess.Popen([claude, "auth", "login"], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except OSError as e:
        return {"ok": False, "message": f"claude auth login 起不来：{e}"}
    return {"ok": True, "message": "打开了 Claude Code 的登录窗口，照它的提示在浏览器里登录；完成后点“重新检测”。", "pending": True}


def detect_provider(pid: str, command: str = "claude", *, cfg=None, find=find_claude_binary, status=auth_status,
                    key: str | None = None) -> AccessStatus:
    """Can this provider answer right now? Claude goes through detect() (subscription or key); the others need
    their key, the Claude Code engine and, for OpenAI-format ones, the translation gateway."""
    if pid in ("", "claude"):
        st = detect(command, find=find, status=status, key=key)
        st.provider, st.provider_name = "claude", _defaults()["claude"].name
        st.model = st.model or str(getattr(cfg, "model", "") or "")
        return st
    if not known_provider(pid):
        return AccessStatus(False, "none", f"没有叫 {pid} 的厂商（可选：claude、deepseek、kimi、openai）", provider=pid)
    p = provider_for(pid, cfg)
    key = provider_key(pid) if key is None else key
    claude = find(command) or ""
    base = dict(claude=claude, provider=pid, provider_name=p.name, model=p.model)
    codex_state = ""
    if pid == "openai":  # the user's own Codex login (ChatGPT plan) comes first; a key + the gateway is the other way
        codex_state, exe, _ = codex_login_state()
        if codex_state == "logged_in":
            return AccessStatus(True, "codex_login", "用你自己登录的 Codex（ChatGPT 订阅）接入，Codex 当引擎。",
                                account="ChatGPT（Codex 已登录）", **{**base, "claude": exe})
    if not key:
        if pid == "openai":
            if codex_state == "not_installed":
                from . import engine_codex
                shim = engine_codex.codex_shim()
                how = (f"（找到的 {Path(shim).name} 是 npm 装的脚本版，用不了）" if shim else "") + \
                    "先装 OpenAI 官方的 Windows 版 Codex（codex.exe），再在「AI 服务商」页用 ChatGPT 登录"
            else:
                how = "在「AI 服务商」页用 ChatGPT 登录"
            return AccessStatus(False, "none", f"GPT 还没接入：{how}，或者填一个 OpenAI API key。", **base)
        return AccessStatus(False, "none", f"还没填 {p.name} 的 API key。", **base)
    if not valid_provider_key(pid, key):
        return AccessStatus(False, "none", f"{p.name} 的 key 样子不对（应以 {p.key_prefix} 开头），请重新粘贴。", **base)
    if p.via == "native":
        return AccessStatus(True, f"{pid}_key", f"用 {p.model}，key {mask(key)}。",
                            account=mask(key), **{**base, "claude": "native"})
    if not claude:
        return AccessStatus(False, "none", f"有 {p.name} 的 key，但没装 Claude Code：装官方 Claude Code，或" + paths.engine_hint() + "。", **base)
    if not p.installed:
        return AccessStatus(False, "none", f"{p.name}的{p.install_hint}", **base)
    return AccessStatus(True, f"{pid}_key", f"用 {p.name}（{p.model}，key {mask(key)}）接入。", account=mask(key), **base)


def detect_for(pid: str, command: str = "claude", *, cfg=None) -> AccessStatus:
    """What claude.py asks for one line: Claude through detect() (which tests patch), others through detect_provider."""
    return detect(command) if pid in ("", "claude") else detect_provider(pid, command, cfg=cfg)


# Everything a vendor route sets, cleared for every line first: a Claude line must not inherit a stray key, base
# URL, token or model slot from the user's own environment, and a vendor line must not inherit another vendor's.
_CLEAR: dict[str, str | None] = {API_KEY_ENV: None, "ANTHROPIC_BASE_URL": None, "ANTHROPIC_AUTH_TOKEN": None,
                                 "ANTHROPIC_MODEL": None, "ANTHROPIC_DEFAULT_OPUS_MODEL": None,
                                 "ANTHROPIC_DEFAULT_SONNET_MODEL": None, "ANTHROPIC_DEFAULT_HAIKU_MODEL": None,
                                 "ANTHROPIC_SMALL_FAST_MODEL": None, "CLAUDE_CODE_SUBAGENT_MODEL": None,
                                 "ANTHROPIC_DEFAULT_FABLE_MODEL": None}


def env_overrides(st: AccessStatus, cfg=None) -> dict[str, str | None]:
    """What to put in Claude Code's environment (None = make sure the variable is absent).

    Claude: the key for api_key mode; a subscription must not be hijacked by a stray key, base URL or token
    (Claude Code prefers the key whenever the variable is set). Other providers: their Anthropic-compatible
    endpoint, the key as the auth token (both ANTHROPIC_API_KEY and the token set = Claude Code's conflict prompt),
    and every model slot pointed at their models so no "claude-*" name leaks through to be mapped by the other
    side; CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC as in DeepSeek's own Claude Code guide."""
    if st.provider in ("", "claude"):
        return {**_CLEAR, API_KEY_ENV: api_key()} if st.method == "api_key" else dict(_CLEAR)
    if st.method == "codex_login":
        raise RuntimeError("这条线该由 Codex 引擎来跑，不是 Claude Code")  # the switchboard picks the engine; never here
    p = provider_for(st.provider, cfg)
    base, token = p.base_url, provider_key(st.provider)
    if not token:
        raise RuntimeError(f"还没填 {p.name} 的 key")  # never start a line that would talk to the vendor with no key
    if p.via == "litellm":
        # Every restart path (a pending switch, the emergency brake, a fresh start) comes through here, so the
        # gateway is brought up here when it is not running; without it the line must NOT start, or Claude Code
        # would send the conversation to Anthropic with the user's own login and a foreign model name.
        if GATEWAY is None:
            raise RuntimeError(f"{p.name}的翻译层没有接上")
        ep = gateway_endpoint()
        if not ep:
            ok, why = GATEWAY.ensure(st.provider)
            ep = gateway_endpoint() if ok else None
            if not ep:
                raise RuntimeError(f"{p.name}的翻译层没起来：{why}")
        base, token = ep
    small, deep = p.small_model or p.model, p.deep_model or p.model
    env: dict[str, str | None] = {**_CLEAR, "ANTHROPIC_BASE_URL": base, "ANTHROPIC_AUTH_TOKEN": token,
                                  "ANTHROPIC_MODEL": p.model, "ANTHROPIC_DEFAULT_OPUS_MODEL": deep,
                                  "ANTHROPIC_DEFAULT_FABLE_MODEL": deep,  # Claude Code's newest slot (Moonshot's guide sets it)
                                  "ANTHROPIC_DEFAULT_SONNET_MODEL": p.model, "ANTHROPIC_DEFAULT_HAIKU_MODEL": small,
                                  "ANTHROPIC_SMALL_FAST_MODEL": small, "CLAUDE_CODE_SUBAGENT_MODEL": small,
                                  "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    if not p.thinking:
        env["MAX_THINKING_TOKENS"] = "0"
    return env


def set_api_key(key: str, path: Path | None = None) -> AccessStatus:
    ok, msg = set_provider_key("claude", key, path)
    if not ok:
        return AccessStatus(False, "none", "API key 的样子不对（应以 sk-ant- 开头，中间没有空格）。")
    return detect()


def clear_api_key(path: Path | None = None) -> AccessStatus:
    clear_provider_key("claude", path)
    return detect()


# A *running* Claude Code session plants these in every child it starts (CLAUDECODE, CLAUDE_CODE_SDK_*,
# CLAUDE_CODE_MESSAGING_SOCKET, CLAUDE_CODE_SESSION_ID, CLAUDE_AGENT_SDK_*, MCP_* ...). A claude we start from inside
# such a session (the daemon or a test launched from a Claude Code terminal) then behaves as that session's child:
# on a non-Anthropic vendor it hangs without a word (the whole batch has to go; no single variable is enough). So every claude we start gets them stripped; documented user settings stay.
HOST_SESSION_PREFIXES = ("CLAUDE", "MCP_")
KEEP_CLAUDE_VARS = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                    "CLAUDE_CODE_EFFORT_LEVEL", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
                    "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY",
                    "CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_CODE_ENABLE_TELEMETRY",
                    # the Windows shell tool: the user's own Git Bash, or PowerShell instead of it
                    "CLAUDE_CODE_GIT_BASH_PATH", "CLAUDE_CODE_USE_POWERSHELL_TOOL"}


def without_host_session(env: dict[str, str]) -> dict[str, str]:
    """env minus a host Claude Code session's own variables (see HOST_SESSION_PREFIXES)."""
    return {k: v for k, v in env.items()
            if not (k.upper().startswith(HOST_SESSION_PREFIXES) and k.upper() not in KEEP_CLAUDE_VARS)}


def _probe(st: AccessStatus, model: str, cfg, timeout: float, run: Callable) -> dict:
    """Really talk to the model once (a one-word answer) through Claude Code with this provider's environment."""
    if run is subprocess.run and testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    env = without_host_session(dict(os.environ))
    for k, v in env_overrides(st, cfg).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    t0 = time.time()
    try:
        r = run([st.claude, "-p", "只回答一个字：好", "--model", model, "--output-format", "text"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
                creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": f"{int(timeout)} 秒没有回答，可能是网络或登录问题。", "seconds": time.time() - t0}
    except Exception as e:
        return {"ok": False, "message": f"起不来：{e}", "seconds": time.time() - t0}
    secs = time.time() - t0
    who = st.provider_name or "Claude"
    if r.returncode == 0 and r.stdout.strip():
        return {"ok": True, "message": f"接通了，{who}回答“{r.stdout.strip()[:20]}”（{secs:.1f} 秒）。", "seconds": secs}
    err = (r.stderr or r.stdout or "").strip()
    hint = "登录过期或 key 无效" if any(w in err.lower() for w in ("auth", "api key", "401", "invalid")) else "看一下错误信息"
    return {"ok": False, "message": f"没接通（{hint}）：{err[:200]}", "seconds": secs}


def test_access(st: AccessStatus, timeout: float = 90.0, run: Callable = subprocess.run, cfg=None) -> dict:
    """Really talk to Claude once with the chosen method. Starts a claude process."""
    if not st.ok or not st.claude:
        return {"ok": False, "message": st.message, "seconds": 0.0}
    return _probe(st, "haiku" if st.provider in ("", "claude") else st.model, cfg, timeout, run)


def test_provider(pid: str, command: str = "claude", *, cfg=None, timeout: float = 120.0, run: Callable = subprocess.run,
                  find=find_claude_binary) -> dict:
    """Really talk to one provider once through Claude Code (5-40 s)."""
    st = detect_provider(pid, command, cfg=cfg, find=find)
    if not st.ok or not st.claude:
        return {"ok": False, "message": st.message, "seconds": 0.0}
    if st.method == "codex_login":
        from . import engine_codex
        return engine_codex.quick_probe(cfg if cfg is not None else __import__("voiceclaude.config", fromlist=["x"]).Config(), timeout)
    t0 = time.time()
    network.look_anew()
    ok, why = check_reach(pid, cfg)
    if not ok:
        return {"ok": False, "message": why, "seconds": time.time() - t0}
    if pid not in ("", "claude") and provider_for(pid, cfg).via == "native" and run is subprocess.run:
        from . import native_api
        return native_api.probe(pid, cfg if cfg is not None else __import__("voiceclaude.config", fromlist=["x"]).Config(), timeout)
    return _probe(st, "haiku" if pid in ("", "claude") else st.model, cfg, timeout, run)
