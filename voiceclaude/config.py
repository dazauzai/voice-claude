"""Load the user's config.toml with sensible defaults.

The live copy is ~/.voice-claude/config.toml (see paths.py). On first run it is created from a config.toml placed
next to the program, if there is one, or else from config.example.toml, so the repository itself never has to
carry anyone's personal settings or keys."""
from __future__ import annotations

import logging
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import files, paths

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
ICON = ROOT / "voiceclaude" / "assets" / "voice-claude.ico"  # Cadence, the mascot (docs/mascot)


def user_config_path() -> Path:
    """Where the user's settings live; created from the repo copy / example the first time."""
    target = paths.CONFIG_FILE
    if not target.exists():
        source = paths.REPO_CONFIG if paths.REPO_CONFIG.exists() else paths.EXAMPLE_CONFIG
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            log.info("config: created %s from %s", target, source.name)
    return target

ASR_DIR = MODELS / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
VAD_MODEL = MODELS / "silero_vad.onnx"
TTS_DIR = MODELS / "kokoro-multi-lang-v1_1"


def model_path(p: Path) -> str:
    """A model file as the speech libraries can open it. espeak-ng (in the Kokoro voice) reads a path in the ANSI code
    page and ends the whole process, without a word, when nothing is there: C:\\Users\\张三\\… . Then the path from the
    program's folder, where the program runs anyway."""
    if str(p).isascii():
        return str(p)
    os.chdir(ROOT)
    return os.path.relpath(p, ROOT)

# Every action that may need the user's spoken permission, with the words used when talking about it.
PERMISSION_LABELS = {
    "screenshot": "看屏幕", "click": "点击", "type": "输入文字", "hotkey": "按快捷键", "scroll": "滚动",
    "open_app": "打开程序", "switch_model": "切换模型", "batch": "一次批准一串步骤",
    "other_connectors": "账号里的其他连接器", "background_job": "后台运行命令", "switch_provider": "切换服务商",
    "codex_shell": "Codex 在沙箱外运行命令", "codex_edit": "Codex 改工作区外的文件",
    "ok_use_command": "ok-use 运行系统命令", "ok_use_kill": "ok-use 结束进程", "ok_use_delete": "ok-use 删除或覆盖文件",
    "ok_use_foreground": "占用鼠标键盘", "native_shell": "运行高危系统命令", "native_write": "修改已有文件", "own_tool": "使用自己加的工具",
    "self_dev_apply": "自我修改并重启",
    "send_to_session": "发消息给别的 Claude 会话", "update": "更新 voice-claude", "schedule": "定时任务",
}
# Asked out loud even in 通透模式 (transparent mode): external messages and self-modification apply; a task goes on by itself for good.
ALWAYS_ASK = {"send_to_session", "self_dev_apply", "schedule"}
PERMISSION_VALUES = {"ask": "每次问", "allow": "不用问", "deny": "禁止"}
DEFAULT_PERMISSIONS = {name: "ask" for name in PERMISSION_LABELS} | {"batch": "allow", "other_connectors": "deny"}


def normalize_permission_value(value: str) -> str | None:
    v = str(value).strip().lower()
    aliases = {"ask": "ask", "问": "ask", "每次问": "ask", "询问": "ask", "要问": "ask",
               "allow": "allow", "不用问": "allow", "允许": "allow", "不问": "allow", "免问": "allow", "直接做": "allow",
               "deny": "deny", "禁止": "deny", "不允许": "deny", "关闭": "deny", "关掉": "deny"}
    return aliases.get(v)


END_BY = ("pause", "phrase")  # [audio] end_by
# [tts] engine, and what each is called in the window: the voice on this machine, then those with a key
TTS_ENGINES = {"kokoro": "本机（Kokoro）", "deepseek": "DeepSeek", "minimax": "MiniMax", "openai": "OpenAI", "fish": "Fish Audio"}
TTS_ENGINES_ARE = "朗读引擎只有这几种：kokoro（本机）、deepseek、minimax、openai、fish（Fish Audio）"
THEMES = ("auto", "light", "dark")  # [ui] theme
STANDBY_ON_QUIT = ("ask", "keep", "stop")  # [ui] standby_on_quit
UPDATE_PROXIES = ("https://gh-proxy.com/", "https://ghproxy.net/")  # [update] proxy: GitHub through a relay, for China


