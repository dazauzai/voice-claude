"""Deleting files (the tool delete_files, native_tools.py): they go into the recycle bin (recycle.py), and what has no bin to go
to is left alone. It is a list like the one of files that are moved (moves.py): worked out first, every time shown to the user, who
says yes to it, on disk before the first file goes; and so all of it can be brought back (undo.py)."""
from __future__ import annotations

import copy
import dataclasses
import math
import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, NamedTuple

from . import moves, paths, recycle

HOW = "写清楚删哪些：files 写 *.tmp、文件名，或者 *（这一层的所有文件）；要删整个文件夹，path 写它外面的那个，files 写 名字/"


@dataclass
class Deletes(moves.Moves):
    about: dict[str, str] = field(default_factory=dict)  # of each thing: how large it is, from which day
    inside: dict[str, int] = field(default_factory=dict)  # of a folder: how many files are in it
    seen: dict[str, tuple[moves._File, tuple]] = field(default_factory=dict)  # and how it was when the list was made
    unmet: list[str] = field(default_factory=list)  # what was to stay and is not there
    synced: bool = False  # they are in OneDrive
    DO, DID, NOTHING = "删", "删掉", "没有要删的文件。"
    deleted = True

    @property
    def title(self) -> str:
        return f"删除 {self._which()}"

    def _which(self) -> str:
        return moves._brief(os.path.basename(self.items[0].src)) if len(self.items) == 1 else moves._many(self.items)

    def question(self) -> str:
        folders, holds = [i.src in self.inside for i in self.items if i.folder], sum(self.inside.values())
        more = f"（里面有 {holds} 个文件）" if holds else "（空的）" if folders and all(folders) else ""
        what = self._which() + (" 文件夹" * bool(folders) + (more or " ") if len(self.items) == 1 else more)
        return f"要把{self._from(self.items)}里的 {what}放进回收站，可以吗？"

    def staying(self) -> list[str]:
        return super().staying() + ([f"要留下的没找到：{'、'.join(self.unmet[:20])}"] if self.unmet else [])

    def hints(self) -> list[str]:
        some = self.left.get(HOLDS_SPARED)
        return super().hints() + ([f"要删 {some[0]} 里别的：path 写到 {some[0]}，files 写 *;*/，skip 照旧"] if some else [])

    def listing(self, most: int = 200) -> str:
        """Each with its size and its day; of more than one, first how many there are of what."""
        out, end = [self.folder], ["在 OneDrive 里：云端的那一份也会删掉"] * self.synced + self.staying()
        if len(self.items) > 1:
            kinds = Counter("文件夹" if i.folder else moves.kind_of(os.path.basename(i.src)) for i in self.items)
            out.append(f"一共 {len(self.items)} 个，{moves.in_words(sum(i.size for i in self.items))}"
                       + (f"：{'，'.join(f'{kind} {n} 个' for kind, n in kinds.most_common())}" if len(self.items) > 12 and len(kinds) > 1 else ""))
        if len(self.items) > 12:
            out, end = [*out, *end], []
        for i in self.items[:most]:
            p = os.path.relpath(i.src, self.folder) if moves.within(moves.key(i.src), moves.key(self.folder)) else i.src
            out.append(f"  {p}{os.sep if i.folder else ''}（{self.about.get(i.src, '')}）")
        if len(self.items) > most:
            out.append(f"  …还有 {len(self.items) - most} 个")
        return "\n".join(map(moves._shown, out + end))


class _Bounds(moves._Bounds):
    NOT = "不能删"


HOLDS_SPARED = "里面有说了不动的"


def _plain(name: str) -> str:
    return re.sub(r"\s", "", name).lower()


