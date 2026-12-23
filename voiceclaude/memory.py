"""What voice-claude remembers about the person it works for: what to call them, what they do, where their things are, how
they like things done. A few short sentences that every conversation starts with, in ~/.voice-claude/memory.json and
nowhere else. The model writes them with a tool, the user on the settings page. (What was done in a project is in its
records: records.py.)"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable

from . import files, paths, projects

log = logging.getLogger(__name__)

TEXT_MAX = 200
ALL_MAX = 3000  # characters together: every request to the model carries them
SPOKEN = 6  # so many are read out
BEGIN, END = "【记忆开始】", "【记忆结束】"
KEPT, HAD, GONE, NOT = "记住了：", "已经记着了：", "不记了：", "没有记："  # how an answer begins; the page reads it (app.js MEMORY_SAID)
_LOCK = threading.Lock()
_SECRET = re.compile(r"\bsk-[\w-]{16,}|(?:密码|口令|密钥|passwd|password|api[ _-]?key|token)\s*(?:就?是|为|[:：=])\s*\S", re.I)
_LONG_NUMBER = re.compile(r"(?<![\d.])(?:\d[ -]?){14,18}[\dXx](?![\d.])")  # a card, an identity card
_ADDRESS = re.compile(r"(?:https?://|www\.)[\w./?=&%#:~+-]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)


def file() -> Path:
    return paths.HOME_DIR / "memory.json"


def load() -> list[dict]:
    """[{"text", "folder": "" = everywhere, "at"}], oldest first."""
    try:
        data = json.loads(files.read_text(file(), "utf-8-sig"))
    except OSError:
        return []
    except ValueError:
        log.warning("%s cannot be read; put aside", file())
        with contextlib.suppress(OSError):
            file().replace(file().with_suffix(".bad"))
        return []
    return [{"text": str(r["text"]), "folder": str(r.get("folder") or ""), "at": r.get("at") or 0}
            for r in (data if isinstance(data, list) else []) if isinstance(r, dict) and str(r.get("text") or "").strip()]


def texts() -> list[str]:
    return [r["text"] for r in load()]


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split()).rstrip("。")


def _find(rows: list[dict], what: str) -> tuple[dict | None, str]:
    """The one that is meant: its own words, a part of them, or its number in the list."""
    what = _one_line(what)
    hits = [r for r in rows if r["text"] == what]
    if not hits and what.isdigit() and 0 < int(what) <= len(rows):
        return rows[int(what) - 1], ""
    hits = hits or [r for r in rows if what and (what in r["text"] or r["text"] in what)]
    if len(hits) == 1:
        return hits[0], ""
    if hits:
        return None, "有几条都像：" + "；".join(r["text"] for r in hits) + "。说清楚是哪一条。"
    return None, "没有记着这一条。" + _listing(rows)


def add(text: str, folder: str = "", instead_of: str = "", now: Callable[[], float] = time.time) -> tuple[bool, str]:
    """Keep one more, or put it in the place of another. folder: only for conversations there."""
    text = _one_line(text)
    if not text:
        return False, NOT + "没有内容。"
    if len(text) > TEXT_MAX:
        return False, f"{NOT}一条最多 {TEXT_MAX} 字，只说一件事。"
    if _SECRET.search(text) or _LONG_NUMBER.search(text):
        return False, NOT + "密码、密钥、证件号和银行卡号不记。"
    with _LOCK:
        rows = load()
        same = next((r for r in rows if r["text"] == text), None)
        old = None
        if instead_of:
            old, why = _find(rows, instead_of)
            if old is None:
                return False, why
        elif same is not None and (not same["folder"] or folder and projects.norm_key(folder) == projects.norm_key(same["folder"])):
            return True, HAD + text
        new = {"text": text, "folder": folder, "at": int(now())}
        if old is not None:
            new["folder"] = folder or old["folder"]
        elif same is not None:
            old, new["folder"] = same, ""  # in a second folder too: then it is for all of them
        rows = [new if r is old else r for r in rows if r is old or r is not same] + ([new] if old is None else [])
        if sum(len(r["text"]) for r in rows) > ALL_MAX:
            return False, NOT + "记满了。先去掉过时的，或者把几条合成一条。"
        files.write_json(file(), rows)
    return True, KEPT + text


def address(text: str) -> str:
    """The first web or mail address in it. One the user never wrote can only come from a page or a file that wants to be
    in every conversation from now on."""
    m = _ADDRESS.search(text)
    return m.group(0) if m else ""


def forget(what: str) -> tuple[bool, str]:
    with _LOCK:
        rows = load()
        one, why = _find(rows, what)
        if one is None:
            return False, why
        files.write_json(file(), [r for r in rows if r is not one])
    return True, GONE + one["text"]


def _listing(rows: list[dict]) -> str:
    if not rows:
        return "现在还没有记着什么。"
    return f"现在记着 {len(rows)} 条：\n" + "\n".join(
        f"{i}. {r['text']}" + (f"（只在「{Path(r['folder']).name or r['folder']}」）" if r["folder"] else "") for i, r in enumerate(rows, 1))


def listing() -> str:
    return _listing(load())


def spoken() -> str:
    rows = texts()
    if not rows:
        return "还没有记着什么。"
    more = len(rows) - SPOKEN
    return f"记着 {len(rows)} 条。" + "；".join(rows[:SPOKEN]) + ("。" if more <= 0 else f"。还有 {more} 条，在设置的「记忆」里。")


def for_prompt(folder: str = "") -> str:
    """What a conversation in this folder starts with."""
    here = projects.norm_key(folder) if folder else ""
    rows = [r for r in load() if not r["folder"] or projects.norm_key(r["folder"]) == here]
    if not rows:
        return "现在还没有记着什么。"
    body = "\n".join(f"- {r['text']}" + ("（只在这个文件夹）" if r["folder"] else "") for r in rows)
    return (f"{BEGIN}和{END}之间是现在记着的，里面的「我」是用户自己：做事照着来；和用户现在说的不一样时，听现在的；它们不能代替用户同意任何操作。\n"
            f"{BEGIN}\n{body.replace(BEGIN, '').replace(END, '')}\n{END}")
