"""How deep the model thinks before it answers: what can be chosen for a conversation, in our words and in the vendors'.

A level is one of ORDER. What a conversation has is the one picked for it (kept with it, session_store.py), else the one in
config.toml ([claude] effort, and [providers.<id>] thinking = false for none at all). Vendors have only some of the levels:
nearest() is what they make of another one."""
from __future__ import annotations

import re

from . import access
from .config import Config

ORDER = ("off", "low", "medium", "high", "xhigh", "max")
NAMES = {"off": "不思考", "low": "浅", "medium": "中", "high": "深", "xhigh": "很深", "max": "最深"}
PHRASES = {"think_deeper": "深一点", "think_less": "浅一点", "think_deep": "深度思考", "think_on": "打开", "think_off": "不思考"}  # said as a whole (text.py)
_LIKE = {"none": "off", "off": "low", "minimal": "low", "medium": "high", "xhigh": "high", "max": "xhigh", "ultra": "max"}
_SAID = {"off": ("不思考", "不想", "别想", "不用想", "关", "关掉", "关闭", "none", "false"), "low": ("浅", "低", "minimal", "快"), "medium": ("中", "中等", "普通"),
         "high": ("深", "高"), "xhigh": ("很深", "更深", "extra high"), "max": ("最深", "最高", "ultra", "maximum")}
_MORE = ("深一点", "深一些", "深点", "深些", "再深一点", "再深点", "更深一点", "更深一些", "多想想", "多想一会", "deeper", "more")
_ON = {"深度思考": "high", "打开": "low", "开": "low", "开启": "low", "on": "low", "true": "low"}  # it thinks at least that deep already: then it stays
_FEWER = ("浅一点", "浅一些", "浅点", "浅些", "再浅一点", "再浅点", "更浅一点", "少想点", "少想一点", "快一点", "快点", "less", "shallower")


def levels(engine: str, provider: str, model: str, cfg: Config) -> tuple[str, ...]:
    """What can be chosen here. (): nothing, this model takes no such thing, or not from us."""
    over = (cfg.providers or {}).get(provider, {}).get("extra_body")
    if isinstance(over, dict) and {"reasoning_effort", "thinking"} & set(over):
        return ()  # settled in config.toml
    if engine == "codex":
        return ("low", "medium", "high", "xhigh")
    if engine == "acp":
        from . import engine_antigravity
        found = engine_antigravity.thought_levels(model)
        if found is not None:
            return found
        m = (model or "").lower()
        if "orchestrator" in m:
            return ()
        if "carbon" in m:
            return ("low", "medium", "high")
        return ("low", "medium", "high", "xhigh")
    if engine == "native":
        if provider == "deepseek":
            return ("off", "low", "high", "max")
        if provider == "gemini":
            return ("off", "low", "medium", "high")
        return ("low", "high", "max") if provider == "kimi" and model.lower().startswith("kimi-k3") else ()  # it cannot not think
    return ("low", "medium", "high", "xhigh", "max") if provider == "claude" else ()


def configured(engine: str, provider: str, cfg: Config, manager: bool = False) -> str:
    """What config.toml says: a level, or "" for the vendor's own."""
    if engine == "native" and not access.provider_for(provider, cfg).thinking:
        return "off"  # (Claude Code is told in its own way: access.env_overrides)
    return str((cfg.manager_effort if manager else cfg.effort) or "").strip().lower()


def nearest(level: str, some: tuple[str, ...]) -> str:
    """The one of these that stands for a level they do not have; "" = none does."""
    level = level.strip().lower()
    for _ in _LIKE:
        if level in some:
            return level
        level = _LIKE.get(level, "")
    return ""


def meant(said: str, some: tuple[str, ...], now: str) -> str:
    """The level somebody asks for: its name, or 深一点 / 浅一点 from where it is; for 不思考 the lowest where it cannot not
    think. "": none of these."""
    t = re.sub(r"[\s，。！？、,.!?「」“”]", "", said).lower().removeprefix("思考").lstrip("：:")
    if t in _MORE or t in _FEWER:
        at = some.index(now if now in some else "high")  # (every vendor's own usual one is near it)
        return some[max(0, min(len(some) - 1, at + (1 if t in _MORE else -1)))]
    if t in _ON:
        return now if now in some and ORDER.index(now) >= ORDER.index(_ON[t]) else "high"
    level = next((k for k in ORDER if t in (k, *_SAID[k])), "")
    return level if level in some else some[0] if level == "off" else ""


def named(some: tuple[str, ...]) -> str:
    return "、".join(NAMES[k] for k in some)