class _Spared:
    """What is to stay, whatever files says. A word is taken widely: 合同 is the folder, and 旧合同.pdf too. In doubt more stays than was
    meant, and the list names it."""

    def __init__(self, skip: Any, folder: str):
        self.folder = folder
        self.folders: set[str] = set()  # they stay, with all that is in them
        self.met: set[str] = set()
        self.rules: list[list[Any]] = []  # [the word, the rule for it, what a name has in it that is meant as well]
        for p in (p for x in ([skip] if isinstance(skip, str) else skip or []) for p in moves._pieces(x, folder)):
            for word in [p] if moves.there(os.path.join(folder, p)) else filter(None, map(str.strip, re.split(r"[,，、](?![^{]*\})", p))):
                if word.strip(" ./\\"):
                    self.rules.append(self._rule(word))
                    self.met |= {word} if moves.there(os.path.join(folder, word)) else set()

    def _rule(self, word: str) -> list[Any]:
        return [word, moves._Rule({"files": [word], "skip": True}, self.folder, "", True), self._part(word, False)]

    @staticmethod
    def _part(word: str, whatever: bool) -> str:
        last = re.split(r"[/\\]", word.rstrip("/\\"))[-1]
        stem, ending = moves.apart(last)
        a_kind = last.lower() in moves._KIND_WORDS or last.lower() in moves._SOME or last.lstrip(".").lower() in moves._KNOWN
        return "" if re.search(r"[*?{]", last) or a_kind or ending and not whatever or len(stem) < 2 and stem.isascii() else _plain(stem)

    def look(self, found: list[moves._File]) -> None:
        """What is there. 发票.pdf: that one; and when there is none, what has 发票 in its name. 合同.docx “发票.pdf”: that one, or else these two."""
        for r in [*self.rules]:
            if not any(r[1].fits(f, True) for f in found):
                r[2] = self._part(r[0], True)
                words = [w.strip("“”\"‘’'「」《》[]") for w in r[0].split()]
                if words != [r[0]] and r[0] not in self.met and not any(r[2] and r[2] in _plain(f.name) for f in found):
                    self.rules.remove(r)
                    some = _Spared([w for w in words if w.strip(" ./\\")], self.folder)
                    some.look(found)
                    self.rules, self.met, self.folders = self.rules + some.rules, self.met | some.met, self.folders | some.folders
        for f in found:  # a folder comes before what is in it
            if self.has(f) and f.folder:
                self.folders.add(moves.key(f.path))

    def has(self, f: moves._File) -> bool:
        f = dataclasses.replace(f, guard="")
        met = {word for word, rule, part in self.rules if part and part in _plain(f.name) or rule.fits(f, True)}
        self.met |= met
        return bool(met) or any(up in self.folders for up in moves.upward(moves.key(f.path)))

    def unmet(self) -> list[str]:
        return [word for word, *_ in self.rules if word not in self.met]