@dataclass
class Config:
    hotkey: str = "right ctrl"
    send_key: str = "right alt"  # double tap = interrupt the line and send the queued words now ("" = off)
    double_tap_seconds: float = 0.4
    hold_seconds: float = 0.8  # hold the key this long = emergency stop
    microphone: str = ""
    speaker: str = ""
    silence_seconds: float = 2.0
    end_by: str = "pause"  # what ends what you say: "pause" (silence_seconds of quiet) or "phrase" (说完了 / 好了 / 发吧, or the key)
    barge_in: bool = True
    live_text: bool = True  # what you say is shown while you are saying it (live_text.py)
    duck_seconds: float = 0.3  # you talk this long over Claude -> its voice is lowered
    cut_seconds: float = 1.5  # ... this long -> its voice stops (the task keeps running)
    min_level: float = 0.003  # sound counts as speech only above this level (RMS, 0..1; 0 = any) ...
    level_ratio: float = 2.0  # ... and this many times the room's noise floor (0 = any)
    # [daemon] the background service that hosts the lines
    daemon_port: int = 0  # 0 = random
    max_lines: int = 3
    idle_minutes: int = 10
    start_with: str = "manager"
    keep_awake: bool = True  # the computer does not go to sleep by itself while there is work (awake.py)
    # [manager] the switchboard line
    manager_model: str = "sonnet"
    manager_effort: str = "low"
    manager_engine: str = "auto"  # auto = Claude Code when reachable, else the plain rules; or "claude" / "rules"
    model: str = "opus"
    effort: str = "low"
    working_directory: str = "~"
    command: str = "claude"
    # [providers] who answers: claude / deepseek / kimi / openai; keys live in auth.json
    provider: str = "claude"
    providers: dict[str, dict] = field(default_factory=dict)  # [providers.<id>] overrides: model, models, thinking, ...
    voice: int = 3
    speed: float = 1.0
    tts_engine: str = "kokoro"  # [tts] engine: one of TTS_ENGINES
    deepseek_voice: str = "stella"
    minimax_voice: str = ""  # MiniMax's voice id ("" = its default)
    openai_voice: str = "alloy"
    fish_voice: str = ""  # Fish Audio: a voice's reference_id from its library ("" = its default voice)
    fish_model: str = "s2.1-pro-free"  # Fish Audio's model: the free one needs no API credit; s2.1-pro once credit is added
    theme: str = "auto"  # [ui] theme of the workbench: "auto" (as Windows), "light", "dark"
    read_aloud: bool = True  # [tts] read_aloud: answers are read out, not only shown
    font_size: int = 11
    notify: bool = True  # [ui] a Windows notification when something waits for you or is done while you look at something else
    show_hints: bool = True  # [ui] the one-line shortcut hint under the buttons ("隐藏" in the window turns it off)
    aside_for_desktop: bool = True  # [ui] the window shrinks to a corner while a line works on the desktop
    standby_on_quit: str = "ask"  # [ui] quitting the window: ask whether to keep the wake-word standby, or keep / stop it unasked
    permissions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PERMISSIONS))
    transparent: bool = False  # [permissions] transparent: every "ask" goes through, except deleting, overwriting, putting on another computer
    desktop_enabled: bool = True  # start the desktop-control MCP server at all ([desktop] enabled)
    desktop_backend: str = "ok-use"  # "ok-use" (Windows background + UIA + Playwright) or "legacy" (desktop.py)
    desktop_beat_seconds: float = 0.0  # [desktop] beat_seconds: optional pause before legacy desktop steps (0 = off)
    desktop_apps: dict[str, str] = field(default_factory=dict)  # [desktop.apps]: name -> command, added to the built-in list
    memory: bool = True  # [memory] on: what the user said about themselves goes into every conversation (memory.py)
    search: dict[str, str] = field(default_factory=dict)  # [search]: provider ("auto" | "bing_cn" | "baidu" | "parallel" | "bocha")
    replacements: dict[str, str] = field(default_factory=dict)
    update_proxy: list[str] = field(default_factory=lambda: list(UPDATE_PROXIES))  # [update] proxy: prefixes put before a GitHub url
    update_mirror: str = ""  # [update] mirror: "user/voice-claude" on gitee.com, a mirror of the repository ("" = none)
    # [wake] the light standby mode: only the wake word listens; it opens the full window, which goes back when idle
    wake_keyword: str = "hi chat"
    wake_threshold: float = 0.15  # smaller = wakes more easily, and more often by mistake
    wake_idle_minutes: float = 5.0
    resume: str = ""  # a Claude Code session id to continue (command line --resume), not from config.toml


