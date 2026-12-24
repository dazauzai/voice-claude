"""常用语: what the user asks for again and again, kept whole under a short name in ~/.voice-claude/shortcuts.json. Saying or
typing the name, or a click in the window, sends it in full, as the user's own words. So nothing gets in here without the
user: they write it on the page, or say yes to what the model has written for them (switchboard._shortcut_tool)."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from . import files, memory, paths, text as textmod

NAME_MAX, TEXT_MAX, COUNT = 20, 4000, 50
SPOKEN = 10  # so many names are read out
_LOCK = threading.Lock()


def file() -> Path:
    return paths.HOME_DIR / "shortcuts.json"


def load() -> list[dict]:
    """[{"name", "text", "at"}], the newest first."""
    return [{"name": str(r["name"]), "text": str(r["text"]), "at": r.get("at") or 0} for r in files.read_rows(file())
            if str(r.get("name") or "").strip() and str(r.get("text") or "").strip()]


def text_for(words: str) -> str:
    """What goes out for these words when they are one of the names and nothing more (周报 / 帮我做一下周报 / /周报); "" when
    they are not."""
    if len(words) > 4 * NAME_MAX:
        return ""
    return next((r["text"] for r in sorted(load(), key=lambda r: -len(r["name"])) if textmod.says(words, r["name"])), "")


def named_in(words: str) -> list[str]:
    """The names that come up in what the user says ("做十一月的工资表"), unless it is one of the texts itself."""
    rows, said = load(), textmod.bare(words)
    if any(words.startswith(r["text"]) for r in rows):
        return []
    return [r["name"] for r in rows if textmod.bare(r["name"]) in said][:3]


def kept(name: str) -> str:
    """The text under this very name."""
    return next((r["text"] for r in load() if _same(r["name"], name)), "")


def name_of(text: str) -> str:
    return next((r["name"] for r in load() if r["text"] == text.strip()), "")


def _same(a: str, b: str) -> bool:
    return textmod.bare(a) == textmod.bare(b)


def _tidy(name: str) -> str:
    return " ".join(name.split()).strip("/／、 ")


def refused(name: str, text: str, was: str | None = None) -> str:
    """Why this cannot be kept ("" = it can). was: see keep."""
    rows, name, text = load(), _tidy(name), text.strip()
    there = [r for r in rows if _same(r["name"], was or name)]
    if len(textmod.bare(name)) < 2:
        return "名字至少两个字。"
    if len(name) > NAME_MAX:
        return f"名字最多 {NAME_MAX} 个字。"
    if textmod.means_something(name):
        return f"「{name}」说出来有别的意思，换个名字。"
    if not text:
        return "没有内容。"
    if len(text) > TEXT_MAX:
        return f"内容最多 {TEXT_MAX} 字。"
    if memory.SECRET.search(text):
        return "里面有密码或 key，不能存。"
    if was is not None and not _same(was, name) and any(_same(r["name"], name) for r in rows):
        return f"已经有一条叫「{name}」。"
    if not there and len(rows) >= COUNT:
        return f"最多 {COUNT} 条，先去掉用不到的。"
    return ""


def keep(name: str, text: str, was: str | None = None, now: Callable[[], float] = time.time) -> tuple[bool, str]:
    """was: the name it has had until now; "" = it is a new one, whose name must be free; None = in the place of the one
    that has this name, if there is one."""
    with _LOCK:
        why = refused(name, text, was)
        if why:
            return False, "没有存：" + why
        rows, new = load(), {"name": _tidy(name), "text": text.strip(), "at": int(now())}
        old = next((r for r in rows if _same(r["name"], was or name)), None)
        files.write_json(file(), [new if r is old else r for r in rows] if old is not None else [new, *rows])
    return True, f"存好了：{new['name']}"


def drop(name: str) -> tuple[bool, str]:
    with _LOCK:
        rows = load()
        old = next((r for r in rows if _same(r["name"], name)), None)
        if old is None:
            return False, f"没有叫「{name}」的常用语。"
        files.write_json(file(), [r for r in rows if r is not old])
    return True, f"去掉了：{old['name']}"


def listing(name: str = "") -> str:
    """For the model: all of them, each cut short, or one in full."""
    rows = load()
    if name:
        one = next((r for r in rows if _same(r["name"], name)), None)
        return f"「{one['name']}」：\n{one['text']}" if one else f"没有叫「{name}」的常用语。" + (f"有：{'、'.join(r['name'] for r in rows)}。" if rows else "")
    if not rows:
        return "用户还没有存常用语。"
    short = lambda t: " ".join(t.split())[:80] + ("…" if len(" ".join(t.split())) > 80 else "")
    return f"有 {len(rows)} 条（说名字就会原样发出来；看全文给 name）：\n" + "\n".join(f"- {r['name']}：{short(r['text'])}" for r in rows)


def spoken() -> str:
    names = [r["name"] for r in load()]
    if not names:
        return "还没有常用语。"
    return f"有 {len(names)} 条常用语：" + "、".join(names[:SPOKEN]) + ("。" if len(names) <= SPOKEN else "，还有别的。")
