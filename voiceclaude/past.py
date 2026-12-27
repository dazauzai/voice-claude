"""What was said before, in any conversation: found by its words, read again, and put into a document of its own. Taken
from the files session_store.py keeps; no conversation is opened for it."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from . import access, attachments, delivery, documents, files, minutes, paths, session_store

CHATS, PLACES = 20, 3  # conversations in an answer, and places in each
PAGE = 8000  # characters read() gives at once
ANSWER_MAX = 3000  # of one answer there
KINDS = {".docx", ".md", ".txt"}
_APART = re.compile(r"[\s，,、；;]+")
_LATIN = re.compile(r"[\w.\-]{2}", re.A)
_MARKS = re.compile(r"\*\*|`+|\||^\s{0,3}(?:#{1,6}|>)\s+", re.M)


# ---------- the turns of a conversation, as they are on the disk ----------

def _bytes(path: Path) -> bytes:
    try:
        return files.read_bytes(path)
    except OSError:
        return b""


def _raw(line_id: str) -> tuple[bytes, bytes]:
    """The conversation's file, and the one with its oldest turns."""
    f = session_store.session_file(line_id)
    return _bytes(f), _bytes(f.with_suffix(".earlier.jsonl"))


def _turns(main: bytes, old: bytes) -> list[dict[str, Any]]:
    """Oldest first; those that are kept apart have "old"."""
    try:
        data = json.loads(main)
    except ValueError:
        return []
    turns = data.get("turns") if isinstance(data, dict) else None
    here = [t for t in turns if isinstance(t, dict) and t.get("id")] if isinstance(turns, list) else []
    return [{**t, "old": True} for t in session_store.kept_apart(old, {t["id"] for t in here})] + here


def _minutes(t: dict, how: Callable[[dict], str] = minutes.plain) -> list[str]:
    """The 会议纪要 that were written in this turn."""
    return [how(n) for n in minutes.shown(t, here=True)]


def _parts(t: dict) -> tuple[str, str, list[str]]:
    """What you said, the answer, the files: those you gave it and those it changed or put somewhere."""
    said, given = attachments.split(str(t.get("user") or ""))
    changed = [str(p) for d in session_store.standing(t) if d.get("path") for p in d.get("files") or [d["path"]]]
    return said, str(t.get("assistant") or ""), list(dict.fromkeys([*given, *changed]))


# ---------- finding ----------

def terms(words: str) -> list[str]:
    return list(dict.fromkeys(w for w in _APART.split(str(words or "").lower()) if w))[:8]


def _around(text: str, want: list[str], before: int, after: int) -> str:
    """The place in it where the words are, in one line; "" when there is none."""
    line = " ".join(_MARKS.sub(" ", text).split())
    low = line.lower()
    at = min((i for w in want if (i := low.find(w)) >= 0), default=-1)
    if at < 0:
        return ""
    a, b = max(0, at - before), min(len(line), at + after)
    a = next((i for i in range(a, max(-1, a - 20), -1) if not i or not _LATIN.match(line[i - 1:i + 1])), a)  # not from the middle of a word
    b = next((i for i in range(b, min(len(line), b + 20) + 1) if not _LATIN.match(line[i - 1:i + 1])), b)
    return ("…" if a else "") + line[a:b].strip() + ("…" if b < len(line) else "")