def load(path: Path | None = None) -> Config:
    path = user_config_path() if path is None else path
    data = tomllib.loads(files.read_text(path)) if path.exists() else {}
    c = Config()
    hk, au, cl, tts, ui, dm, mg = (data.get(k, {}) for k in ("hotkey", "audio", "claude", "tts", "ui", "daemon", "manager"))
    c.font_size = int(ui.get("font_size", c.font_size))
    c.theme = str(ui.get("theme", c.theme)).strip().lower()
    c.notify = bool(ui.get("notify", c.notify))
    c.show_hints = bool(ui.get("show_hints", c.show_hints))
    c.aside_for_desktop = bool(ui.get("aside_for_desktop", c.aside_for_desktop))
    c.standby_on_quit = str(ui.get("standby_on_quit", c.standby_on_quit)).strip().lower()
    if c.theme not in THEMES:
        c.theme = "auto"
    if c.standby_on_quit not in STANDBY_ON_QUIT:
        c.standby_on_quit = "ask"
    up = data.get("update", {}) or {}
    proxy = up.get("proxy", c.update_proxy)
    c.update_proxy = [s for s in ([proxy] if isinstance(proxy, str) else [str(x) for x in proxy]) if str(s).strip()]
    c.update_mirror = str(up.get("mirror", "")).strip().strip("/")
    c.hotkey = str(hk.get("key", c.hotkey)).lower()
    c.send_key = str(hk.get("send_key", c.send_key)).lower()
    c.double_tap_seconds = float(hk.get("double_tap_seconds", c.double_tap_seconds))
    c.hold_seconds = float(hk.get("hold_seconds", c.hold_seconds))
    c.microphone = str(au.get("microphone", c.microphone))
    c.speaker = str(au.get("speaker", c.speaker))
    c.silence_seconds = float(au.get("silence_seconds", c.silence_seconds))
    c.end_by = str(au.get("end_by", c.end_by)).strip().lower()
    if c.end_by not in END_BY:
        c.end_by = "pause"
    c.barge_in = bool(au.get("barge_in", c.barge_in))
    c.live_text = bool(au.get("live_text", c.live_text))
    c.duck_seconds = float(au.get("duck_seconds", c.duck_seconds))
    c.cut_seconds = float(au.get("cut_seconds", c.cut_seconds))
    c.min_level = float(au.get("min_level", c.min_level))
    c.level_ratio = float(au.get("level_ratio", c.level_ratio))
    c.daemon_port = int(dm.get("port", c.daemon_port))
    c.max_lines = int(dm.get("max_lines", c.max_lines))
    c.idle_minutes = int(dm.get("idle_minutes", c.idle_minutes))
    c.start_with = str(dm.get("start_with", c.start_with))
    c.keep_awake = bool(dm.get("keep_awake", c.keep_awake))
    c.manager_model = str(mg.get("model", c.manager_model))
    c.manager_effort = str(mg.get("effort", c.manager_effort))
    c.manager_engine = str(mg.get("engine", c.manager_engine)).lower()
    c.model = str(cl.get("model", c.model))
    c.effort = str(cl.get("effort", c.effort))
    c.working_directory = str(cl.get("working_directory", c.working_directory))
    c.command = str(cl.get("command", c.command))
    pv = data.get("providers", {})
    c.provider = str(pv.get("default", c.provider)).strip().lower() or "claude"
    c.providers = {str(k): dict(v) for k, v in pv.items() if isinstance(v, dict)}
    c.voice = int(tts.get("voice", c.voice))
    c.speed = float(tts.get("speed", c.speed))
    c.tts_engine = str(tts.get("engine", c.tts_engine)).strip().lower()
    if c.tts_engine not in TTS_ENGINES:
        c.tts_engine = "kokoro"
    c.read_aloud = bool(tts.get("read_aloud", c.read_aloud))
    c.deepseek_voice = str(tts.get("deepseek_voice", c.deepseek_voice)).strip() or "stella"
    c.minimax_voice = str(tts.get("minimax_voice", c.minimax_voice)).strip()
    c.openai_voice = str(tts.get("openai_voice", c.openai_voice)).strip() or "alloy"
    c.fish_voice = str(tts.get("fish_voice", c.fish_voice)).strip()
    c.fish_model = str(tts.get("fish_model", c.fish_model)).strip() or "s2.1-pro-free"
    dt = data.get("desktop", {})
    c.desktop_enabled = bool(dt.get("enabled", c.desktop_enabled))
    backend = str(dt.get("backend", c.desktop_backend)).strip().lower()
    c.desktop_backend = backend if backend in ("ok-use", "legacy") else "ok-use"
    c.desktop_beat_seconds = min(max(float(dt.get("beat_seconds", c.desktop_beat_seconds)), 0.0), 3.0)
    c.desktop_apps = {str(k): str(v) for k, v in dt.get("apps", {}).items()}
    c.memory = bool((data.get("memory") or {}).get("on", c.memory))
    sc = data.get("search", {})
    c.search = {str(k): str(v) for k, v in sc.items()} if isinstance(sc, dict) else {}
    c.replacements = {str(k): str(v) for k, v in data.get("replacements", {}).items()}
    wk = data.get("wake", {})
    c.wake_keyword = str(wk.get("keyword", c.wake_keyword)).strip() or c.wake_keyword
    c.wake_threshold = float(wk.get("threshold", c.wake_threshold))
    c.wake_idle_minutes = float(wk.get("idle_minutes", c.wake_idle_minutes))
    c.transparent = bool(data.get("permissions", {}).get("transparent", False))
    for name, value in data.get("permissions", {}).items():
        if name in PERMISSION_LABELS and normalize_permission_value(value):
            c.permissions[name] = normalize_permission_value(value)
    return c


def _literal(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def save(section: str, key: str, value, path: Path | None = None) -> None:
    """Write one value back into config.toml, keeping everything else (comments included) as it is."""
    path = user_config_path() if path is None else path
    lines = files.read_text(path).splitlines() if path.exists() else []
    new_line = f"{key} = {_literal(value)}"
    header = re.compile(rf"\s*\[\s*{re.escape(section)}\s*\]\s*(#.*)?")
    start = next((i for i, l in enumerate(lines) if header.fullmatch(l)), None)
    if start is None:
        lines += ["", f"[{section}]", new_line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("[")), len(lines))
        for i in range(start + 1, end):
            if re.match(rf"\s*{re.escape(key)}\s*=", lines[i]):
                lines[i] = new_line
                break
        else:
            lines.insert(start + 1, new_line)
    files.write(path, "\n".join(lines) + "\n")


def missing_models() -> list[str]:
    """Names of model files that are not downloaded yet."""
    return [str(p.relative_to(MODELS)) for p in (ASR_DIR, VAD_MODEL, TTS_DIR) if not p.exists()]
