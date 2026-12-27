"""The way back: what some turns did to files, taken back from the last change to the first (SessionStore.rollback). A file
gets the content it had, a new one goes, one that was moved, renamed or deleted goes back to its place. Left alone: a file whose
content somebody has changed since, one that is not there any more, and a place that another file has taken by now. One that may
hold what you have saved yourself in between goes back only when you have said so. What could not go back can be tried again, and
that is only what is still left."""
from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

from . import files, moves, recycle

log = logging.getLogger(__name__)

MAX_SNAPSHOT_BYTES = 20 * 1024 * 1024  # a larger file is changed without a copy: it cannot be rolled back (and says so)


def snapshot(path: str | Path) -> tuple[bool, bytes | None]:
    """(the file is there, its bytes); (True, None) for one too large to keep or not readable."""
    p = Path(path)
    if not p.is_file():
        return False, None
    try:
        return True, p.read_bytes() if p.stat().st_size <= MAX_SNAPSHOT_BYTES else None
    except OSError:
        return True, None


def fingerprint(path: str | Path) -> str:
    """Of what is in the file now; "" when there is none, "?" when what is there cannot be read."""
    try:
        with open(moves.long(path), "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError:
        return ""
    except OSError:
        return "?"


class Disk(moves.Disk):
    """The files as they are."""
    from_bin = False

    def move(self, a: str, b: str, stop: threading.Event | None = None) -> None:
        if os.path.isdir(moves.long(a)) and not moves.within(moves.key(a), moves.key(b)) and moves.only_folders(b):  # 输出 was deleted, and something new was written there
            for up, _, _ in os.walk(moves.long(b, always=True), topdown=False):
                with contextlib.suppress(OSError):
                    os.rmdir(up)
        super().move(a, b, stop)
        if recycle.holds(a):
            recycle.drop_note(a)
            self.from_bin = True

    def fingerprint(self, p: str) -> str:
        return fingerprint(p)

    def which(self, p: str, looks: bool) -> int:
        return moves.which(p, looks)

    def sweep(self, p: str) -> None:
        moves.sweep(p)

    def write(self, p: str, raw: bytes) -> None:
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        files.overwrite(Path(p), raw, snapshot(p)[1])

    def delete(self, p: str) -> None:
        Path(p).unlink()

    def tidy(self, made: list[str], emptied: list[str]) -> None:
        """The folders that were made for a move go again, and those that went with it are there again."""
        for d in reversed(made):
            moves.gone(d)
        for d in emptied:
            with contextlib.suppress(OSError):
                os.makedirs(moves.long(d), exist_ok=True)
        if self.from_bin:
            recycle.show()


class Thought(Disk):
    """The files as they would be by now. Nothing is touched: this is how it is known beforehand what will come of it."""

    def __init__(self):
        super().__init__()
        self.went: list[dict[str, str] | tuple[str, str]] = []  # files: where they are -> where they were, "" for a place they left; or one folder
        self.has: dict[tuple[str, bool], str] = {}  # what would have been written, as its fingerprint; "" for what would be deleted

    def _now(self, p: str) -> tuple[str, bool]:
        """Where that is now what would be at p; False: nothing of now would be there."""
        p = moves.key(p)
        for step in reversed(self.went):
            if isinstance(step, dict):
                if p in step:
                    if not step[p]:
                        return p, False
                    p = step[p]
            elif moves.within(p, step[1]):
                p = step[0] + p[len(step[1]):]
            elif moves.within(p, step[0]):
                return p, False
        return p, True

    def which(self, p: str, looks: bool) -> int:
        at, there = self._now(p)
        return moves.which(at, looks) if there and self.has.get((at, there)) != "" else 0

    def sweep(self, p: str) -> None:
        pass

    def fingerprint(self, p: str) -> str:
        at = self._now(p)
        return self.has[at] if at in self.has else fingerprint(at[0]) if at[1] else ""

    def there(self, p: str) -> bool:
        at = self._now(p)
        return bool(self.has[at]) if at in self.has else at[1] and moves.there(at[0])

    def move(self, a: str, b: str, stop: threading.Event | None = None) -> None:
        if not self.there(a):
            at, there = self._now(a)
            raise moves.absent(at) if there else FileNotFoundError(2, "gone", a)
        x, y = moves.key(a), moves.key(b)
        if x == y:
            return
        folder, up = self._is_folder(a), next(filter(self.there, itertools.islice(moves.upward(y), 1, None)), "")
        if up and not self._is_folder(up) or self.there(b) and not (folder and not moves.within(x, y) and self._only_folders(b)):
            raise FileExistsError(17, "taken", b)
        if self.there(b):
            self.went.append({y: ""})
        if folder:
            self.went.append((x, y))
            return
        if not self.went or not isinstance(self.went[-1], dict):
            self.went.append({})
        step = self.went[-1]
        step[y], step[x] = step.get(x) or x, ""

    def _is_folder(self, p: str) -> bool:
        at = self._now(p)
        return self.has.get(at) == "folder" or os.path.isdir(moves.long(at[0]))

    def _came_into(self, k: str) -> set[str]:
        return {p for step in self.went for p in (step if isinstance(step, dict) else step[1:]) if p != k and moves.within(p, k)}

    def _only_folders(self, p: str) -> bool:
        at, k, some = self._now(p), moves.key(p), []
        if self.has.get(at) != "folder":
            try:
                f = moves.entry(at[0])
                if not f.folder or f.link:
                    return False
                some = [os.path.join(k, os.path.relpath(q, at[0])) for q in moves.files_in(at[0])]
            except OSError:
                return False
        return not any(self.there(q) and not self._only_folders(q) for q in {*some, *self._came_into(k)})

    def write(self, p: str, raw: bytes) -> None:
        self.has[self._now(p)] = hashlib.sha256(raw).hexdigest()

    def delete(self, p: str) -> None:
        self.has[self._now(p)] = ""

    def tidy(self, made: list[str], emptied: list[str]) -> None:
        for d in map(moves.key, reversed(made)):
            at, there = self._now(d)
            names = os.listdir(moves.long(at)) if there and os.path.isdir(moves.long(at)) else []
            if there and not any(map(self.there, self._came_into(d) | {os.path.join(d, n) for n in names})):
                self.went.append({d: ""})
        for d in emptied:
            self.has[self._now(d)] = "folder"


Done = list[tuple[dict[str, Any], dict | None, Callable[[str], str] | None]]


def put_back(records: list[dict[str, Any]], kept: Callable[[str], bytes | None], so_far: Callable[[Done, int], Any] | None,
             stop: threading.Event | None = None, yours: bool = False) -> dict[str, Any]:
    """records: the changes, the oldest first; kept: the content that was put by under its hash. so_far is to write down what is
    done, after the changes that follow a list of moves and after the list: should the program end, the rest is gone on with. It
    gets the records that something came of, the last one first, each with what is still to be done of its moves (None: nothing)
    and with where the files are that it has moved back, by where they were; and how many of them it had already. None: it is
    only worked out what would come of it. stop ends it between two files. yours: those that may hold what you have saved too.

    What came of it, all of them paths but for the words: restored, deleted, moved (the places where files are again), changed,
    lost, thrown out (of the bin) and replaced (thrown out, and another one has its place; all left alone), skipped (nothing was put by), stuck {place: why nothing went back there},
    yours {a file that may hold what you have saved, left alone: is it a new one, that would go?}, ok, what
    (is moved), message, rest (of it, but for what is moved), away (every name that did not go back, for the model)."""
    dry = so_far is None
    disk = Thought() if dry else Disk()
    out: dict[str, Any] = {"restored": [], "deleted": [], "changed": [], "skipped": [], "moved": [], "stuck": {}, "lost": [], "thrown_out": [], "replaced": [], "yours": {}}
    done: Done = []
    folders: set[str] = set()  # the keys of those among what is moved that are folders
    records = [*records]
    while records:
        changes, had = [], len(done)
        while records and records[-1]["action"] != "move":
            changes.append(records.pop())
        if changes:
            _contents(changes[::-1], kept, disk, out, done, yours)
        else:
            folders = _moves(records.pop(), kept, disk, out, done, folders, stop)
        if so_far and len(done) > had:
            so_far(done, had)
    gone = {moves.key(p) for p in out["deleted"]}
    for kind in ("moved", "restored"):  # one that was new goes for good
        out[kind] = [p for p in out[kind] if moves.key(p) not in gone]
    out["ok"] = bool(out["restored"] or out["deleted"] or out["moved"])
    n, of_them = len(out["moved"]), sum(moves.key(p) in folders for p in out["moved"])
    out["what"] = (_names(out["moved"]) + " " if n <= 2 else moves.counted(n - of_them, of_them)) if n else ""
    rest = _in_words(out, dry)
    parts = ([f"把 {out['what']}放回原处" if dry else f"{out['what']}放回了原处"] if n else []) + rest
    out["rest"], out["message"] = ("，".join(p) + "。" if p else "" for p in (rest, parts))
    out["message"] = out["message"] or "没有要恢复的文件改动。"
    out["away"] = "\n".join([f"{p}：{why}" for p, why in out["stuck"].items()][:20] + ([f"…还有 {len(out['stuck']) - 20} 个"] if len(out["stuck"]) > 20 else []))
    return out


def _perhaps_yours(changes: list[dict]) -> bool:
    """One file, the oldest change first: does it hold, or did it hold in between, what somebody else has written there? You perhaps."""
    known: set[str] = set()
    for d in changes:
        before = d.get("before_file") or ""
        if d.get("yours") == "perhaps" or known and before and before not in known:
            return True
        known |= {before, d.get("after_hash") or ""}
    return False


def _contents(records: list[dict], kept: Callable[[str], bytes | None], disk: Disk, out: dict[str, Any], done: Done, yours: bool) -> None:
    changes: dict[str, list[dict]] = {}  # file -> what was done to it
    for d in records:
        changes.setdefault(os.path.normcase(d["path"]), []).append(d)
    held = _in_one_of(out["stuck"])

    def note(what: str, p: str) -> None:
        if p not in out[what]:
            out[what].append(p)
    for some in changes.values():
        d, last = some[0], some[-1]
        p, target = str(Path(d["path"])), None
        if held(p):  # it is still where it was moved to
            continue
        if d.get("in_bin"):
            out["stuck"][p] = IN_THE_BIN
            continue
        now, created = disk.fingerprint(p), d["action"] == "create"
        if not created:
            target = kept(d.get("before_file", ""))
            if target is None and isinstance(d.get("before"), str):
                target = d["before"].encode("utf-8")  # a record from the first version of this file
            if target is None:
                note("skipped", p)
                continue
        was = last.get("after_hash")
        if was is None and isinstance(last.get("after"), str):
            was = hashlib.sha256(last["after"].encode("utf-8")).hexdigest()
        if now == ("" if created else hashlib.sha256(target).hexdigest()):  # already as it was
            done += [(d, None, None) for d in some]
            continue
        if now != (was or ""):
            note("changed" if now else "lost", p)
            continue
        if not yours and _perhaps_yours(some):
            out["yours"][p] = created
            continue
        try:
            if created:
                disk.delete(p)
            else:
                disk.write(p, target)
            done += [(d, None, None) for d in some]
        except OSError as e:
            log.warning("rollback failed for %s: %s", p, e)
            note("skipped", p)
            continue
        note("deleted" if created else "restored", p)


def _in_one_of(places: Iterable[str]) -> Callable[[str], str]:
    """Which of these places something is, or lies in; "" when it is none."""
    at = {moves.key(p): p for p in places}
    return lambda p: next((at[up] for up in moves.upward(moves.key(p)) if up in at), "") if at else ""


def kept_steps(data: bytes | None) -> dict | None:
    """What was kept of a list of moves (session_store.record_moves). None: it cannot be read any more."""
    try:
        what = json.loads((data or b"").decode("utf-8", "surrogatepass"))
        return {**what, "steps": [[a, b, *more] for a, b, *more in what["steps"]]}
    except (ValueError, KeyError, TypeError):
        return None


def _moves(d: dict, kept: Callable[[str], bytes | None], disk: Disk, out: dict[str, Any], done: Done, folders: set[str], stop: threading.Event | None) -> set[str]:
    """One list of moves, from its last step to its first. The keys of the folders among what is moved by now."""
    what = kept_steps(kept(d.get("before_file", "")))
    if what is None:
        out["skipped"].append(d["path"])
        return folders
    numbers, kept_so = what.get("numbers") or [0] * len(what["steps"]), what["steps"]
    if now := d.get("now"):  # what was deleted goes back into its folder, wherever a later list has put that
        what = {**what, "steps": [[os.path.join(now(os.path.dirname(a)), os.path.basename(a)), *more] for a, *more in kept_so]}
    steps = [(s[1], s[0]) for s in reversed(what["steps"])]
    number, waits = dict(zip(steps, reversed(numbers))), {a: b for a, b in steps if moves.parked(a)}  # a name that was only for a moment -> where that file belongs
    home, was_at = {s: waits.get(s[1], s[1]) for s in steps}, dict(zip(steps, (s[0] for s in reversed(kept_so))))
    not_gone = _not_now(steps, number, home, disk, out["stuck"])
    todo = [s for s in steps if s not in not_gone]
    went, failed = moves.run(todo, disk, stop)
    not_gone = {s: why for s, why in not_gone.items() if why} | {todo[n]: e for n, e in failed.items()}
    back = {a: b for a, b in went if not moves.parked(b)}
    stuck, lost, thrown_out, replaced, left, reached = {}, {}, {}, {}, set(), set(back.values())
    for s, why in not_gone.items():
        place = home[s]
        if isinstance(why, FileNotFoundError) and number[s] and disk.which(s[0], number[s] < 0) == number[s]:  # it is there: a file is where its folder was
            why = FileExistsError(17, "taken", place)
        taken = isinstance(why, FileExistsError)
        if place in reached or taken and not (number[s] or what.get("over")):  # the program ended before it came to this step: it is at home
            continue
        if not isinstance(why, FileNotFoundError):
            stuck.setdefault(place, why if isinstance(why, str) else TAKEN if taken else moves.why_not(why))
            left.add((s[1], s[0]))
        elif now and number[s] and disk.which(now(was_at[s]), number[s] < 0) == number[s]:  # nor to this one, and a later list has moved it
            continue
        elif not disk.there(place):
            (thrown_out if recycle.holds(s[0]) else lost)[place] = True
        elif what.get("over") and number[s] and recycle.holds(s[0]) and place not in out["stuck"] and disk.which(place, number[s] < 0) != number[s]:
            replaced[place] = True
    if back or not stuck:
        disk.tidy(what["made"], what["emptied"])
    whole = {s[0] for s in what["steps"] if len(s) > 2}
    if not steps:  # a folder with nothing in it, that went to another drive
        whole = {p for p in what["emptied"] if os.path.dirname(p) not in what["emptied"]}
        back = {p: p for p in whole if disk.there(p)}
        stuck = {p: disk.off(p) or "没有权限打开那个文件夹" for p in whole - {*back}}
    now, came_from = moves.places(went), {moves.key(a) for a, _ in steps}
    out["stuck"] = {now(p): why for p, why in out["stuck"].items() if moves.key(p) not in came_from} | stuck
    out["lost"] += lost
    out["thrown_out"] += thrown_out
    out["replaced"] += replaced
    for kind in ("restored", "changed", "skipped", "moved"):  # they are there now
        out[kind] = list(dict.fromkeys(map(now, out[kind])))
    out["yours"] = {now(p): new for p, new in out["yours"].items()}
    folders = {moves.key(now(p)) for p in folders} | {moves.key(b) for b in back.values() if b in whole}
    have, made = set(out["moved"]), {moves.key(p) for p in what["made"]}
    out["moved"] = [p for p in out["moved"] if moves.key(p) not in made or disk.there(p)] + [b for b in reversed(back.values()) if b not in have]
    for n, (r, w, f) in enumerate(done):  # what a later list had put into a folder has gone home with it
        if w:
            done[n] = r, {**w, "steps": [[now(s[0]), now(s[1]), *s[2:]] for s in w["steps"]]}, f
    keep = [n for n, s in enumerate(what["steps"]) if (s[0], s[1]) in left]
    rest = {**what, "steps": [[s[0], now(s[1]), *s[2:]] for s in map(kept_so.__getitem__, keep)], "numbers": [numbers[n] for n in keep]}
    done.append((d, rest if stuck else None, now))
    return folders


TAKEN, IN_THE_BIN = "原来的位置已经有别的文件", "在回收站里，要先拿回来"


def _not_now(steps: list[tuple[str, str]], number: dict[tuple[str, str], int | None], home: dict[tuple[str, str], str], disk: Disk,
             stuck: dict[str, str]) -> dict[tuple[str, str], str | OSError]:
    """The steps that are not to be tried, and why; "": the file is at home already."""
    out, held, ours = {}, _in_one_of(stuck), {n for n in number.values() if n}
    for s in steps:
        n = number[s]
        if n is None:
            disk.sweep(s[0])
            disk.sweep(s[1])
        if at := held(s[0]) or held(os.path.dirname(s[1])):  # a later list has not come back: what is there now is somebody else's, and its folder is awaited
            out[s] = stuck[at]
        elif why := disk.off(s[0]) or disk.off(s[1]) or ("它的文件夹也在回收站里，要先拿回来" if recycle.inside(s[1]) else ""):
            out[s] = why
        elif n:
            at_home, there = (disk.which(p, n < 0) for p in (home[s], s[0]))
            if at_home == n != there:  # (both: only capitals were changed)
                out[s] = ""
            elif there != n and there in ours:  # another one of the list has that name now
                out[s] = FileNotFoundError(2, "gone", s[0])
    return out


def by_place(at: list[tuple[str, str]], act: Callable[[], Any]) -> Any:
    """act: another way back, one that goes by the path (Claude Code's own: what was at a path before it first wrote there is
    put there again). at: such paths, in the order of the first changes, each with the place where the file is by now that was
    there then. While it acts, every file is where it was changed first, and whatever lies there by now is out of its way."""
    file: dict[str, tuple[str, str]] = {}  # the key of where it is -> (where it was changed first, where it is)
    for p, now in at:
        file.setdefault(moves.key(now), (p, now))
    went = [(p, now) for p, now in file.values() if moves.key(p) != moves.key(now)]
    first = {moves.key(p) for p, _ in file.values()}
    again = [p for p, _ in at if moves.key(p) not in first]  # changed there too, but at another place before: that is what counts
    aside: dict[str, tuple[str, str]] = {}  # key -> (a place, the name meanwhile of what lies there)
    for p in [now for _, now in went] + [p for p, _ in went] + again:
        if moves.key(p) not in aside and moves.there(p):
            aside[moves.key(p)] = p, os.path.join(os.path.dirname(p), f"~voice-claude 正在放回 {len(aside) + 1} {os.path.basename(p)[:100]}")
    made = {up for p, _ in went for up in moves.upward(os.path.dirname(p)) if not moves.there(up)}
    done, failed = moves.run([*aside.values(), *((aside[moves.key(now)][1], p) for p, now in went if moves.key(now) in aside)], moves.Disk())
    try:
        if failed:
            again = []
            raise next(iter(failed.values()))
        return act()
    finally:
        for p in again:
            files.remove(Path(p))
        back = [(p, now) for p, now in went if moves.key(now) not in aside] + [(b, a) for a, b in reversed(done)]
        for e in moves.run(back, moves.Disk())[1].values():
            if not isinstance(e, FileNotFoundError):  # (one that was new is gone now)
                log.warning("a file has kept the name it had meanwhile: %s", e)
        for d in sorted(made, key=len, reverse=True):
            moves.gone(d)


def _names(some: list[str]) -> str:
    return "、".join(Path(x).name for x in some) if len(some) <= 2 else f"{len(some)} 个文件"


def _first(some: list[str]) -> str:
    """Of those that are left alone: which."""
    return "、".join(Path(x).name for x in some[:3]) + (f" 等 {len(some)} 个" if len(some) > 3 else "")


def _in_words(out: dict[str, Any], dry: bool) -> list[str]:
    parts, moved = [], set(out["moved"])
    if out["restored"]:
        parts.append(("恢复 " if dry else "恢复了 ") + _names(out["restored"]))
    if out["deleted"]:
        parts.append(("删除新建的 " if dry else "删掉了新建的 ") + _names(out["deleted"]))
    for kind, stays, why in (("changed", "后来改过的内容留着", "后来又被改过，不动"), ("yours", "分不清是谁改的内容留着", "分不清是谁改的，不动")):
        if some := [p for p in out[kind] if p in moved]:  # back in its place, as it is now
            parts.append(("" if len(moved) == 1 else _first(some) + " ") + stays)
        if some := [p for p in out[kind] if p not in moved]:
            parts.append(f"{_first(some)} {why}")
    if out["skipped"]:
        parts.append(f"{len(out['skipped'])} 个文件没有留底，恢复不了")
    for why in dict.fromkeys(out["stuck"].values()):
        parts.append(f"{_first([p for p, w in out['stuck'].items() if w == why])} " + (why if why == IN_THE_BIN else f"{'放不回去' if dry else '没有放回'}（{why}）"))
    if out["lost"]:
        parts.append(f"{_first(out['lost'])} 找不到了，不动")
    if out["thrown_out"]:
        parts.append(f"{_first(out['thrown_out'])} 已经不在回收站里了，拿不回来")
    if out["replaced"]:
        parts.append(f"{_first(out['replaced'])} 已经不在回收站里了，原来的位置有同名的文件")
    return parts
