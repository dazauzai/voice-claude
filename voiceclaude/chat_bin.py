"""最近删除: a conversation that the user deletes stays for 30 days, with all that belongs to it, in a folder of its own under
sessions/deleted/. The list, the search and the models look beside that folder only, so for them it is gone; brought back, it is as it was.
(In Windows' recycle bin it would be four files whose names nobody knows.)

The folder is called by the conversation's file and the millisecond it was deleted in: a project's conversation has the same name every time,
and can be deleted more than once."""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, Container

from . import files, session_store

log = logging.getLogger(__name__)

DAYS = 30
_ITS = (".files", ".earlier.jsonl", ".context.jsonl", ".json")  # all that belongs to one; its own file last: while that is there, it is in the list
_NAME = re.compile(r"(.+)\.(\d{13})", re.A)
_lock = threading.RLock()


def _folder() -> Path:
    return session_store.sessions_dir() / "deleted"


def _all() -> list[tuple[Path, str, float]]:
    """(where it lies, what its file is called, when it was deleted)"""
    with suppress(OSError):
        named = [(d, _NAME.fullmatch(d.name)) for d in _folder().iterdir()]
        return [(d, m[1], int(m[2]) / 1000) for d, m in named if m]
    return []


def _move(some: list[tuple[Path, Path]]) -> None:
    """All of them that are there, or none. OSError: something holds on to one."""
    done = []
    try:
        for a, b in some:
            if a.exists():
                files.move(a, b)
                done.append((a, b))
    except OSError:
        for a, b in reversed(done):
            with suppress(OSError):
                files.move(b, a)
        raise


def put(store: session_store.SessionStore) -> str | None:
    """A conversation that is closed goes in here. What it is called here; "" when nothing was ever said in it: that one is just gone. None:
    something holds on to one of its files, and it is where it was."""
    with _lock, store.lock:
        store.flush()
        store.retire()
        if store.blank or not store.path.exists():
            return "" if store.delete_file() else None
        name = store.path.stem
        to = _folder() / f"{name}.{int(time.time() * 1000)}"
        try:
            to.mkdir(parents=True)
            _move([(store.path.with_suffix(s), to / (name + s)) for s in _ITS])
        except OSError as e:
            log.warning("could not put %s away (%s)", store.path.name, e)
            with suppress(OSError):
                to.rmdir()
            return None
        return to.name


def listing() -> list[dict[str, Any]]:
    """The latest deleted first: what the sidebar has of each, and "id": what it is called here, "deleted_at", "days": how many it still stays."""
    now, out = time.time(), []
    for d, name, at in _all():
        row = session_store.listed(d / f"{name}.json")
        if row is not None:
            out.append({**row, "id": d.name, "deleted_at": at, "days": min(DAYS, max(1, math.ceil(DAYS - (now - at) / 86400)))})
    return sorted(out, key=lambda r: -r["deleted_at"])


def back(which: str, taken: Container[str] = ()) -> str:
    """It is in the list again, as it was. The id it has now: another one when its own is taken by now (a project has begun a new conversation).
    "": it is not in here. OSError: something holds on to one of its files, and it stays in here."""
    with _lock:
        d, name = next(((d, name) for d, name, _ in _all() if d.name == which), (None, ""))
        if d is None:
            return ""
        own = d / f"{name}.json"
        data = json.loads(files.read_text(own))
        line_id = str(data.get("line_id") or name)
        home = session_store.session_file(line_id)
        if line_id in taken or any(home.with_suffix(s).exists() for s in _ITS):
            line_id = "chat-" + uuid.uuid4().hex[:8]
            home = session_store.session_file(line_id)
            files.write_json(own, {**data, "line_id": line_id})
        _move([(d / (name + s), home.with_suffix(s)) for s in _ITS])
        with suppress(OSError):
            d.rmdir()
        return line_id


def drop(which: str | None) -> bool:
    """One of them (None: every one) is deleted for good. False: something holds on to a file."""
    with _lock:
        return all([_clear(d) for d, *_ in _all() if which is None or d.name == which])


def forget_old() -> None:
    """Those that have been in here for 30 days are deleted for good."""
    with _lock:
        for d, _, at in _all():
            if time.time() - at > DAYS * 86400:
                _clear(d)


def _clear(d: Path) -> bool:
    try:
        files.remove_folder(d)
        return True
    except OSError as e:
        log.warning("could not remove %s (%s)", d.name, e)
        return False