def planned(folder: str, files: Any = "", *, dates: str = "", skip: Any = "", recursive: bool = False, refuse: Callable[[str], str] = lambda p: "", cwd: str = "",
            stop: threading.Event | None = None) -> Deletes:
    """The whole list. ValueError: why there can be none. skip: these stay whatever files says, and so does a folder with one of them in it.
    A folder is as old as the newest file in it."""
    folder, only = os.path.abspath(paths.plain(folder)), ""
    if not moves.there(folder):
        raise ValueError(f"没有这个文件或文件夹：{folder}")
    if recycle.inside(folder):
        raise ValueError("回收站里的不动。要腾出空间，请用户自己清空回收站")
    files = files[0] if isinstance(files, (list, tuple)) and len(files) == 1 else files
    pieces = moves._pieces(files, folder)
    if not os.path.isdir(moves.long(folder)):
        (folder, only), pieces = os.path.split(folder), [] if pieces in (["*"], ["*.*"]) else pieces
    elif not pieces and (not dates or files and str(files).strip()) or any(not p.strip(" ,，、.\\/") for p in pieces):  # nothing at all is not everything
        raise ValueError(HOW)
    told, bounds = moves._rules([{"files": pieces, "dates": dates, "to": "."}], folder, only, recursive), _Bounds(cwd)  # to: a rule has to say something
    rule, looked = told[0], {}
    if both := rule.folders:
        raise ValueError(f"{both[0]} 是一类文件，也是这里的一个文件夹。要删文件夹写 {both[0]}/，要删这一类文件写扩展名，像 *.jpg")
    found, left = moves._seen(folder, told, recursive, only, bounds, stop)
    found += moves._called_by_name(told, found, Deletes(folder))
    spared, until, whole, m = _Spared(skip, folder), time.monotonic() + moves.LOOK_SECONDS, {}, Deletes(folder, left=left)
    spared.look(found)

    def inside(f: moves._File) -> _Inside:
        if (k := moves.key(f.path)) not in looked:
            looked[k] = _Inside(newest=f.changed) if f.link else _in_it(f, spared, until, stop)
        return looked[k]

    def chosen(m: Deletes, found: list[moves._File]) -> list[moves._File]:
        return [f for f, _ in moves._chosen(m, told, found, recursive, refuse, bounds, stop)]

    def why(f: moves._File) -> str:
        """Why it cannot go; "" when it can."""
        by_name, holds = rule.names(f, recursive), inside(f) if f.folder else _Inside(why="只在云端的" if f.attributes & moves.CLOUD else "")
        return "说了不动的" if spared.has(f) else holds.why or (holds.odd + "的" if holds.odd and not by_name else "") or "路径太长的" * (len(f.path) > moves.LONGEST)
    if rule.span is not None:
        whenever = copy.copy(rule)
        whenever.span = None
        for f in found:
            if f.folder and whenever.fits(f, recursive):
                f.changed = inside(f).newest or f.changed
    if folders := [f for f in chosen(Deletes(folder), found) if f.folder]:
        whole = {moves.key(f.path): inside(f) for f in folders if not why(f)}
        found = [f for f in found if not _above(f.path) & whole.keys()]  # it goes with its folder, whatever it is
        if odd := [n for n in left.pop(moves.ODD, ()) if not _above(os.path.join(folder, n)) & whole.keys()]:
            left[moves.ODD] = odd
    going: list[moves._File] = []
    for f in chosen(m, found):
        if no := why(f):
            m.stays(no, f.name)
        elif not _above(f.path) & whole.keys():
            going.append(f)
    m.unmet = spared.unmet()
    if not going and any(os.path.basename(x) == os.path.basename(folder) for x in m.missing):
        name = os.path.basename(folder)
        raise ValueError(f"{name} 就是 path 写的这个文件夹。要删它，path 写它外面的那个，files 写 {name}/")
    if len(going) > moves.MOST:
        raise ValueError(f"一次最多删 {moves.MOST} 个，这里有 {len(going)} 个。用 files 或 dates 分几次")
    going.sort(key=lambda f: (moves._natural(f.inside), f.order))
    _give_places(m, going, whole, isinstance(rule.span, tuple))
    clouds = [bounds.at(p) for v in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial") if (p := os.environ.get(v))]
    m.synced = any(moves.within(bounds.of(i.src), c) for i in m.items for c in clouds)
    return m


def _above(p: str) -> set[str]:
    """The keys of the folders it lies in."""
    return set(moves.upward(os.path.dirname(moves.key(p))))


class _Inside(NamedTuple):
    many: int = 0  # files, in the folders in it as well
    size: int = 0
    mark: int = 0  # another one when anything in it has another name, size or day
    newest: float = 0.0  # when the last of the files was changed
    why: str = ""  # why it cannot go
    odd: str = ""  # what is more than a heap of files


def _in_it(folder: moves._File, spared: _Spared | None, until: float, stop: threading.Event | None) -> _Inside:
    many, size, mark, newest, why, odd, todo = 0, 0, 0, 0.0, "", "", [(folder.path, os.path.join(folder.inside, folder.name))]
    while todo:
        (here, inside), names = todo.pop(), set()
        if stop is not None and stop.is_set():
            raise ValueError("停下了")
        if time.monotonic() > until:
            raise ValueError(f"{folder.name} 里的东西太多，20 秒还没看完。分几次删")
        try:
            with os.scandir(moves.long(here, always=True)) as entries:
                for e in entries:
                    f = moves._entry(os.path.join(here, e.name), inside, e.stat(follow_symlinks=False))
                    names.add(e.name.lower())
                    mark ^= hash((inside, f.name, *(("",) if f.folder and not f.link else (f.size, f.changed))))  # (the day Windows says of a folder in it may be an old one)
                    if spared is not None and spared.has(f):  # (the rest is looked at all the same: is every one that is to stay there?)
                        why = why or HOLDS_SPARED
                    if f.folder and not f.link:
                        todo.append((f.path, os.path.join(inside, f.name)))
                    elif f.attributes & moves.CLOUD:
                        why = why or "里面有只在云端的"
                    else:
                        many, size, newest = many + 1, size + f.size, max(newest, f.changed)
        except OSError:
            return _Inside(many, size, mark, newest, "打不开的文件夹")
        if not odd and (what := moves._left_alone(os.path.basename(here), names.__contains__)):
            odd = what if here == folder.path else "里面有代码项目" if what == "代码项目" else "里面有程序的数据"
    return _Inside(many, size, mark, newest, why, odd)


def _give_places(m: Deletes, going: list[moves._File], whole: dict[str, _Inside], by_day: bool) -> None:
    """Where each is to lie in the bin of its drive, and whether all of it fits there. by_day: they were chosen by the day they are from."""
    homes: dict[str, str] = {}  # a folder -> where it really is
    bins: dict[int, recycle.Bin] = {}  # by drive
    comes, given = Counter(), set()
    for f in going:
        up = os.path.dirname(f.path)
        if up not in homes:
            homes[up] = paths.plain(os.path.realpath(moves.long(up)))
        drive = moves._drive(up)
        if drive not in bins:
            try:
                bins[drive] = recycle.of(homes[up])
                if moves._drive(bins[drive].folder) != drive:
                    raise ValueError("这个盘没有回收站")
            except ValueError as e:
                raise ValueError(f"{e}，删掉就找不回来，所以没有动。真要删，请用户自己删") from None
        try:
            holds = whole[moves.key(f.path)] if f.folder and not f.link else None
            was = holds[:3] if holds else _now(f)
        except OSError:
            m.missing.append(f.name)
            continue
        many, size = was[:2] if holds else (1, was[0])
        i = moves.Item(f.path, recycle.place_for(bins[drive].folder, f.name, given), f.folder, size)
        comes[drive] += size
        m.items.append(i)
        m.steps.append((i.src, i.dst, i))
        m.seen[i.src] = f, was
        if f.folder and not f.link:
            m.inside[i.src] = many
        m.about[i.src] = "只是一个链接，它指向的不动" if f.link else "空的" if holds and not many else \
            f"{many} 个文件，{moves.in_words(size)}，{_day(holds.newest):%Y-%m-%d}" + f"，{holds.odd}" * bool(holds.odd) if holds else \
            f"{moves.in_words(size)}，{f.when if by_day else _day(f.changed):%Y-%m-%d}"
    for drive, size in comes.items():
        b = bins[drive]
        if size > b.most:
            raise ValueError(f"{b.drive}的回收站最多放得下 {moves.in_words(b.most)}，这些有 {moves.in_words(size)}，清空了也放不下，没有动。请用户自己删")
        if b.held + size > b.most:  # Windows would push out for good what has lain there longest
            raise ValueError(f"{b.drive}的回收站放不下：要放 {moves.in_words(size)}，还剩 {moves.in_words(max(0, b.most - b.held))}，没有动。请用户自己清空回收站，或者自己删")


def _day(changed: float) -> datetime:
    try:
        return datetime.fromtimestamp(changed)
    except (OSError, ValueError, OverflowError):
        return datetime(1980, 1, 1)


def _now(f: moves._File) -> tuple:
    """By this it is told whether it is still what the user has said yes to."""
    if f.folder and not f.link:
        return _in_it(f, None, math.inf, None)[:3]
    st = os.lstat(moves.long(f.path))
    return st.st_size, st.st_mtime


class _Disk(moves.Disk):
    def __init__(self, m: Deletes):
        super().__init__()
        self.of, self.seen = {i.dst: i for i in m.items}, m.seen

    def move(self, a: str, b: str, stop: threading.Event | None = None) -> None:
        f, was = self.seen[a]
        if _now(f) != was:
            raise moves.OutOfReach(2, "给用户看过以后又变了", a)
        recycle.write_note(b, os.path.join(paths.plain(os.path.realpath(os.path.dirname(a))), os.path.basename(a)), self.of[b].size)
        try:
            super().move(a, b, stop)
        except OSError:
            recycle.drop_note(b)
            raise


def carry_out(m: Deletes, stop: threading.Event | None = None) -> None:
    moves.carry_out(m, stop, _Disk(m))
    recycle.show()
