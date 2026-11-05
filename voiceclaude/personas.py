"""Personas (人设): a name, a reading engine and voice, a speaking style and a speed, kept in the user's own
~/.voice-claude/personas.toml and never in the repository (the program ships the mechanism and no character: a
voice from a public library is someone else's work, fine for personal use, not ours to bundle). Switching one
applies the voice in the window and puts the style into every line's system prompt (style_block), so the model
speaks in character from its next start; the switching line hears the style in the tool's answer at once.

Pure: files and words only; the service's control paths and the window call it."""
from __future__ import annotations

import logging
import tomllib
from pathlib import Path

from . import paths
from .config import TTS_ENGINES

log = logging.getLogger(__name__)

NAME_MAX = 20
STYLE_MAX = 600
SPEED_MIN, SPEED_MAX = 0.6, 1.6
ENGINE_NAMES = {"kokoro": "本机（Kokoro）", "minimax": "MiniMax", "openai": "OpenAI", "fish": "Fish Audio"}


def file() -> Path:
    return paths.HOME_DIR / "personas.toml"


def _clean(p: dict) -> dict:
    engine = str(p.get("engine") or "kokoro").strip().lower()
    if engine not in TTS_ENGINES:
        engine = "kokoro"
    try:
        speed = min(SPEED_MAX, max(SPEED_MIN, float(p.get("speed", 1.0))))
    except (TypeError, ValueError):
        speed = 1.0
    return {"engine": engine, "voice": str(p.get("voice") or "").strip(), "speed": speed,
            "style": " ".join(str(p.get("style") or "").split())[:STYLE_MAX]}


def load() -> dict:
    """{"current": name or "", "personas": {name: {engine, voice, speed, style}}}; empty when there is no file."""
    try:
        data = tomllib.loads(file().read_text("utf-8"))
    except (OSError, ValueError):
        return {"current": "", "personas": {}}
    out = {"current": str(data.get("current") or ""), "personas": {}}
    for name, p in (data.get("personas") or {}).items():
        if isinstance(p, dict) and str(name).strip():
            out["personas"][str(name)] = _clean(p)
    if out["current"] not in out["personas"]:
        out["current"] = ""
    return out


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "\\n").replace("\t", "\\t") + '"'


def save(data: dict) -> None:
    lines = ["# voice-claude 的人设：名字、朗读引擎和音色、说话风格、语速。程序不带预置，这里的都是你自己建的。", "",
             f"current = {_quote(data.get('current') or '')}", ""]
    for name, p in data.get("personas", {}).items():
        lines += [f"[personas.{_quote(name)}]", f"engine = {_quote(p['engine'])}", f"voice = {_quote(p['voice'])}",
                  f"speed = {p['speed']:g}", f"style = {_quote(p['style'])}", ""]
    file().parent.mkdir(parents=True, exist_ok=True)
    file().write_text("\n".join(lines), "utf-8")


def names() -> list[str]:
    return list(load()["personas"])


def current() -> tuple[str, dict | None]:
    data = load()
    name = data["current"]
    return name, data["personas"].get(name)


def describe(name: str, p: dict) -> str:
    voice = f"，音色 {p['voice']}" if p["voice"] else ""
    style = f"，风格：{p['style'][:40]}{'…' if len(p['style']) > 40 else ''}" if p["style"] else ""
    return f"「{name}」：{ENGINE_NAMES.get(p['engine'], p['engine'])}{voice}，语速 {p['speed']:g}{style}"


def listing() -> str:
    data = load()
    if not data["personas"]:
        return "还没有人设。建一个：persona_create（名字、引擎、音色、风格、语速）。"
    rows = [describe(n, p) + ("（现在）" if n == data["current"] else "") for n, p in data["personas"].items()]
    return "人设：" + "；".join(rows) + "。" + ("" if data["current"] else "现在没有用人设。")


def create(name: str, engine: str, voice: str = "", style: str = "", speed=1.0) -> tuple[bool, str]:
    """Make or change a persona. Words back: what it is now, or why not."""
    name = " ".join(str(name or "").split())
    if not name or len(name) > NAME_MAX:
        return False, f"人设要有名字（最多 {NAME_MAX} 字）"
    engine = str(engine or "").strip().lower()
    if engine not in TTS_ENGINES:
        return False, "引擎只有四种：kokoro（本机）、minimax、openai、fish（Fish Audio）"
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        return False, f"语速要是数字（{SPEED_MIN:g}–{SPEED_MAX:g}）"
    if not SPEED_MIN <= speed <= SPEED_MAX:
        return False, f"语速要在 {SPEED_MIN:g}–{SPEED_MAX:g} 之间"
    data = load()
    was = name in data["personas"]
    data["personas"][name] = _clean({"engine": engine, "voice": voice, "speed": speed, "style": style})
    save(data)
    log.info("persona %s %s", name, "changed" if was else "created")
    return True, f"人设{'改好了' if was else '建好了'}：{describe(name, data['personas'][name])}。要用它，persona_switch。"


def switch(name: str) -> tuple[bool, str, dict | None]:
    name = " ".join(str(name or "").split())
    data = load()
    if name not in data["personas"]:
        return False, f"没有叫「{name}」的人设。{listing()}", None
    data["current"] = name
    save(data)
    p = data["personas"][name]
    log.info("persona switched to %s", name)
    return True, f"现在是「{name}」（{ENGINE_NAMES.get(p['engine'], p['engine'])}，语速 {p['speed']:g}）。", p


def clear() -> str:
    data = load()
    data["current"] = ""
    save(data)
    return "现在不用人设了。"


def delete(name: str) -> tuple[bool, str]:
    name = " ".join(str(name or "").split())
    data = load()
    if name not in data["personas"]:
        return False, f"没有叫「{name}」的人设。"
    del data["personas"][name]
    if data["current"] == name:
        data["current"] = ""
    save(data)
    return True, f"人设「{name}」删掉了。" + ("现在不用人设了。" if not data["current"] else "")


def style_block() -> str:
    """What goes into every line's system prompt while a persona with a style is on; "" otherwise."""
    name, p = current()
    if not p or not p["style"]:
        return ""
    return f"\n\n## 人设\n现在的人设是「{name}」。从现在起用这个人设说话，风格：{p['style']}"


def style_words(name: str, p: dict) -> str:
    """For the switching line's own answer: the style at once, not only at its next start."""
    return f"从现在起用「{name}」说话，风格：{p['style']}" if p.get("style") else ""