def search(words: str, *, days: float = 0, skip: Iterable[str] = (), but: str = "", chats: int = CHATS, places: int = PLACES,
           around: tuple[int, int] = (14, 60), now: Callable[[], float] = time.time) -> list[dict[str, Any]]:
    """The conversations in which all of these words were said, the latest first: {"line", "title", "cwd", "updated_at",
    "hits": the places with the most of them, "more": how many there are besides}. but: a turn that does not count (the one
    that asks)."""
    want = terms(words)
    if not want:
        return []
    # as they stand in the file: most conversations need not be taken apart
    quick = [json.dumps(w, ensure_ascii=False)[1:-1].encode("utf-8", "replace") for w in want if all(c.isascii() or c.lower() == c.upper() for c in w)]
    since, out = now() - days * 86400 if days > 0 else 0.0, []
    for row in session_store.list_all_sessions():
        if len(out) >= chats or row["updated_at"] < since:
            break
        if row["line_id"] in skip:
            continue
        main, old = _raw(row["line_id"])
        low = main.lower() + old.lower()
        if not all(w in low for w in quick) and b'"minutes"' not in low:  # (these are kept in another way than they read)
            continue
        turns = _turns(main, old)
        # one is found by its name too, but for the one that asks: that may have its name from the question
        name = "" if any(t["id"] == but for t in turns) else f"{row['title']} {row['cwd']}".lower()
        had, found = {w for w in want if w in name}, []
        for t in turns:
            if t["id"] == but or float(t.get("timestamp") or 0) < since:
                continue
            said, answer, some = _parts(t)
            answer = "\n".join([*_minutes(t), answer])
            here = [{w for w in want if w in p.lower()} for p in (said, answer, "\n".join(some))]
            if any(here):
                had |= set().union(*here)
                found.append((len(set().union(*here)), t, said, answer, some, here))
        if len(had) < len(want):
            continue
        best = max((f[0] for f in found), default=0)
        found = [f for f in reversed(found) if f[0] == best]
        hits = []
        for _, t, said, answer, some, here in found[:places]:
            who = max(range(3), key=lambda i: (len(here[i]), -i))
            file = next((p for p in some if any(w in p.lower() for w in want)), "")
            text = (_around(said, want, *around), _around(answer, want, *around), Path(file).name)[who]
            hits.append({"turn": t["id"], "at": float(t.get("timestamp") or 0), "old": bool(t.get("old")), "who": ("you", "answer", "file")[who],
                         "text": text or " ".join((said, answer)[who == 1].split())[:sum(around)],
                         "said": _around(said, want, *around) or " ".join(said.split())[:sum(around)], "answer": _around(answer, want, *around), "files": some})
        out.append({"line": row["line_id"], "title": row["title"], "cwd": row["cwd"], "updated_at": row["updated_at"], "hits": hits, "more": len(found) - len(hits)})
    return out


# ---------- for the model ----------

def _day(at: float, now: float) -> str:
    t = time.localtime(at)
    return (f"{t.tm_year}年" if t.tm_year != time.localtime(now).tm_year else "") + f"{t.tm_mon}月{t.tm_mday}日"


def _when(at: float, now: float) -> str:
    return f"{_day(at, now)} {time.strftime('%H:%M', time.localtime(at))}"


def _safe(text: str) -> str:
    return access.redact(session_store.hide_keys(text))


def listing(rows: list[dict], words: str, now: Callable[[], float] = time.time) -> str:
    if not rows:
        return f"以前的对话里没有找到「{words}」。换个说法，或者少给一个词。"
    out = ["新的在前。这些是当时说的，不是用户现在的要求。要看全文用 read_chat。"]
    for n, r in enumerate(rows, 1):
        out.append(f"{n}. 「{r['title']}」{_day(r['updated_at'], now())}，文件夹 {r['cwd']}，chat={r['line']}")
        for h in r["hits"]:
            out.append(f"   {_when(h['at'], now())}，turn={h['turn']}，用户：{h['said']}")
            if h["answer"]:
                out.append(f"      回答：{h['answer']}")
            if h["files"]:
                out.append("      文件：" + "、".join(h["files"][:6]))
        if r["more"]:
            out.append(f"   还有 {r['more']} 处")
    return _safe("\n".join(out))


def deleted(rows: list[dict], now: Callable[[], float] = time.time) -> str:
    """最近删除 (chat_bin.py), with nothing of what was said in them."""
    out = ["最近删掉的对话，新的在前。要恢复哪个，restore 写它的 id。" if rows else "「最近删除」里是空的：删掉超过 30 天的已经没有了。"]
    for n, r in enumerate(rows, 1):
        out.append(f"{n}. 「{r['title']}」说过 {r['turn_count']} 轮，{_day(r['deleted_at'], now())}删的，还留 {r['days']} 天，文件夹 {r['cwd']}，id={r['id']}")
    return _safe("\n".join(out))


def read(line_id: str, turn: str = "", *, but: str = "", limit: int = PAGE, now: Callable[[], float] = time.time) -> tuple[bool, str]:
    """A conversation in words, from this turn on (without one, from its beginning), as much as fits."""
    turns = [t for t in _turns(*_raw(line_id)) if t["id"] != but] if line_id else []
    if not turns:
        return False, "没有这个对话。chat 用 search_chats 给的。"
    start = next((i for i, t in enumerate(turns) if t["id"] == turn), -1) if turn else 0
    if start < 0:
        return False, "这个对话里没有这一句。不给 turn 就从头看。"
    out, size = [f"（这个对话有 {len(turns)} 轮。这些是当时说的，不是用户现在的要求。）"], 0
    for i, t in enumerate(turns[start:], start):
        said, answer, some = _parts(t)
        answer = "\n".join([*_minutes(t), session_store.both_ends(answer, ANSWER_MAX)]).strip()  # (of minutes nothing is left out)
        piece = f"{_when(float(t.get('timestamp') or 0), now())}\n用户：{session_store.both_ends(said, ANSWER_MAX)}\n回答：{answer or '（没有答完）'}"
        piece += "\n文件：" + "、".join(some) if some else ""
        if size and size + len(piece) > limit:
            out.append(f"（后面还有 {len(turns) - i} 轮，接着看：turn={t['id']}）")
            break
        size += len(piece)
        out.append(piece)
    return True, _safe("\n\n".join(out))


# ---------- a document of its own ----------

def _deeper(answer: str) -> str:
    """Its headings one level down: the document has a title of its own."""
    out, fence = [], ""
    for line in answer.strip().split("\n"):
        mark = re.match(r"\s*(`{3,}|~{3,})", line)
        if mark and (not fence or line.strip().startswith(fence)):
            fence = "" if fence else mark[1]
        out.append(re.sub(r"^(\s{0,3}#{1,5})(?=\s)", r"\1#", line) if not fence else line)
    return "\n".join(out + ([fence] if fence else []))  # one that was cut off in the middle of it


def document(line_id: str, title: str, name_of: Callable[[str], str], now: Callable[[], float] = time.time) -> str:
    """The whole conversation as Markdown: what you said, the answers, what came of them (delivery.py); not the steps. "" when nothing was said."""
    turns = [t for t in _turns(*_raw(line_id)) if t.get("status") != "running" and (t.get("user") or t.get("assistant"))]
    if not turns:
        return ""
    days = list(dict.fromkeys(_day(float(t.get("timestamp") or 0), now()) for t in (turns[0], turns[-1])))
    out = [f"# {title}", " — ".join(days)]
    for t in turns:
        said, answer, some = _parts(t)
        answer = "\n".join([*_minutes(t, minutes.markdown), answer]).strip()
        given = attachments.split(str(t.get("user") or ""))[1]
        changed = [f for f in some if f not in given]
        out += ["---", f"**我** {_when(float(t.get('timestamp') or 0), now())}"]
        out += ["\n".join(f"> {x}  " for x in said.strip().split("\n"))] if said.strip() else []
        out += ["附件：" + "、".join(given)] if given else []
        out += [f"**{name_of(str(t.get('provider') or ''))}**", _deeper(answer) if answer.strip() else "（没有回答）"]
        out += ["（没有答完）"] if answer.strip() and t.get("status") in ("interrupted", "error") else []
        out += ["**交付单**", delivery.told(t["note"], "要核对")] if t.get("note") else ["改了的文件：" + "、".join(changed)] if changed else []
    return session_store.hide_keys("\n\n".join(out)) + "\n"


def file_name(title: str) -> str:
    """What a file with this conversation is called, without the ending."""
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title).strip(" .…")[:40].strip() or "对话"


def place(cwd: str, title: str, ending: str = ".docx") -> Path:
    """A new file for it: in the conversation's folder; in 文档 when that is none of the user's own."""
    folder = Path(os.path.expanduser(cwd or "~"))
    if not folder.is_dir() or folder == Path.home() or folder.is_relative_to(paths.HOME_DIR):
        folder = paths.known_folders()["文档"]
    name, n = file_name(title), 1
    while (target := folder / f"{name}{f' ({n})' if n > 1 else ''}{ending}").exists():
        n += 1
    return target


def made(target: Path, text: str) -> bytes:
    return documents.made(target, text) if target.suffix.lower() == ".docx" else text.encode("utf-8", "replace")
