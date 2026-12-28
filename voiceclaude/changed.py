"""改了哪几格、哪几个字: what became of a table, a Word file or slides, told the way a person would: 「B2（房租，金额）：120 → 150」,
「第 5 段（付款方式）：30 天内付款 → 45 天内付款」. It is worked out from the two versions of the file, whoever changed it: a tool, or a script.

A row that was put in, taken out or sorted is told as that and not as a change of every cell below it. A formula that only went along
with its row is no change; one that should have and did not is told. Colours and widths are not looked at; of pictures and charts it is told how many
are other ones or gone: a script that knows nothing of them loses them when it saves.

told() gives {"says": "动了 3 格，加了 2 行", "rows": [{"at": "B2", "of": "房租，金额", "was": "120", "now": "150"} or {"at", "of", "says"}],
"more": the places that are in none of the rows, "check": {"stale", "short", "lost", "gone"}: what the user should look at}; {} when there is nothing to tell."""
from __future__ import annotations

import array
import collections
import csv
import functools
import io
import logging
import re
import zipfile
from bisect import bisect_left
from pathlib import Path
from typing import Any, Callable, Hashable, Iterable, Iterator, NamedTuple
from xml.etree import ElementTree as ET

from . import access, native_files, office, office_edit

log = logging.getLogger(__name__)

LISTS = {".csv", ".tsv"}
SUFFIXES = frozenset(office.TYPES | LISTS)
MOST = 40  # rows that are kept with a change
ALONE = 12  # up to so many places are told one by one
SORTED = 3  # so many rows at other places: the table was sorted
LARGEST, CELLS = 8 * 1024 * 1024, 300_000  # what is compared: the size of the file, the cells in it
PAIRS, EDITS = 200_000, 1000  # how long is looked for what belongs together: so many pairs are held against each other, so many put in or taken out
LONG = 4000  # characters of two texts that are held against each other word by word
HEARD = 40  # characters of a text that is read out
CLAUSE, ROOM, NEAR = 12, 6, 4  # around a change in a sentence: what is shown whole, and of what is longer; changes that close to each other are one
csv.field_size_limit(LARGEST)


class _Veil:
    """A key becomes one letter that stands in no file, another key another one: it is not cut in two when a text is made shorter, and that it is another one can be seen."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def over(self, words: str) -> str:
        return access.KEYS.sub(lambda m: self.keys.setdefault(m[0], chr(0x10F000 + min(len(self.keys), 0xEFF))), words) if len(words) > 14 else words

    def off(self, what: Any) -> Any:
        """What there is to tell, with the first letters of the key and no more."""
        if isinstance(what, dict):
            out = {k: self.off(v) for k, v in what.items()}
            if "was" in out and out["was"] == out["now"] and what["was"] != what["now"]:
                out["now"] += "（换了一个）"
            return out
        if isinstance(what, list):
            return [self.off(x) for x in what]
        return what.translate({ord(x): access.KEYS.match(key)[1] + "…" for key, x in self.keys.items()}) if isinstance(what, str) and self.keys else what


# ---------- which of the old ones is which of the new ones ----------

class _Match(NamedTuple):
    pairs: dict[int, int]  # old -> new
    moved: list[int]  # those of them (old) that stand somewhere else among the others now
    gone: list[int]
    came: list[int]


def _rising(xs: list[int]) -> list[int]:
    """The places of the longest rising row in xs."""
    tails: list[int] = []
    at: list[int] = []
    back = [-1] * len(xs)
    for i, x in enumerate(xs):
        k = bisect_left(tails, x)
        if k:
            back[i] = at[k - 1]
        tails[k:k + 1], at[k:k + 1] = [x], [i]
    out, i = [], at[-1] if at else -1
    while i >= 0:
        out.append(i)
        i = back[i]
    return out[::-1]


def _between(pairs: Iterable[tuple[int, int]], n: int, m: int) -> Iterator[tuple[tuple[int, int], tuple[int, int]]]:
    """One pair and the next, with the edges."""
    edges = [(-1, -1), *sorted(pairs), (n, m)]
    return zip(edges, edges[1:])


def _in_order(a: list[int], b: list[int], most: int = EDITS) -> list[tuple[int, int]]:
    """The longest row of equal ones (Myers): where they are in both; none when more than `most` would have to be put in or taken out."""
    n, m, most = len(a), len(b), min(len(a) + len(b), most)
    mid, before = most + 1, []
    far = [0] * (2 * most + 3)  # how far each diagonal goes; the one through the corner stands at mid
    for d in range(most + 1):
        before.append(array.array("i", far[mid - d - 1:mid + d + 2]))
        for k in range(mid - d, mid + d + 1, 2):
            x = far[k + 1] if k == mid - d or k != mid + d and far[k - 1] < far[k + 1] else far[k - 1] + 1
            y = x - k + mid
            while x < n and y < m and a[x] == b[y]:
                x, y = x + 1, y + 1
            far[k] = x
            if x >= n and y >= m:
                break
        else:
            continue
        out, x, y = [], n, m
        for step in range(d, -1, -1):
            v, k = before[step], x - y + step + 1
            at = k + 1 if k == 1 or k != 2 * step + 1 and v[k - 1] < v[k + 1] else k - 1
            x0, y0 = (v[at], v[at] - at + step + 1) if step else (0, 0)
            while x > x0 and y > y0:
                x, y = x - 1, y - 1
                out.append((x, y))
            x, y = x0, y0
        out = _met(a, _met(b, [(y, x) for x, y in out[::-1]], n, turned=True), m)
        return out
    return []


def _met(a: list[int], pairs: list[tuple[int, int]], other: int, turned: bool = False) -> list[tuple[int, int]]:
    """Of several equal ones in a row any can be the one that was taken out: it is the one at whose place something was put in. pairs: (in a,
    in the other one); other: how many there are in that. They come back turned round if asked."""
    edges = [(-1, -1), *pairs, (len(a), other)]

    def over(r: int) -> int:  # so many more were taken out there than put in
        return edges[r + 1][0] - edges[r][0] - edges[r + 1][1] + edges[r][1]
    holes = [r for r in range(len(edges) - 1) if edges[r + 1] != (edges[r][0] + 1, edges[r][1] + 1)]
    for to in holes:
        for r in sorted(holes, key=lambda r: abs(r - to)):
            if over(to) >= 0:
                break
            by, first, last = abs(r - to), min(r, to) + 1, max(r, to)
            if by > 5000 or (n := min(over(r), -over(to))) <= 0 or edges[last][0] - edges[first][0] != by - 1:  # (others were taken out in between)
                continue
            at = edges[r][0] + 1 if r > to else edges[r + 1][0] - n
            if a[at - by:at] == a[at + n - by:at + n] if r > to else a[at:at + by] == a[at + n:at + n + by]:
                edges[first:last + 1] = [(x + (n if r > to else -n), y) for x, y in edges[first:last + 1]]
    return [(y, x) if turned else (x, y) for x, y in edges[1:-1]]


def _matched(old: list[Hashable], new: list[Hashable], alike: Callable[[int, int], float], names: tuple[list[Hashable], list[Hashable]] = ([], []), room: int = 20_000) -> _Match:
    """By what is only once in both, whole or by its name (unless what is at its place now is more like it), then by what is equal, in its order
    or somewhere else; the rest by likeness (alike: 0 to 1, from 0.5 on it is the same one; up to `room` pairs are looked at), and by its place."""
    ids: dict[Hashable, int] = {}
    nothing = [ids.setdefault(k, len(ids)) for k in ((), "", None)]
    old, new = ([ids.setdefault(k, len(ids)) for k in some] for some in (old, new))
    found = list(_once(old, new))
    if names[0] and len(found) < len(old):
        have, got = {i for i, _ in found}, {j for _, j in found}
        for i, j in _once(*names):
            if i not in have and j not in got and (i == j or alike(i, j) > max(alike(i, i) if i < len(new) else 0, alike(j, j) if j < len(old) else 0)):
                found.append((i, j))
        found.sort()
    kept = set(_rising([j for _, j in found]))
    pairs = {i: j for x, (i, j) in enumerate(found) if x in kept}
    moved = {i: j for x, (i, j) in enumerate(found) if x not in kept}
    taken, gone, came, holes, steps = set(moved.values()), [], [], [], EDITS * EDITS
    for (i0, j0), (i1, j1) in _between(pairs.items(), len(old), len(new)):
        a, b = [i for i in range(i0 + 1, i1) if i not in moved], [j for j in range(j0 + 1, j1) if j not in taken]
        front = 0
        while front < min(len(a), len(b)) and old[a[front]] == new[b[front]]:
            pairs[a[front]] = b[front]
            front += 1
        a, b = a[front:], b[front:]
        while a and b and old[a[-1]] == new[b[-1]]:
            pairs[a.pop()] = b.pop()
        same, most = [], min(EDITS, int(max(2 * steps, 0) ** 0.5))
        if a and b and most:
            same = _in_order([old[i] for i in a], [new[j] for j in b], most)
            steps -= min(most, len(a) + len(b) - 2 * len(same)) ** 2 // 2 + 1
        pairs.update((a[x], b[y]) for x, y in same)
        holes += [(a[x0 + 1:x1], b[y0 + 1:y1]) for (x0, y0), (x1, y1) in _between(same, len(a), len(b)) if x1 - x0 > 1 or y1 - y0 > 1]
    spare: dict[int, collections.deque[int]] = {}
    for j in (j for _, b in holes for j in b):
        spare.setdefault(new[j], collections.deque()).append(j)
    for i in (i for a, _ in holes for i in a):
        if old[i] not in nothing and spare.get(old[i]):
            moved[i] = spare[old[i]].popleft()
    taken = set(moved.values())
    for a, b in holes:
        a, b = [i for i in a if i not in moved], [j for j in b if j not in taken]
        near = _likest(a, b, alike, room)
        room -= len(a) * len(b) if near else 0
        pairs.update(near)
        order, got = sorted(near.items()), set(near.values())
        for (p0, q0), (p1, q1) in _between((order[x] for x in _rising([j for _, j in order])), len(old), len(new)):
            x, y = [i for i in a if p0 < i < p1 and i not in near], [j for j in b if q0 < j < q1 and j not in got]
            if len(x) == len(y):
                pairs.update(zip(x, y))
            else:
                gone += x
                came += y
    if moved and gone and came:  # sorted, and changed as well
        late = _likest(gone, came, alike, room)
        pairs.update(late)
        gone, came = [i for i in gone if i not in late], [j for j in came if j not in set(late.values())]
    return _Match({**pairs, **moved}, _out_of_order({**pairs, **moved}), gone, came)


def _once(old: list[Hashable], new: list[Hashable]) -> Iterator[tuple[int, int]]:
    """Where that is, before and now, what is there exactly once in both."""
    n_old, n_new = collections.Counter(old), collections.Counter(new)
    where = {k: j for j, k in enumerate(new) if k is not None and n_new[k] == 1}
    return ((i, where[k]) for i, k in enumerate(old) if n_old[k] == 1 and k in where)


def _out_of_order(pairs: dict[int, int]) -> list[int]:
    """Those (old) that stand somewhere else among the others now. As few as can be; of two that changed places with the one between them left alone, the two."""
    order = sorted(pairs.items())
    if all(a[1] < b[1] for a, b in zip(order, order[1:])):
        return []
    usual = collections.Counter(j - i for i, j in order).most_common(1)[0][0]
    size = max(pairs.values()) + 1
    best, back = [(0, -1)] * (size + 1), []  # a tree of the heaviest rising rows, each with its last one: (weight, which)
    for x, (i, j) in enumerate(order):
        k, top = j, (0, -1)
        while k > 0:
            top = max(top, best[k])
            k -= k & -k
        back.append(top[1])
        mine, k = (top[0] + len(order) + 1 + (j - i == usual), x), j + 1
        while k <= size:
            best[k] = max(best[k], mine)
            k += k & -k
    x, kept = max(best)[1], set()
    while x >= 0:
        kept.add(x)
        x = back[x]
    return [i for x, (i, _) in enumerate(order) if x not in kept]


def _likest(a: list[int], b: list[int], alike: Callable[[int, int], float], room: int = 20_000) -> dict[int, int]:
    """The pairs that are most alike, best first; none when there are more than `room` to look at."""
    if not a or not b or len(a) * len(b) > room:
        return {}
    first = b[0] - a[0]
    some = sorted((-s, abs(j - i - first), i, j) for i in a for j in b if (s := alike(i, j)) >= 0.5)
    out: dict[int, int] = {}
    got: set[int] = set()
    for _, _, i, j in some:
        if i not in out and j not in got:
            out[i] = j
            got.add(j)
    return out


def _share(a: collections.Counter, b: collections.Counter) -> float:
    return (a & b).total() / (max(a.total(), b.total()) or 1)


# ---------- tables ----------

class Cell(NamedTuple):
    what: str  # n a number or a date, s words, b yes or no, e a mistake
    value: str  # as it is shown; "" = the result of its formula is not known
    formula: str
    key: str  # cells with the same one say the same


Grid = dict[tuple[int, int], Cell]
Change = tuple[int, int, "Cell | None", "Cell | None"]  # where it is now, what it was, what it is
_DIGITS = re.compile(r"[\d.,%\s:/¥￥$€-]+")
_COL, _ROW = r"\$?[A-Za-z]{1,3}", r"\$?\d{1,7}"
# what stands in quotes stays as it is; the rest are cells of this sheet or of another: B2, B2:B9, B:B, 明细!B2
_REFS = re.compile(rf"\"(?:[^\"]|\"\")*\"|(?<![\w.$!:\]])(?:('(?:[^']|'')+'|[^\W\d][\w.]*)!)?({_COL}{_ROW}(?::{_COL}{_ROW})?|{_COL}:{_COL}|{_ROW}:{_ROW})(?![\w(.])")
EVERY = 1 << 30


class _Ref(NamedTuple):
    sheet: str  # "" its own
    top: int  # a single cell is from itself to itself, a whole column from 0 to EVERY
    left: int
    bottom: int
    right: int
    fixed: bool  # $5: the same row, wherever the formula is


def _refs(formula: str) -> tuple[str, list[_Ref]]:
    """A formula without the cells that it names, and those."""
    out: list[_Ref] = []

    def one(m: re.Match) -> str:
        if m[2] is None:
            return m[0]
        ends = [re.fullmatch(r"\$?([A-Za-z]*)(\$?)(\d*)", x) for x in m[2].split(":")]
        (r, c), (s, d) = ((int(e[3] or 0), office.column_number(e[1]) if e[1] else 0) for e in (ends[0], ends[-1]))
        out.append(_Ref((m[1] or "").strip("'").replace("''", "'"), r, c, s if ends[0][3] else EVERY, d if ends[0][1] else EVERY, all(e[2] or not e[3] for e in ends)))
        return "!" * bool(m[1]) + re.sub(r"[A-Za-z]+|\d+", "\0", m[2])
    return _REFS.sub(one, formula), out


def _relative(formula: str, row: int, col: int) -> str:
    """As seen from its cell: the same for =B2*C2 in D2 and =B3*C3 in D3."""
    def corner(m: re.Match) -> str:
        r, c = int(m[4]), office.column_number(m[2])
        return f"R{r if m[3] else f'[{r - row}]'}C{c if m[1] else f'[{c - col}]'}"
    return _REFS.sub(lambda m: re.sub(r"(\$?)([A-Za-z]+)(\$?)(\d+)", corner, m[2]) if m[2] and not m[1] else m[0], formula)


def _pack(z: zipfile.ZipFile) -> office._Pack:
    pack = office._Pack(z)
    if pack.main not in pack.names:  # nothing found is not: nothing changed
        raise office.Unreadable("不是完整的文件")
    return pack


class _Sheets(NamedTuple):
    grids: dict[str, Grid]
    hidden: set[str]
    notes: dict[str, dict[tuple[int, int], str]]  # 批注


_THREAD = re.compile(r"^\[[^\]]{2,30}\].{0,400}?(?:Comment|注释|批注)[:：]\s*", re.S)  # what Excel puts before a note of the new kind, for older programs


def _sheets(raw: bytes, veil: _Veil) -> _Sheets:
    out: dict[str, Grid] = {}
    hidden, notes = set(), {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        pack, room = _pack(z), CELLS
        book = office._Book(pack)
        for name, part, state in book.sheets:
            if "/worksheets/" not in "/" + part:
                continue
            grid: Grid = {}
            shared: dict[str, tuple[int, int, str]] = {}
            for row, cells in book.cells(part):
                for col, c in cells:
                    if (cell := _cell(book, c, row, col, shared, veil)) is not None:
                        grid[row, col] = cell
                if len(grid) > room:
                    raise OverflowError
            room -= len(grid)
            out[name] = grid
            if "idden" in state:
                hidden.add(name)
            for c in (c for root in pack.related(part, "comments") for c in root.iter() if office._name(c) == "comment"):
                if m := re.fullmatch(r"([A-Za-z]{1,3})(\d{1,7})", office._get(c, "ref")):
                    words = "".join(t.text or "" for t in c.iter() if office._name(t) == "t").strip()
                    notes.setdefault(name, {})[int(m[2]), office.column_number(m[1])] = veil.over(_THREAD.sub("", words))
    return _Sheets(out, hidden, notes)


def _cell(book: office._Book, c: Any, row: int, col: int, shared: dict[str, tuple[int, int, str]], veil: _Veil) -> Cell | None:
    f = v = None
    for e in c:
        if (n := office._name(e)) == "f":
            f = e
        elif n == "v":
            v = e
    kind = office._get(c, "t", "n")
    formula = veil.over(f.text or "") if f is not None else ""
    if f is not None and office._get(f, "t") == "shared":
        si = office._get(f, "si")
        if formula:
            shared[si] = (row, col, formula)
        elif si in shared:
            r, c0, first = shared[si]
            try:
                formula = office_edit.shift(first, col - c0, row - r)
            except ValueError:
                formula = first
    value = veil.over(book.value(c)) if kind == "inlineStr" or v is not None and v.text else ""
    if kind == "d":
        value = re.sub(r"(?<=:\d\d):00$", "", re.sub(r"T00:00(?::00)?$", "", re.sub(r"(?:\.0+)?Z?$", "", value)).replace("T", " "))
    if formula:
        return Cell("n", value, "=" + formula, "=" + _relative(formula, row, col))
    what = {"s": "s", "inlineStr": "s", "str": "s", "b": "b", "e": "e"}.get(kind, "n")
    return Cell(what, value, "", f"{what}:{value}") if value else None


def _listed(raw: bytes, ext: str, veil: _Veil) -> _Sheets:
    text = veil.over(native_files.decode(raw).text)
    lines = [x for x in text[:100_000].splitlines()[:200] if x.strip()]

    def steady(mark: str) -> tuple[float, int]:
        """In how many of its lines it is equally often (the first one can be a title without any), and how often."""
        n, lines_with = (collections.Counter(filter(None, (x.count(mark) for x in lines))).most_common(1) or [(0, 0)])[0]
        return round(lines_with / (len(lines) or 1), 1), n
    mark = "\t" if ext == ".tsv" else max(",;\t", key=steady)
    grid: Grid = {}
    for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=mark), 1):
        for c, x in enumerate(row):
            if x:
                grid[r, c] = Cell("s", x, "", x)
        if len(grid) > CELLS:
            raise OverflowError
    return _Sheets({"": grid}, set(), {})


def _next(grid: Grid, which: int, at: int, step: int, k: int, like: Cell) -> int | None:
    """The next row (or column) that goes on with the same, numbers after numbers. What is worked out from them, like a total, is passed over."""
    for _ in range(5):
        at += step
        x = grid.get((k, at) if which else (at, k))
        if x is None or x.what != like.what:
            return None
        if not x.formula or x.key == like.key:
            return at
    return None


def _lines_of(grid: Grid) -> tuple[dict[int, dict[int, Cell]], dict[int, dict[int, Cell]]]:
    """Its rows and its columns, in their order."""
    rows: dict[int, dict[int, Cell]] = {}
    cols: dict[int, dict[int, Cell]] = {}
    for (r, c), x in sorted(grid.items()):
        rows.setdefault(r, {})[c] = x
        cols.setdefault(c, {})[r] = x
    return rows, dict(sorted(cols.items()))


class _Axis:
    """The rows (or the columns) of a table, before and now. went: which is which."""

    def __init__(self, old: Iterable[int], new: Iterable[int], went: dict[int, int]):
        self.old, self.went = list(old), went
        self.was = sorted(went)
        self.now = [went[r] for r in self.was]
        self.got = sorted(self.now)
        self.came = {*new}.difference(self.now)
        self.still = self.was == self.now

    @functools.cached_property
    def _spans(self) -> list[tuple[list[int], list[int]]]:
        """The least and the greatest of 1, 2, 4, 8 … neighbours."""
        out = [(self.now, self.now)]
        while (half := 1 << len(out) - 1) * 2 <= len(self.now):
            low, high = out[-1]
            out.append((list(map(min, low, low[half:])), list(map(max, high, high[half:]))))
        return out

    def same(self, a: int, b: int, c: int, d: int) -> bool:
        """Are those from a to b the ones that go from c to d now? What was put in or taken out in between does not count, nor what is empty."""
        if a == b and c == d:
            return self.went[a] == c if a in self.went else not self._has(a)
        i, j = bisect_left(self.was, a), bisect_left(self.was, b + 1)
        if j - i != bisect_left(self.got, d + 1) - bisect_left(self.got, c):
            return False
        if i == j:
            return True
        k = (j - i).bit_length() - 1
        low, high = self._spans[k]
        return min(low[i], low[j - (1 << k)]) >= c and max(high[i], high[j - (1 << k)]) <= d

    def _has(self, r: int) -> bool:
        i = bisect_left(self.old, r)
        return i < len(self.old) and self.old[i] == r

    def now_at(self, r: int) -> int | None:
        """Where it is now; an empty one stays where it is."""
        return self.went.get(r) if r in self.went or self._has(r) else r


# ---------- what a cell is called by ----------

_WHEN = (r"(?:\d{2,4}\s*年\s*)?(?:\d{1,2}|[一二三四五六七八九十]{1,3})\s*月份?|(?:19|20)\d\d\s*年度?|(?:\d{2,4}\s*年\s*)?(?:第?[一二三四1-4]\s*季度?|Q[1-4]|[上下]半年)|全年|第?\s*[\d一二三四五六七八九十]{1,3}\s*[周天节]|(?:周|星期|礼拜)[一二三四五六日天]"
         r"|\d{1,2}\s*[日号]|[本上下去今前][年月周期]")
_WHAT = ("名|称|数|量|额|价|率|值|[占同环对]比|码|[编序工学型单账帐卡证房车票机文税货]号|日期|时间|时长|期限|[工账周]期|年月|生日|到期日|地址|网址|住址|类型|[机车血]型|状态|状况|情况|[性类级组班]别|等级|班级|年级|[种分品大小]类|[备附]注|[单职岗工席]位"
         "|[得总评积学]分|规格|[价表]格|颜色|年龄|[工账司]龄|学历|籍贯|民族|面貌|院校|专业|行业|原因|[事理]由|用途|来源|方式|形式|款式|产地|所在地|[批场班名频]次|[事款奖选]项|项目|[科栏题]目|依据|结果|[进温长宽高厚额浓密]度|排名"
         "|部门|科室|省份|国家|地区|区域|客户|厂家|厂商|供应商|品牌|[商产货物样]品|物料|材料|设备|品种|电话|手机|邮箱|邮编|微信|传真|职务|工资|薪资|底薪|奖金|提成|[津补]贴|社保|公积金|个税|[实应][发收付]|预算|实际|计划|目标|完成|收入|支出|成本|利润|平均"
         "|成绩|[出考]勤|描述|说明|内容|要求|标准|摘要|结论|建议|意见|签[字名章]|盖章|图片|链接|标签|[主标]题|作者|版本|频率|开户行|[^\\W\\d]{2}人")
_ALONE = "公司|企业|机构|学校|医院|城市|门店|店铺|仓库|[甲乙丙]方|QQ"
_VALUES_TOO = "省|市|区|县|合计|小计|[总累]计|语文|数学|英语|物理|化学|生物|历史|地理|政治"  # above a column, and in one
_ENGLISH = (r"(?:[\w.-]+[ _])*(?:name|date|time|amount|price|qty|quantity|total|sum|count|number|id|no\.?|code|type|kind|status|state|city|country|province|region|address|dept|department|phone|tel|mobile|e-?mail|notes?|remarks?|comments?|title"
            r"|category|group|unit|cost|value|score|rate|ratio|percent|age|sex|gender|year|month|day|week|start|end|level|grade|class|item|product|customer|client|supplier|vendor|owner|description|desc|size|colou?r|weight|height|width|length|url"
            r"|link|path|file|version|sample|gene|chrom|chr|pos|ref|alt|mean|median|min|max|std)")
_LABELS = re.compile(rf"(?:(?P<when>{_WHEN})|(?P<what>[^\W\d]{{0,8}}(?:{_WHAT})|{_ALONE}|{_ENGLISH})|{_VALUES_TOO})\s*(?:[（(\[【/／].*)?[：:*]?", re.I | re.S)  # 金额（元）, 姓名：


@functools.lru_cache(maxsize=4096)
def _label(words: str) -> str:
    """A word that stands above a column ("when": 1月, "what": 金额, "which": 语文), or, a "what", in front of a line of a form. "": one cannot say, as of most."""
    m = _LABELS.fullmatch(re.sub(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])", "", words.strip())) if len(words) <= 24 else None
    return (m.lastgroup or "which") if m else ""


def _tag(words: str) -> str:
    return _short(words, 24 if words.isascii() else 12)


def _word(x: Cell) -> bool:
    return x.what == "s" and not _DIGITS.fullmatch(x.value)


_DAY = re.compile(r"(?:19|20)\d\d[-/.]\d\d?(?:[-/.]\d\d?)?(?: \d\d?:\d\d(?::\d\d)?)?|\d\d?:\d\d(?::\d\d)?")
_CODE = re.compile(r"[A-Za-z]{0,4}[-_]?\d[\w-]*")  # A001: another word says more


def _stretches(xs: list[int]) -> Iterator[list[int]]:
    """Numbers that follow each other, together."""
    first = 0
    for i in range(1, len(xs) + 1):
        if i == len(xs) or xs[i] != xs[i - 1] + 1:
            yield xs[first:i]
            first = i


class _Part(NamedTuple):
    """One of the tables of a sheet."""
    heads: list[tuple[int, dict[int, str]]]  # the lines that say what the columns are: (which row, {column: word})
    front: set[int]  # a form: the columns of the words that say what stands behind them
    key: int  # the column that says what the rows are; -1: the first word of each
    kinds: dict[int, bool]  # has a column mostly words?


class _Names:
    """What a cell is called by: 「房租，金额」. Several tables on a sheet (empty rows and columns keep them apart) each have their own heading; where it is not
    sure to be one, or in which line it stands, nothing is said of the column. In a form it is the word in front."""

    def __init__(self, rows: dict[int, dict[int, Cell]]):
        self.rows, self.read = rows, {}
        self.parts: list[tuple[list[int], int, int]] = []  # (its rows, first column, last column)
        left: list[tuple[list[int], int, int]] = [(list(rows), 0, EVERY)]
        while left:
            some, a, b = left.pop()
            for run in _stretches(some):
                bands = list(_stretches(sorted({c for r in run for c in rows[r] if a <= c <= b})))
                if len(bands) == 1:
                    self.parts.append((run, bands[0][0], bands[0][-1]))
                    continue
                which, inside = {c: n for n, band in enumerate(bands) for c in band}, [{} for _ in bands]
                for r in run:
                    for c in rows[r]:
                        if c in which:
                            inside[which[c]][r] = None
                left += [(list(some), band[0], band[-1]) for some, band in zip(inside, bands)]
        self.parts.sort(key=lambda p: p[0][-1])
        self.at: dict[int, list[int]] = {}
        for n, (some, _, _) in enumerate(self.parts):
            for r in some:
                self.at.setdefault(r, []).append(n)

    def part(self, n: int) -> _Part:
        if n not in self.read:
            some, a, b = self.parts[n]
            lines = {r: {c: x for c, x in self.rows[r].items() if a <= c <= b} for r in some[:2000]}
            self.read[n] = _part(lines, a, b)
        return self.read[n]

    def of(self, r: int, c: int, s: int, d: int) -> str:
        """Whose cell it is. From one to another: what they have in common."""
        n, m = (next((n for n in self.at.get(p, ()) if self.parts[n][1] <= q <= self.parts[n][2]), -1) for p, q in ((r, c), (s, d)))
        if n < 0 or n != m:
            return ""
        part, (_, a, b) = self.part(n), self.parts[n]
        if any(r <= h <= s for h, _ in part.heads):
            return "表头" if r == s else ""
        row = self.rows[r] if r == s else {}
        words = {k: x.value for k, x in row.items() if _word(x) and not c <= k <= d}
        mine = {k: w for k, w in words.items() if a <= k <= b}
        if part.front:
            return _tag(next((w for k, w in reversed(mine.items()) if k < c and (k in part.front or _label(w))), "").rstrip("：: "))
        heads = part.heads or self._from_above(n, c)
        if not heads or r < heads[0][0]:  # 联系人 | 王经理 | 电话 | 138…, in front of a table or alone
            kind = _label(w := mine.get(max((k for k in row if k < c), default=0), ""))
            if kind == "what" or kind and heads:
                return _tag(w.rstrip("：: "))
            if heads:  # a title, who made it and when
                return ""
        name = mine.get(part.key) or next((w for some in (mine, words) for k, w in some.items() if k < c), "")
        if not name and (first := next(iter(row), c)) < c and _DAY.fullmatch(row[first].value):
            name = row[first].value
        (h, above), (g, _) = (next(((h, x) for h, x in reversed(heads) if h < p), (0, {})) for p in (r, s))
        over = [_tag(above[k]) for k in dict.fromkeys((c, d)) if above.get(k)] if h == g else []
        return "，".join(filter(None, (_tag(name), " … ".join(over))))

    def _from_above(self, n: int, c: int) -> list[tuple[int, dict[int, str]]]:
        """An empty row in the middle of a table: what is below it has no heading of its own."""
        some, a, b = self.parts[n]
        for m in range(n - 1, max(n - 50, -1), -1):
            rows, a0, b0 = self.parts[m]
            if rows[-1] < some[0] and a0 <= a and b <= b0:
                up, own = self.part(m), self.part(n)
                if own.kinds.get(c) != up.kinds.get(c) or up.front:
                    return []
                return up.heads or self._from_above(m, c)
        return []


def _part(lines: dict[int, dict[int, Cell]], a: int, b: int) -> _Part:
    order, front, heads = list(lines), set(), []
    if len(order) <= 60 and b - a < 16:
        for c in range(a, b + 1):
            col = [_label(lines[r][c].value) == "what" for r in order if c in lines[r]]
            if len(col) > 1 and sum(col) >= 0.6 * len(col):
                front.add(c)
        if a not in front or any(c + 1 in front for c in front):  # each has something behind it
            front = set()
    usual = sorted(len(lines[r]) for r in order[:60])[min(len(order), 60) // 2]

    def said(r: int) -> bool:  # 部门：财务部
        return sum(bool(re.search(r"[：:]\s*\S", x.value)) for x in lines[r].values()) * 2 >= len(lines[r])
    sure, first = False, order[:12]
    pairs = [r for r in first if not front and _in_pairs(lines[r])]  # 联系人 | 王经理 | 电话 | 138…: no heading, when there is one below it, or nothing
    if pairs and (pairs[0] == order[-1] or any(r > pairs[0] and r not in pairs and _is_heading(lines[r], [lines[s] for s in order[i + 1:i + 200]], True) for i, r in enumerate(first))):
        first = [r for r in first if r not in pairs]
    for i, r in ((order.index(r), r) for r in first):
        line = lines[r]
        if len(line) >= max(2 if b > a else 1, 0.6 * usual) and not said(r):
            others = [x for c, x in line.items() if c not in front]
            if front and sum(_word(x) and not _label(x.value) for x in others) * 2 > len(others):  # it is a form
                break
            if _is_heading(line, [lines[s] for s in order[i + 1:i + 200]], sure):
                above = {c: x.value for s in order[:i] if len(lines[s]) > 1 and not said(s) and all(map(_word, lines[s].values())) for c, x in lines[s].items()}
                below = lines[order[i + 1]] if i + 1 < len(order) else {}  # a second line of it says what belongs together
                below = {c: x.value for c, x in below.items() if c not in line} if a not in below and all(map(_word, below.values())) else {}
                heads.append((r, {**above, **below, **{c: x.value for c, x in line.items()}}))
                break
            sure = True  # one that comes later has to look like one
    if heads:
        front, at = set(), order.index(heads[0][0]) + 1
        for i, r in enumerate(order[at:], at):
            line = lines[r]
            if len(line) > 1 and sum(bool(_label(x.value)) for x in line.values()) >= 0.75 * len(line) and _numbers_below(line, [lines[s] for s in order[i + 1:i + 20]]) and all(map(_word, line.values())):
                heads.append((r, {c: x.value for c, x in line.items()}))  # the next table begins
    body = [lines[r] for r in (order[order.index(heads[0][0]) + 1:] if heads else order)]
    cols = {c: [x for x in (l.get(c) for l in body) if x] for c in range(a, b + 1)} if (b - a) * len(body) < 200_000 else {}
    said_by = {c: [x.value for x in col if _word(x)] for c, col in cols.items()}
    once = {c: len(w) for c, w in said_by.items() if len(w) * 2 >= len(body) > 1 and len(set(w)) >= 0.9 * len(w)}
    once = {c: n for c, n in once.items() if sum(bool(_CODE.fullmatch(x)) for x in said_by[c]) * 2 < n} or once
    key = next((c for c, n in once.items() if n >= 0.9 * max(once.values())), -1)
    return _Part(heads, front, key, {c: len(said_by[c]) * 2 > len(col) for c, col in cols.items() if col})


def _in_pairs(line: dict[int, Cell]) -> bool:
    kinds = [_label(x.value) for x in line.values()]
    return len(kinds) % 2 == 0 and all(k == "what" for k in kinds[::2]) and "what" not in kinds[1::2]


def _numbers_below(line: dict[int, Cell], below: list[dict[int, Cell]]) -> bool:
    return any(col and sum(not _word(x) for x in col) >= 0.6 * len(col) for c, x in line.items() if _word(x) for col in [[l[c] for l in below if c in l]])


def _is_heading(line: dict[int, Cell], below: list[dict[int, Cell]], sure: bool) -> bool:
    """Words alone, or with years or 1, 2, 3; and either they are such as stand above a column, or there are numbers below one of them. sure: both, or hardly any other word."""
    words, numbers = [x for x in line.values() if _word(x)], [x.value for x in line.values() if not _word(x)]
    if any(x.formula or len(x.value) > 30 for x in line.values()):
        return False
    years = all(re.fullmatch(r"(?:19|20)\d\d(?:-\d\d(?:-\d\d)?)?", v) for v in numbers)
    if numbers and not years and not (len(numbers) > 2 and numbers[0].isdigit() and numbers == [str(int(numbers[0]) + k) for k in range(len(numbers))]):
        return False
    if not words:
        return years and len(numbers) > 1
    known, counted = 0, _numbers_below(line, below)
    for c, x in line.items():
        kind, col = _label(x.value) if _word(x) else "", [l[c].value for l in below if c in l]  # 语文, and 数学 below it: it is one of them; 项目, and 成本 | 60 below it: it is not
        known += bool(kind) and (sum(_label(v) == kind for v in col) * 2 < (len(col) or 1) or kind == "what" and (counted or bool(numbers)))
    if sure:
        return not numbers and (known >= 0.75 * len(words) or known * 2 >= len(words) and counted)
    return known * 2 >= len(words) or counted


class _Table:
    """One table before and after. name: what stands before its places; place: how the cells from one to another are called."""

    def __init__(self, old: Grid, new: Grid, name: str, place: Callable[[int, int, int, int], str], col_name: Callable[[int], str]):
        self.old, self.new, self.name, self.place, self.col_name = old, new, name, place, col_name
        self.changes: list[Change] = []
        self.follow: list[Change] = []  # formulas that have come to something else
        self.stale: list[Change] = []  # formulas that name the cells they named, and something else is there now
        self.short: dict[str, list[Change]] = {"行": [], "列": []}  # sums that leave out the rows that were put in above them, or the columns beside them
        self.rows_came: list[int] = []
        self.rows_gone: list[int] = []
        self.rows_moved: list[tuple[int, int]] = []
        self.cols_came: list[int] = []
        self.cols_gone: list[int] = []
        self.cols_moved: list[tuple[int, int]] = []
        self.stray: list[tuple[bool, int, int]] = []  # (new or old, 0 a row or 1 a column, which): it is nowhere in the other one, and has only one cell
        self.lines: tuple[_Axis, _Axis] | None = None  # rows and columns; None: it is not made of what it was
        self._down: dict[int, list[int]] = {}
        (self.old_rows, self.old_cols), (self.new_rows, self.new_cols) = (_lines_of(old), _lines_of(new))
        some = max(len(old), len(new))
        self.anew = some > ALONE and not (old and new) or some >= 20 and self._other()
        if old and new and not self.anew:
            cols = self._columns()
            self.lines = _Axis(self.old_rows, self.new_rows, self._rows(cols)), _Axis(self.old_cols, self.new_cols, cols)
        self.still = bool(self.lines) and all(x.still for x in self.lines)  # every row and column is where it was

    def look(self, was_called: str = "", called: str = "", sheets: dict[str, tuple[str, "_Table"]] | None = None, gone: Iterable[str] = (), calm: bool = True) -> "_Table":
        """What became of its cells. For formulas that name another sheet: the sheets by what they were called, with their name now; those that are not there
        any more; calm: nothing was moved in any of them."""
        self.called, self.sheets, self.gone, self.calm = (was_called, called), sheets or {was_called: (called, self)}, set(gone), calm
        self.grown = any(x.came for _, t in self.sheets.values() if t.lines for x in t.lines)
        if self.lines:
            self._cells(*self.lines)
        elif not self.anew:
            self.changes = [(*at, x, None) for at, x in self.old.items()] + [(*at, None, x) for at, x in self.new.items()]
        for some in (self.changes, self.follow, self.stale, *self.short.values()):
            some.sort(key=lambda x: x[:2])
        return self

    def _other(self) -> bool:
        """Is it a table about something else? Not when its first row or its first column is what it was: then it has other numbers."""
        def share(*some: Iterable[Cell]) -> float:
            return _share(*(collections.Counter(c.key for c in x) for x in some))
        if share(self.old.values(), self.new.values()) >= 0.15 or any(
                len(first := next(iter(a.values()))) > 1 and share(first.values(), next(iter(b.values())).values()) >= 0.5 for a, b in ((self.old_rows, self.new_rows), (self.old_cols, self.new_cols))):
            return False
        words = [(x.value, y.value) for at in list(self.old)[::len(self.old) // 40 + 1] if (x := self.old[at]).what == "s" and (y := self.new.get(at)) and y.what == "s"]
        return len(words) < 10 or collections.Counter(_core(*p) for p in words).most_common(1)[0][1] * 2 < len(words)  # (one word put for another in all of it)

    def _columns(self) -> dict[int, int]:
        a, b = self.old_cols, self.new_cols
        said_a, said_b = ({c: collections.Counter(x.key for x in col.values()) for c, col in g.items()} for g in (a, b))

        def alike(c: int, d: int) -> float:
            top_a, top_b = next(iter(a[c].values())), next(iter(b[d].values()))
            return max(_share(said_a[c], said_b[d]), 0.6 if top_a.key == top_b.key and top_a.what == "s" and len(a[c]) > 1 else 0)
        both, thin = [c for c in a if c in b], 1 + len(a) * len(b) * max(map(len, a.values())) // 5_000_000
        if all(alike(c, c) >= 0.5 for c in both):
            pairs, came, gone = {c: c for c in both}, [d for d in b if d not in a], [c for c in a if c not in b]
        else:
            if thin > 1:  # of a large table some of what is in it is enough, if it is the same in both
                said_a, said_b = ({c: collections.Counter({k: n for k, n in some.items() if hash(k) % thin == 0}) for c, some in g.items()} for g in (said_a, said_b))
            la, lb = list(a), list(b)
            tops = tuple([x.key if (x := next(iter(col.values()))).what == "s" and not _DIGITS.fullmatch(x.value) else None for col in g.values()] for g in (a, b))
            m = _matched(*([tuple(x.key for x in col.values()) for col in g.values()] for g in (a, b)), lambda i, j: alike(la[i], lb[j]), tops, PAIRS)
            pairs, came, gone = {la[i]: lb[j] for i, j in m.pairs.items()}, [lb[j] for j in m.came], [la[i] for i in m.gone]
            self.cols_moved = [(la[i], lb[m.pairs[i]]) for i in m.moved]
        self.cols_came, self.cols_gone = [d for d in came if len(b[d]) > 1], [c for c in gone if len(a[c]) > 1]
        self.stray += [(True, 1, d) for d in came if len(b[d]) == 1] + [(False, 1, c) for c in gone if len(a[c]) == 1]  # a word beside the table is no new column
        return pairs

    def _rows(self, cols: dict[int, int]) -> dict[int, int]:
        a, b, back = self.old_rows, self.new_rows, {d: c for c, d in cols.items()}
        ka = [tuple((c, x.key) for c, x in a[r].items() if c in cols) for r in a]
        kb = [tuple(sorted((back[d], x.key) for d, x in b[r].items() if d in back)) for r in b]
        sa, sb = [dict(k) for k in ka], [dict(k) for k in kb]

        def alike(i: int, j: int) -> float:
            x, y = sa[i], sb[j]
            return sum(1 for c, k in x.items() if y.get(c) == k) / (max(len(x), len(y)) or 1)

        def cost(m: _Match) -> float:
            """What there would be to tell: cells that are other ones, rows put in, taken out and moved."""
            other = 0
            for i, j in m.pairs.items():
                if ka[i] != kb[j]:
                    x, y = sa[i], sb[j]
                    other += sum(1 for c, k in x.items() if y.get(c) != k) + sum(1 for c in y if c not in x)
            return other + 1.5 * (len(m.came) + len(m.gone)) + min(1.25 * len(m.moved), 6)
        la, lb = list(a), list(b)
        at = {r: j for j, r in enumerate(lb)}
        m = _Match({i: at[r] for i, r in enumerate(la) if r in at}, [], [i for i, r in enumerate(la) if r not in at], [j for j, r in enumerate(lb) if r not in a])  # each where it was
        if (best := cost(m)) > 1.5:
            names, sure = self._names(cols), {c for c, d in cols.items() if self._kept(c, d)}
            for only in ([sure] if 0 < len(sure) < len(cols) else []) + [set(cols)]:  # a whole column can have other numbers; what was not changed much tells which row is which
                keys = (ka, kb) if len(only) == len(cols) else ([tuple(x for x in k if x[0] in only) for k in some] for some in (ka, kb))
                other = _matched(*keys, alike, names, PAIRS)
                if (n := cost(other)) < best:
                    m, best = other, n
        pairs = {la[i]: lb[j] for i, j in m.pairs.items()}
        self.rows_moved = [(la[i], pairs[la[i]]) for i in m.moved]
        came, gone, least = [lb[j] for j in m.came], [la[i] for i in m.gone], 1 if max(len(self.old_cols), len(self.new_cols)) == 1 else 2
        self.rows_came, self.rows_gone = [s for s in came if len(b[s]) >= least], [r for r in gone if len(a[r]) >= least]
        self.stray += [(True, 0, s) for s in came if len(b[s]) < least] + [(False, 0, r) for r in gone if len(a[r]) < least]
        return pairs

    def _kept(self, c: int, d: int) -> bool:
        """Says a column what it said, in whatever order?"""
        return _share(collections.Counter(x.key for x in self.old_cols[c].values()), collections.Counter(x.key for x in self.new_cols[d].values())) >= 0.9

    def _names(self, cols: dict[int, int]) -> tuple[list[str | None], list[str | None]]:
        """What the rows are called by: the first column, or one of words, that has the most entries which are there once, before and now."""
        first, best, which = next(iter(cols), -1), 0, (-1, -1)
        for c, d in cols.items():
            was, now = self.old_cols[c], self.new_cols[d]
            if c == first or sum(1 for x in now.values() if x.what == "s" and not _DIGITS.fullmatch(x.value)) * 2 > len(now):
                n = sum(1 for _ in _once([x.key for x in was.values()], [x.key for x in now.values()]))
                if n > best:
                    best, which = n, (c, d)
        return tuple([x.key if (x := g[r].get(k)) else None for r in g] for g, k in zip((self.old_rows, self.new_rows), which))

    def _cells(self, rows: _Axis, cols: _Axis) -> None:
        back, alone = {d: c for c, d in cols.went.items()}, set()
        came, gone = [set(x) for x in (self.rows_came, self.cols_came)], [set(x) for x in (self.rows_gone, self.cols_gone)]
        for new, which, n in self.stray:
            k, cell = next(iter((self.new_cols if which else self.new_rows)[n].items() if new else (self.old_cols if which else self.old_rows)[n].items()))
            at, some = (k, n) if which else (n, k), came if new else gone
            if at[0] not in some[0] and at[1] not in some[1] and (new, at) not in alone:
                alone.add((new, at))
                self.changes.append((*at, None, cell) if new else (rows.went.get(at[0], at[0]), cols.went.get(at[1], at[1]), cell, None))
        for r, s in rows.went.items():
            was, now = self.old_rows[r], self.new_rows[s]
            for c in {*(c for c in was if c in cols.went), *(back[d] for d in now if d in back)}:
                d = cols.went[c]
                x, y, at = was.get(c), now.get(d), (s, d)
                if x is None or y is None:
                    self.changes.append((*at, x, y))
                elif x.formula and y.formula:
                    how = self._went(x, y, *at)
                    if how:
                        (self.stale if how == "stale" else self.changes).append((*at, x, y))
                    elif self.grown and ":" in x.formula and (what := self._left_out(x, y, *at)):
                        self.short[what].append((*at, x, y))
                    elif x.value and y.value and x.value != y.value:
                        self.follow.append((*at, x, y))
                elif x.key != y.key:
                    self.changes.append((*at, x, y))

    def _went(self, x: Cell, y: Cell, s: int, d: int) -> str:
        """What a formula did when the cells around it were moved: "" it is as it was, or went along."""
        if x.formula == y.formula and self.still and (self.calm or "!" not in x.formula):
            return ""
        (bare, was), (bare_y, now) = _refs(x.formula), _refs(y.formula)
        if bare == bare_y:
            filled = x.key == y.key and any((z := self.new.get((s + n, d))) and z.key == y.key for n in (-1, 1))  # one of a column of them, and right at its place
            along = [self._along(a, b, filled) for a, b in zip(was, now)]
            if all(along):
                return ""
            if all(ok or a == b or x.key == y.key for ok, a, b in zip(along, was, now)) and any(not ok and a == b for ok, a, b in zip(along, was, now)):
                return "stale"
        return "" if x.key == y.key else "changed"

    def _along(self, a: _Ref, b: _Ref, filled: bool) -> bool:
        """Is what a formula names now what it named before?"""
        name, t = self.sheets.get(a.sheet or self.called[0], ("", None))
        if t is None:
            return a == b and a.sheet not in self.gone
        if name != (b.sheet or self.called[1]):
            return False
        if t.lines is None:
            return a[1:] == b[1:]
        rows, cols = t.lines
        return cols.same(a.left, a.right, b.left, b.right) and (rows.same(a.top, a.bottom, b.top, b.bottom) or filled and not a.sheet and not a.fixed)

    def _left_out(self, x: Cell, y: Cell, s: int, d: int) -> str:
        """It names cells up to where they ended, and there are more of them now, behind or before: rows or columns? Not a sum that only goes up to its own row."""
        for i, (a, b) in enumerate(zip(_refs(x.formula)[1], _refs(y.formula)[1])):
            t = self.sheets.get(a.sheet or self.called[0], ("", None))[1]
            for which, what in ((0, "行"), (1, "列")) if t is not None and t.lines else ():
                if t.lines[which].came and t._grew(which, a, b) and not self._goes_along(y, i, which, s, d):
                    return what
        return ""

    def _grew(self, which: int, a: _Ref, b: _Ref) -> bool:
        """Has something new come behind the last of these cells, or before the first, where nothing of their kind was?"""
        ((first, last), (top, end)), ((k0, k1), (j0, _)) = (((x.top, x.bottom), (x.left, x.right))[which] for x in (a, b)), (((x.left, x.right), (x.top, x.bottom))[which] for x in (a, b))
        if first >= last or last >= EVERY or k1 - k0 > 50:
            return False
        came, lines = self.lines[which].came, self.new_cols if which else self.new_rows
        for was, now, step in ((last, end, 1), (first, top, -1)):
            votes = []
            for n in range(k1 - k0 + 1):
                x, y = (g.get((k + n, at) if which else (at, k + n)) for g, k, at in ((self.old, k0, was), (self.new, j0, now)))
                if x and y:
                    more = _next(self.new, which, now, step, j0 + n, y)
                    votes.append(more in came and _next(self.old, which, was, step, k0 + n, x) is None
                                 and (y.what != "s" or len(lines[more]) * 2 >= len(lines[now])))  # (a remark below a list is not one more of it)
            if votes and sum(votes) * 2 > len(votes):
                return True
        return False

    def _goes_along(self, y: Cell, i: int, which: int, s: int, d: int) -> bool:
        """The sum up to here, the mean of the last seven: the formula beside it names one more or one less."""
        (bare, some) = _refs(y.formula)
        for n in (-1, 1):
            z = self.new.get((s, d + n) if which else (s + n, d))
            if z and z.formula and z.formula != y.formula and (other := _refs(z.formula))[0] == bare:
                a, b = some[i], other[1][i]
                if ((b.left - a.left, b.right - a.right) if which else (b.top - a.top, b.bottom - a.bottom)) in ((0, n), (n, n), (n, 0)):
                    return True
        return False

    # ---------- in words ----------

    @functools.cached_property
    def names(self) -> _Names:
        return _Names(self.new_rows)

    def notes(self, old: dict[tuple[int, int], str], new: dict[tuple[int, int], str]) -> Iterator[dict[str, str]]:
        """The notes at its cells that are other ones; not those that went away with their row."""
        was = {at: words for (r, c), words in old.items() for at in [(self.lines[0].now_at(r), self.lines[1].now_at(c)) if self.lines else (r, c)] if None not in at}
        for at in sorted({*was, *new}):
            if was.get(at) != new.get(at):
                a, b = _both(*(Cell("s", words, "", words) if words else None for words in (was.get(at), new.get(at))))
                yield {"at": f"{self.place(*at, *at)} 的批注", "of": self.names.of(*at, *at), "was": a, "now": b}

    def counts(self) -> dict[str, int]:
        out = {"cells": len(self.changes), "rows_came": len(self.rows_came), "rows_gone": len(self.rows_gone), "rows_moved": len(self.rows_moved), "cols_came": len(self.cols_came),
               "cols_gone": len(self.cols_gone), "cols_moved": len(self.cols_moved), "anew": int(self.anew and bool(self.old and self.new)),
               "filled": int(self.anew and not self.old), "emptied": int(self.anew and not self.new)}
        return {**out, "shifted": int(not self.still and bool(self.old and self.new) and not any(out.values()))}

    def told(self) -> Iterator[tuple[dict[str, str], int]]:
        """(a row to show, how many places it stands for)"""
        if self.anew:
            a, b = (f"{len(rows)} 行 {len(cols)} 列" for rows, cols in ((self.old_rows, self.old_cols), (self.new_rows, self.new_cols)))
            yield {"at": self.name.strip() or "整张表", "of": "", "says": f"{a} → {b}" if self.old and self.new else f"清空了，原来 {a}" if self.old else f"原来是空的，填上了 {b}"}, 0
            return
        for d in self.cols_came:
            yield {"at": self.name + self.col_name(d), "of": "", "says": f"加的，{len(self.new_cols[d])} 格：{_some(self.new_cols[d].values())}"}, 0
        for c in self.cols_gone:
            yield {"at": f"{self.name}原来的 {self.col_name(c)}", "of": "", "says": f"删掉了，{len(self.old_cols[c])} 格：{_some(self.old_cols[c].values())}"}, 0
        for c, d in self.cols_moved:
            yield {"at": self.name + self.col_name(d), "of": "", "says": f"从 {self.col_name(c)}挪过来的"}, 0
        for by, rows, what, was in ((self.new_rows, self.rows_came, "加的", ""), (self.old_rows, self.rows_gone, "删掉了", "原来的")):
            for a, b in _runs(rows, list(by)):
                run = rows[bisect_left(rows, a):bisect_left(rows, b + 1)]
                for r in run if len(run) <= 3 else ():
                    yield {"at": f"{self.name}{was}第 {r} 行", "of": "", "says": f"{what}：{_some(by[r].values(), 5)}"}, 0
                if len(run) > 3:
                    yield {"at": f"{self.name}{was}第 {a}–{b} 行", "of": "", "says": f"{what} {len(run)} 行，第一行：{_some(by[a].values(), 5)}"}, 0
        if len(self.rows_moved) < SORTED:
            for r, s in sorted(self.rows_moved, key=lambda p: p[1]):
                yield {"at": f"{self.name}第 {s} 行", "of": "", "says": f"从第 {r} 行挪过来的"}, 0
        else:
            at = [x for p in self.rows_moved for x in p]
            yield {"at": f"{self.name}第 {min(at)}–{max(at)} 行", "of": "", "says": "换了顺序"}, 0
        for some, what in ((self.stale, "公式没有跟着挪，算的不是原来那几格了"), *((some, f"公式没有算到新加的{what}") for what, some in self.short.items())):
            if some:
                yield {"at": self._these([x[:2] for x in some]), "of": "", "says": f"{what}：{some[0][3].formula}"}, 0
        yield from self._told_cells()
        if self.follow:
            some = "、".join(f"{self.place(r, c, r, c)} {_short(x.value)} → {_short(y.value)}" for r, c, x, y in self.follow[:3])
            yield {"at": f"公式跟着变的 {len(self.follow)} 格", "of": "", "says": some + (" …" if len(self.follow) > 3 else "")}, 0

    def _told_cells(self) -> Iterator[tuple[dict[str, str], int]]:
        """One by one. Many: the same words put for the same as one, and what lies side by side."""
        rest, by = self.changes, {}
        out: list[tuple[tuple[int, int], dict[str, str], int]] = []
        core = ("", "")
        for x in rest if len(rest) > ALONE else ():
            was, now = (c.formula or c.value if c else "" for c in x[2:])
            if not (core[0] and core[0] in was and len(was) > 40 and was.replace(*core, 1) == now):  # (to find out what is another one in a long text takes its time)
                core = _core(was, now)
            by.setdefault(core, []).append(x)
        used = set()
        for (was, now), g in by.items():  # the same number for the same can be by chance
            if len(g) >= 3 and was and now and (len(g) > len(rest) / 2 or not (_DIGITS.fullmatch(was) and _DIGITS.fullmatch(now))):
                whole = {(x[2].formula or x[2].value, x[3].formula or x[3].value) for x in g}
                was, now = next(iter(whole)) if len(whole) == 1 else (f"…{was}…", f"…{now}…")
                out.append((g[0][:2], {"at": self._these([x[:2] for x in g]), "of": "", "was": _short(was), "now": _short(now)}, len(g)))
                used |= {x[:2] for x in g}
        for g in self._pieces([x for x in rest if x[:2] not in used]) if by else [[x] for x in rest]:
            (r, c, x, y), (s, d, *_) = g[0], g[-1]
            row = {"at": self.place(r, c, s, d), "of": self.names.of(r, c, s, d)}
            if len(g) == 1:
                row["was"], row["now"] = _both(x, y)
            else:
                filled, emptied = all(x is None for _, _, x, _ in g), all(y is None for *_, y in g)
                some = [_both(x, y) for _, _, x, y in g]
                one = {now if filled else was for was, now in some}
                if (filled or emptied) and len(one) == 1:
                    row["says"] = f"{len(g)} 格{'都填上了' if filled else '清空了，原来都是'}「{next(iter(one))}」"
                else:
                    row["says"] = f"{len(g)} 格{'填上了' if filled else '清空了，原来是' if emptied else ''}：" \
                        + "、".join(now if filled else was if emptied else f"{was or '空'} → {now or '空'}" for was, now in some[:3]) + (" …" if len(g) > 3 else "")
            out.append(((r, c), row, len(g)))
        yield from ((row, n) for _, row, n in sorted(out, key=lambda x: x[0]))

    def _pieces(self, some: list[Change]) -> Iterator[list[Change]]:
        """What lies side by side as one piece of the table, the others alone."""
        left = {x[:2]: x for x in some}
        rows = sorted({*self.new_rows, *(r for r, _ in left)})
        below = dict(zip(rows, rows[1:]))

        def piece(r: int, c: int, down: bool) -> list[tuple[int, int]]:
            rs, cs = [r], [c]
            for first in (down, not down):
                if first:
                    while (n := below.get(rs[-1])) and all((n, k) in left for k in cs):
                        rs.append(n)
                else:
                    while all((k, cs[-1] + 1) in left for k in rs):
                        cs.append(cs[-1] + 1)
            return [(k, d) for k in rs for d in cs]
        for at in list(left):
            if at in left:
                best = max(piece(*at, True), piece(*at, False), key=len)
                yield [left.pop(x) for x in (best if len(best) >= 3 else [at])]

    def _these(self, at: list[tuple[int, int]]) -> str:
        """B2:B9; B2、B5、B9 等 18 格"""
        (r, c), (s, d) = at[0], at[-1]
        if len(at) > 2 and all(k == c for _, k in at):
            if c not in self._down:
                self._down[c] = sorted(self.new_cols.get(c, ()))
            if bisect_left(self._down[c], s + 1) - bisect_left(self._down[c], r) == len(at) and all(x in self.new for x in at):
                return f"{self.place(r, c, s, d)}（{len(at)} 格）"
        return "、".join(self.place(*x, *x) for x in at[:3]) + (f" 等 {len(at)} 格" if len(at) > 3 else "")


def _runs(some: list[int], every: list[int]) -> Iterator[tuple[int, int]]:
    """Neighbours as one: (first, last)."""
    place = {r: n for n, r in enumerate(every)}
    run: list[int] = []
    for r in sorted(some):
        if run and place[r] - place[run[-1]] != 1:
            yield run[0], run[-1]
            run = []
        run.append(r)
    if run:
        yield run[0], run[-1]


def _short(words: str, room: int = 48) -> str:
    words = " ".join(words.split())
    return words if len(words) <= room else words[:room * 2 // 3] + "…" + words[len(words) - room // 4:]


def _shown(c: Cell | None) -> str:
    if c is None:
        return ""
    return _short(c.formula) + (f"（{_short(c.value, 20)}）" if c.value else "") if c.formula else _short(c.value)


def _both(x: Cell | None, y: Cell | None) -> tuple[str, str]:
    """What a cell was and what it is, so that one can see what is different."""
    was, now = _shown(x), _shown(y)
    if x and y and x.formula and not y.formula:
        return was, now + "（不再是公式）"
    if x and y and not x.formula and not y.formula and x.value != y.value and max(len(x.value), len(y.value)) > 48 and (places := _places(x.value, y.value)):
        was, now = ("；".join(_short(p[k], 48 // min(len(places), 2)) for p in places[:2]) for k in (0, 1))  # a long text: where it differs
        now += f"（共 {len(places)} 处）" if len(places) > 2 else ""
    if x and y and was == now and not x.formula and not y.formula:
        if x.value != y.value:  # only its spaces
            if len(x.value) > 48 or len(y.value) > 48:
                return was, now + "（空格变了）"
            return tuple(c.value.replace(" ", "␣").replace("\u3000", "␣␣").replace("\n", "↵").replace("\t", "⇥") for c in (x, y))
        kinds = {"n": "数字", "s": "文字"}
        return tuple(f"{w}（{kinds.get(c.what, '')}）" for w, c in ((was, x), (now, y)))
    return was, now


def _some(cells: Iterable[Cell], n: int = 3) -> str:
    cells = list(cells)
    return "、".join(_short(_shown(c), 20) for c in cells[:n]) + (" …" if len(cells) > n else "")


def _core(was: str, now: str) -> tuple[str, str]:
    """The words that were put for others, when it is one place: ("分公司", "总部")."""
    if was and now and not was.startswith("=") and len(was) < 500 and len(now) < 500:
        ops = office_edit.differences(was, now)
        if len(ops) == 1 and ops[0][0] < ops[0][1] and ops[0][2]:
            return was[ops[0][0]:ops[0][1]], ops[0][2]
    return was, now


# ---------- words ----------

class _Doc:
    """The paragraphs and tables of a Word file. Its automatic numbers are not in them: they change by themselves."""

    def __init__(self, raw: bytes, veil: _Veil):
        self.lines: list[tuple[str, str]] = []  # its words, the heading that it stands under
        self.tables: list[Grid] = []
        self.before: list[int] = []  # how many paragraphs stand before each table
        self.head, self.veil = "", veil
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.d = d = office._Docx(_pack(z))
            body = office._kid(d.root, "body")
            self._walk(body if body is not None else ())
            self.edges = [veil.over(t) for root in d.edges for t in (" ".join(" ".join(d.blocks(root)).split()),) if re.search(r"\w", t) and not t.isdigit()]
        self.notes = [veil.over(re.sub(r"^(批注|脚注|尾注)\d+", r"\1", n)) for n in d.notes]

    def _walk(self, e: Any) -> None:
        for c in e:
            n = office._name(c)
            if n == "p":
                text = self.veil.over(office_edit._NOTES.sub("", self.d.inline(c)).strip("\n"))
                if text.strip():
                    self.lines.append((text, self.head))
                    if self.d.level(c):
                        self.head = _short(text, 16)
            elif n == "tbl":
                grid: Grid = {}
                for r, row in enumerate(self.d.rows(c), 1):
                    for k, x in enumerate(self.veil.over(office_edit._NOTES.sub("", x)) for x in row):
                        if x:
                            grid[r, k] = Cell("s", x, "", x)
                self.tables.append(grid)
                self.before.append(len(self.lines))
            elif n in ("sdt", "sdtContent", "customXml", "ins", "moveTo", "smartTag"):
                self._walk(c)


def _bag(words: str) -> collections.Counter:
    return collections.Counter(w for w in office_edit._WORDS.findall(words) if not w.isspace())


_MARKS = re.compile(r"[，。；：、！？\n]|[,.;:!?](?=\s)")


_SENTENCE = re.compile(r"[^。！？!?；;\n]*(?:[。！？!?；;\n]+|$)")


def _differences(old: str, new: str) -> list[tuple[int, int, str]]:
    """What office_edit says. That takes its time with a long text: there only the sentences that are other ones are held against each other."""
    if len(old) + len(new) <= LONG:
        return office_edit.differences(old, new)
    a, b = ([x for x in _SENTENCE.findall(t) if x] for t in (old, new))
    ids: dict[str, int] = {}
    x, y = ([ids.setdefault(t, len(ids)) for t in some] for some in (a, b))
    at = [0]
    for t in a:
        at.append(at[-1] + len(t))
    out: list[tuple[int, int, str]] = []
    for (i0, j0), (i1, j1) in _between(_in_order(x, y), len(a), len(b)):
        was, now = "".join(a[i0 + 1:i1]), "".join(b[j0 + 1:j1])
        if was != now:
            out += [(at[i0 + 1] + s, at[i0 + 1] + e, t) for s, e, t in office_edit.differences(was, now)] if len(was) + len(now) <= LONG else [(at[i0 + 1], at[i1], now)]
    return out


def _places(old: str, new: str) -> list[tuple[str, str, str, str]]:
    """Where two sentences differ: (what was there, what is there now), with a few words around it and without."""
    joined: list[tuple[int, int, str]] = []
    for a, b, t in _differences(old, new):
        if joined and a - joined[-1][1] <= NEAR:
            a0, b0, t0 = joined.pop()
            a, t = a0, t0 + old[b0:a] + t
        joined.append((a, b, t))
    out = []
    for a, b, t in joined:
        left, right = _MARKS.split(old[:a])[-1], _MARKS.split(old[b:], maxsplit=1)[0]
        if not (left + old[a:b] + right).strip() or not (left + t + right).strip():  # between two marks: what stands beside them helps to find it
            left, right = old[:a], old[b:]
        if len(left) > CLAUSE:
            left = "…" + re.sub(r"^[A-Za-z0-9.,]+(?<=[A-Za-z0-9])(?=.)", "", left[-ROOM:]) if left[-ROOM - 1].isalnum() and left[-ROOM - 1].isascii() else "…" + left[-ROOM:]
        if len(right) > CLAUSE:
            right = (re.sub(r"[A-Za-z0-9.,]+$", "", right[:ROOM]) if right[ROOM].isalnum() and right[ROOM].isascii() else right[:ROOM]) + "…"
        out.append(((left + old[a:b] + right).strip(), (left + t + right).strip(), old[a:b], t))
    return out


def _lines_changed(old: list[tuple[str, str]], new: list[tuple[str, str]], at: Callable[[int], str]) -> tuple[list[tuple[dict[str, str], int]], dict[str, int], _Match]:
    """Paragraphs, each with what it stands under. at: how the n-th is called. (rows with the places they stand for, how many of what, which is which)"""
    bags_old, bags_new = [_bag(t) for t, _ in old], [_bag(t) for t, _ in new]
    m = _matched([t for t, _ in old], [t for t, _ in new], lambda i, j: _share(bags_old[i], bags_new[j]))
    changed = [(j, old[i][0], new[j][0]) for i, j in sorted(m.pairs.items(), key=lambda p: p[1]) if old[i][0] != new[j][0]]
    found = [(j, *p) for j, was, now in changed for p in (_places(was, now) or [(was, now, was, now)])]
    out: list[tuple[int, dict[str, str], int]] = []

    def of(lines: list[tuple[str, str]], j: int, shown: str = "") -> str:
        text, head = lines[j]
        return head or ("" if len(text) <= 24 or shown and text.lstrip().startswith(shown[:6]) else _begins(text))
    same: dict[tuple[str, str], list[int]] = {}
    for j, _, _, a, b in found if len(found) > ALONE else ():
        if a.strip() and b.strip():
            same.setdefault((a, b), []).append(j)
    same = {k: v for k, v in same.items() if len(v) >= 3}
    for (a, b), js in same.items():
        few = list(dict.fromkeys(js))
        out.append((js[0], {"at": "、".join(at(j) for j in few[:3]) + (f" 等 {len(js)} 处" if len(js) > 3 else ""), "of": "", "was": _short(a), "now": _short(b)}, len(js)))
    for j, was, now, a, b in found:
        if (a, b) not in same:
            seen = {"was": _short(was), "now": _short(now)}
            out.append((j, {"at": at(j), "of": of(new, j, was), **(seen if seen["was"] != seen["now"] else {"says": f"空格变了：{seen['now']}"})}, 1))
    for i in m.moved:
        j = m.pairs[i]
        out.append((j, {"at": at(j), "of": "", "says": f"从{at(i)}挪过来的：{_short(new[j][0], 40)}"}, 0))
    for lines, some, what in ((new, m.came, "加的"), (old, m.gone, "删掉了")):
        for a, b in _runs(some, list(range(len(lines)))):
            n, was = b - a + 1, "原来的" if lines is old else ""
            if n > 3 and len(some) > ALONE // 2:
                out.append((a, {"at": was + _span(at(a), at(b)), "of": "", "says": f"{what} {n} 段，从「{_begins(lines[a][0])}」开始"}, 0))
                continue
            out += [(j, {"at": was + at(j), "of": of(lines, j, lines[j][0]), "says": f"{what}：{_short(lines[j][0], 60)}"}, 0) for j in range(a, b + 1)]
    out.sort(key=lambda x: x[0])
    return [(row, n) for _, row, n in out], {"changed": len(changed), "places": len(found), "came": len(m.came), "gone": len(m.gone), "moved": len(m.moved)}, m


def _begins(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 12 else text[:12] + "…"


def _span(a: str, b: str) -> str:
    """第 5 段, 第 9 段 → 第 5–9 段"""
    return re.sub(r"\d+", lambda m: f"{m[0]}–{re.search(r'[0-9]+', b)[0]}", a, count=1)


# ---------- the three kinds ----------

def _tables(old: dict[str, Grid], new: dict[str, Grid]) -> Iterator[tuple[str, Any]]:
    """The sheets, each with what it was: by name, or as what is in it, under another one."""
    gone, came = [n for n in old if n not in new], [n for n in new if n not in old]
    bags = {id(g): collections.Counter(c.key for c in g.values()) for g in (*(old[n] for n in gone), *(new[n] for n in came))}
    renamed = _likest(list(range(len(gone))), list(range(len(came))), lambda i, j: _share(bags[id(old[gone[i]])], bags[id(new[came[j]])]) if old[gone[i]] or new[came[j]] else 1.0)
    was = {came[j]: gone[i] for i, j in renamed.items()}
    for name in new:
        if name in was or name in old:
            yield name, (was.get(name, name), old[was.get(name, name)], new[name])
        else:
            yield name, (None, None, new[name])
    for i, name in enumerate(gone):
        if i not in renamed:
            yield name, (name, old[name], None)


def _alike(old: Iterable[str], new: Iterable[str]) -> float:
    """Of two texts: as much for its paragraphs as for its words."""
    old, new = list(old), list(new)
    return (_share(collections.Counter(old), collections.Counter(new)) + _share(_bag("\n".join(old)), _bag("\n".join(new)))) / 2


def _of_sheets(was_all: _Sheets, now_all: _Sheets, nothing: str = "内容没变") -> tuple[dict[str, Any], float]:
    old, new = was_all.grids, now_all.grids
    rows: list[tuple[dict[str, str], int]] = []
    n: collections.Counter = collections.Counter()
    lost: list[str] = []
    stale: list[str] = []
    short: dict[str, list[str]] = {"行": [], "列": []}

    def placed(before: str) -> Callable[[int, int, int, int], str]:
        return lambda r, c, s, d: f"{before}{office.column_name(c)}{r}" + ("" if (r, c) == (s, d) else f":{office.column_name(d)}{s}")
    parts = list(_tables(old, new))
    before = {name: f"{name} " if len(new) > 1 else "" for name in new}
    tables = {name: _Table(a, b, before[name], placed(before[name]), lambda c: f"{office.column_name(c)} 列") for name, (_, a, b) in parts if a is not None and b is not None}
    sheets, gone = {was: (name, tables[name]) for name, (was, _, _) in parts if name in tables}, [was for _, (was, _, b) in parts if b is None]
    calm = not gone and all(was == name and t.still for was, (name, t) in sheets.items())
    for name, (was, a, b) in parts:
        if a is None or b is None:
            size = len(b if a is None else a)
            n["sheets_came" if a is None else "sheets_gone"] += 1
            rows.append(({"at": f"表「{name}」", "of": "", "says": f"{'加的' if a is None else '删掉了'}（{f'{size} 格' if size else '空的'}）"}, 0))
            continue
        if was != name:
            n["sheets_renamed"] += 1
            rows.append(({"at": f"表「{name}」", "of": "", "says": f"原来叫「{was}」"}, 0))
        if (off := name in now_all.hidden) != (was in was_all.hidden):
            n["hidden" if off else "shown"] += 1
            rows.append(({"at": f"表「{name}」", "of": "", "says": "隐藏了" if off else "不再隐藏"}, 0))
        t = tables[name].look(was, name, sheets, gone, calm)
        n.update(t.counts())
        rows += t.told()
        notes = list(t.notes(was_all.notes.get(was, {}), now_all.notes.get(name, {})))
        n["notes"] += len(notes)
        rows += ((x, 1) for x in notes)
        for some, out in ((t.stale, stale), *((t.short[k], short[k]) for k in short), ([x for x in t.changes if x[2] and x[2].formula and not (x[3] and x[3].formula)], lost)):
            out += [t.place(r, c, r, c) for r, c, *_ in some]
    if _out_of_order({list(old).index(was): list(new).index(name) for was, (name, _) in sheets.items()}):
        n["sheets_sorted"] = 1
        rows.append(({"at": "现在的顺序", "of": "", "says": _short("、".join(new))}, 0))
    says = [x for x in (f"动了 {n['cells']} 格" if n["cells"] else "", *_rows_and_columns(n, "张表"), f"加了 {n['sheets_came']} 张表" if n["sheets_came"] else "",
                        f"删了 {n['sheets_gone']} 张表" if n["sheets_gone"] else "", f"{n['sheets_renamed']} 张表改了名" if n["sheets_renamed"] else "",
                        "表换了顺序" if n["sheets_sorted"] else "", f"隐藏了 {n['hidden']} 张表" if n["hidden"] else "", f"{n['shown']} 张表不再隐藏" if n["shown"] else "",
                        f"批注 {n['notes']} 处" if n["notes"] else "") if x]
    share = _share(*(collections.Counter(c.key for g in some.values() for c in g.values()) for some in (old, new)))
    check: dict[str, list[str]] = {}
    for k, some, what in (("stale", stale, "公式没有跟着挪，算的不是原来那几格了"), *(("short", some, f"公式没有算到新加的{what}") for what, some in short.items()), ("lost", lost, "公式没了")):
        if some:
            check.setdefault(k, []).append(f"{len(some)} 格{what}（{'、'.join(some[:3])}{' 等' if len(some) > 3 else ''}）")
    return _made(says, rows, {k: "，".join(x) for k, x in check.items()}, nothing), share


def _rows_and_columns(n: collections.Counter, table: str, there: str = "") -> list[str]:
    out = [f"加了 {n['rows_came']} 行" if n["rows_came"] else "", f"删了 {n['rows_gone']} 行" if n["rows_gone"] else "", f"加了 {n['cols_came']} 列" if n["cols_came"] else "",
           f"删了 {n['cols_gone']} 列" if n["cols_gone"] else "", "行换了顺序" if n["rows_moved"] >= SORTED else f"{n['rows_moved']} 行换了位置" if n["rows_moved"] else "",
           f"{n['cols_moved']} 列换了位置" if n["cols_moved"] else "",
           *(f"{n[k]} {table}{what}" if n[k] else "" for k, what in (("anew", "几乎全换了"), ("filled", "原来是空的，填上了"), ("emptied", "清空了"))),
           "内容没变，只是挪了位置" if n["shifted"] and not any(v for k, v in n.items() if k != "shifted") else ""]
    return [there + x if i == 0 else x for i, x in enumerate(x for x in out if x)]


def _of_words(raw_old: bytes, raw_new: bytes, veil: _Veil) -> tuple[dict[str, Any], float]:
    old, new = _Doc(raw_old, veil), _Doc(raw_new, veil)
    rows, n, lines = _lines_changed(old.lines, new.lines, lambda j: f"第 {j + 1} 段")
    if max(len(old.lines), len(new.lines)) >= 8 and n["changed"] + n["came"] + n["gone"] and not any(t in {x for x, _ in old.lines} for t, _ in new.lines) \
            and _share(_bag("\n".join(t for t, _ in old.lines)), _bag("\n".join(t for t, _ in new.lines))) < 0.4:
        rows, n = [({"at": "正文", "of": "", "says": f"{len(old.lines)} 段 → {len(new.lines)} 段"}, 0)], {"anew": 1}
    says = ["正文几乎全部重写了" if n.get("anew") else "", (f"改了 {n['changed']} 段" + (f"，共 {n['places']} 处" if n["places"] > n["changed"] else "")) if n.get("changed") else "",
            f"加了 {n['came']} 段" if n.get("came") else "", f"删了 {n['gone']} 段" if n.get("gone") else "", f"{n['moved']} 段挪了位置" if n.get("moved") else ""]
    total: collections.Counter = collections.Counter()
    same, moved = _matched_tables(old.tables, new.tables), set(lines.moved)
    stay = sorted(p for p in lines.pairs.items() if p[0] not in moved)
    for i, j in (*sorted(same.pairs.items(), key=lambda p: p[1]), *((None, j) for j in same.came), *((i, None) for i in same.gone)):
        if i is None or j is None:
            grid = new.tables[j] if i is None else old.tables[i]
            total["tables_came" if i is None else "tables_gone"] += 1
            rows.append(({"at": f"{'原来的' if j is None else ''}第 {(i if j is None else j) + 1} 个表格", "of": "", "says": f"{'加的' if i is None else '删掉了'}（{len({r for r, _ in grid})} 行）"}, 0))
            continue
        name = f"第 {j + 1} 个表格" if len(new.tables) > 1 else "表格"
        if i in same.moved or not n.get("anew") and bisect_left(stay, (old.before[i], -1)) != bisect_left([b for _, b in stay], new.before[j]):
            total["tables_moved"] += 1
            rows.append(({"at": name, "of": "", "says": f"换了位置，现在在{f'第 {new.before[j]} 段后面' if new.before[j] else '最前面'}"}, 0))

        def place(r: int, c: int, s: int, d: int, name: str = name) -> str:
            return f"{name}第 {r} 行第 {c + 1} 列" if (r, c) == (s, d) else f"{name}第 {c + 1} 列第 {r}–{s} 行" if c == d else f"{name}第 {r} 行第 {c + 1}–{d + 1} 列"
        t = _Table(old.tables[i], new.tables[j], name, place, lambda c: f"第 {c + 1} 列").look()
        total.update(t.counts())
        rows += t.told()
    says += [f"表格里动了 {total['cells']} 格" if total["cells"] else "", *_rows_and_columns(total, "个表格", "" if total["cells"] else "表格里"),
             f"加了 {total['tables_came']} 个表格" if total["tables_came"] else "", f"删了 {total['tables_gone']} 个表格" if total["tables_gone"] else "",
             f"{total['tables_moved']} 个表格换了位置" if total["tables_moved"] else ""]
    for what, a, b in (("页眉页脚", old.edges, new.edges), ("批注和脚注", old.notes, new.notes)):
        some, m, _ = _lines_changed([(x, "") for x in dict.fromkeys(a)], [(x, "") for x in dict.fromkeys(b)], lambda j, what=what: what)
        if some:
            says.append(f"{what} {m['places'] + m['came'] + m['gone'] or 1} 处")
            rows += some
    return _made([x for x in says if x], rows, nothing="文字没变"), _alike(*([*(t for t, _ in d.lines), *(c.value for g in d.tables for c in g.values())] for d in (old, new)))


def _matched_tables(old: list[Grid], new: list[Grid]) -> _Match:
    bags = [[collections.Counter(c.key for c in g.values()) for g in some] for some in (old, new)]
    m = _matched(*([tuple((at, c.key) for at, c in sorted(g.items())) for g in some] for some in (old, new)), lambda i, j: _share(bags[0][i], bags[1][j]))
    others = {i: j for i, j in m.pairs.items() if not _share(bags[0][i], bags[1][j]) and max(old[i], default=0) != max(new[j], default=0)}  # only at the same place
    return m._replace(pairs={i: j for i, j in m.pairs.items() if i not in others}, came=sorted([*m.came, *others.values()]), gone=sorted([*m.gone, *others]), moved=[i for i in m.moved if i not in others])


def _numbers_changed(was: list[list[str]], now: list[list[str]]) -> str:
    """Which numbers of a chart, when they are few: ：一店 一月 120 → 220；加的：四店. The names of its series stand in the first row, those along the axis in the first column."""
    if any(not t or {*map(len, t)} != {len(t[0])} or len({r[0] for r in t}) < len(t) or len({*t[0]}) < len(t[0]) for t in (was, now)):
        return ""
    old, new = ({(r[0], h): x for r in t[1:] for h, x in zip(t[0][1:], r[1:])} for t in (was, now))
    its = [f"{p} {h}".strip() + f" {x or '空'} → {new[p, h] or '空'}" for (p, h), x in old.items() if new.get((p, h), x) != x]
    said, names = ["、".join(its)] * (0 < len(its) <= 3), [[*(r[0] for r in t[1:]), *t[0][1:]] for t in (was, now)]
    for what, some, others in (("加的", *names[::-1]), ("去掉的", *names)):
        if left := [_short(x, 12) for x in some if x and x not in others]:
            said.append(f"{what}：{'、'.join(left[:4])}{f' 等 {len(left)} 个' if len(left) > 4 else ''}")
    return "：" + "；".join(said) if said else ""


def _of_slides(raw_old: bytes, raw_new: bytes, veil: _Veil) -> tuple[dict[str, Any], float]:
    def pages(raw: bytes) -> tuple[list[tuple[str, list[str], bool]], str]:
        """(its title, its lines, is it hidden) of each, and what stands at the foot of all"""
        out, foot = [], ""
        for line in veil.over(office.read(raw)).split("\n"):
            if m := re.match(r"## 第 \d+ 页(?:：(.*?))?(（隐藏的）)?$", line):
                out.append((m[1] or "", [m[1]] if m[1] else [], bool(m[2])))
            elif line.startswith(office.FOOT):
                foot = line[len(office.FOOT):]
            elif out and re.search(r"[^|:\s-]", line) and not office.CHART_REMARK.fullmatch(line.strip()):  # (not the line under the head of a table)
                out[-1][1].append(line.strip().strip("|").replace(" | ", "，").strip())
        return out, foot
    (old, foot_old), (new, foot_new) = pages(raw_old), pages(raw_new)

    def drawn(lines: list[str]) -> list[tuple[int, int]]:
        """Where the charts are among the lines: from the head of the numbers to the line that names the chart."""
        out = []
        for end, x in enumerate(lines):
            if office.CHART_LINE.match(x):
                first = end
                while first and not lines[first].startswith("，") and 0 < lines[first - 1].count("，") == lines[end - 1].count("，"):
                    first -= 1
                out.append((first, end + 1))
        return out

    def plain(lines: list[str]) -> list[str]:
        """Without the charts."""
        away = {i for a, b in drawn(lines) for i in range(a, b)}
        return [x for i, x in enumerate(lines) if i not in away]

    def named(line: str, title: str = "") -> str:
        """柱形图「各店」, of the line that would make it."""
        m = re.match(r"图表：([^，]+)(?:，标题：(.+?))?(?:，(?:按行|按列|全画|加趋势线|(?:数据|横轴|纵轴|柱子|折线|右轴|标签|单位)：.*))*$", line)
        return line if m is None else m[1] + (f"「{_short(m[2] or title, 40)}」" if m[2] or title else "")

    def called(lines: list[str]) -> list[str]:
        """The lines that would make the charts, without what only says how the table is read."""
        key = "(?:数据|横轴|纵轴|柱子|折线|右轴|标签|单位)："
        return [re.sub(rf"(?:，(?:按行|按列|全画|加趋势线|{key}(?:(?!，(?:按行|按列|全画|加趋势线|{key}))[^：])*))+$", "", x) if office.CHART_LINE.match(x) else x for x in lines]

    def turned(was: list[str], now: list[str]) -> list[str]:
        """The new lines, with the numbers of a chart written the way they were when it shows them the other way round now: rows for columns."""
        ends = [drawn(lines) for lines in (was, now)]
        for (a, b), (c, d) in reversed([*zip(*ends)]) if len(ends[0]) == len(ends[1]) else ():
            grids = [[x.split("，") for x in lines] for lines in (was[a:b - 1], now[c:d - 1])]
            (over, before), (over_, before_) = (({*g[0][1:]}, {r[0] for r in g[1:]}) if g else (set(), set()) for g in grids)
            if len(over & before_) + len(before & over_) > len(over & over_) + len(before & before_):
                now = [*now[:c], *map("，".join, zip(*grids[1])), *now[d - 1:]]
        return now
    bags = [[(_bag("\n".join(lines)), _bag("\n".join(plain(lines)))) for _, lines, _ in some] for some in (old, new)]
    ids = [office.slide_ids(raw) for raw in (raw_old, raw_new)]
    graphs = [[collections.Counter(tuple(lines[a:b]) for a, b in drawn(lines)) for _, lines, _ in some] for some in (old, new)]
    grown = lambda i, j: ids[0][i:i + 1] == ids[1][j:j + 1] != [] and not plain(old[i][1]) and not graphs[0][i] - graphs[1][j]  # a slide without words, which has one chart more now
    m = _matched([tuple(x[1]) for x in old], [tuple(x[1]) for x in new], lambda i, j: max(_share(bags[0][i][0], bags[1][j][0]), 0.9 * _share(bags[0][i][1], bags[1][j][1]), 1.0 * grown(i, j)))  # (a chart brings many words along)
    rows: list[tuple[int, dict[str, str], int]] = []
    changed = places = 0
    off, on = ([j for i, j in sorted(m.pairs.items()) if (old[i][2], new[j][2]) == x] for x in ((False, True), (True, False)))
    rows += [(j, {"at": f"第 {j + 1} 页", "of": "", "says": what}, 0) for some, what in ((off, "隐藏了"), (on, "不再隐藏")) for j in some]
    charts: list[tuple[int, dict[str, str], int]] = []
    for i, j in sorted(m.pairs.items(), key=lambda p: p[1]):
        was, now = old[i][1], new[j][1]
        had, has = (collections.Counter(tuple(lines[a:b]) for a, b in drawn(lines)) for lines in (was, now))
        if not had - has:  # all of the charts are there still: what is new among them is told by its name, not number by number
            more = has - had
            for a, b in reversed(drawn(now)):
                if more[its := tuple(now[a:b])]:
                    more[its] -= 1
                    now = now[:a] + now[b:]
                    charts.insert(0, (j, {"at": "图表", "of": "", "says": f"在第 {j + 1} 页加了{named(its[-1], new[j][0])}"}, 0))
        elif not has - had:  # and here some are gone
            less = had - has
            for a, b in reversed(drawn(was)):
                if less[its := tuple(was[a:b])]:
                    less[its] -= 1
                    was = was[:a] + was[b:]
                    charts.insert(0, (j, {"at": f"第 {j + 1} 页", "of": "", "says": f"删掉了{named(its[-1], old[i][0])}"}, 0))
        same, now = now, turned(was, now)
        ends, its = (drawn(was), drawn(now)), []
        for (a, b), (c, d) in reversed([*zip(*ends)]) if len(ends[0]) == len(ends[1]) else ():  # what becomes of a chart is told as a whole: 柱形图「甲」 → 折线图「乙」, 折线图「乙」里的数改了
            page, one, two = {"at": f"第 {j + 1} 页", "of": new[j][0]}, named(was[b - 1]), named(now[d - 1])
            grids = [[x.split("，") for x in lines] for lines in (was[a:b - 1], now[c:d - 1])]
            drawn_as = [re.findall("，(柱子|折线|右轴)：([^，]*)", x) for x in (was[b - 1], now[d - 1])]
            if one == two and (grids[0] != grids[1] and sorted(zip(*grids[0])) == sorted(zip(*grids[1])) or grids[0] == grids[1] and drawn_as[0] != drawn_as[1]):  # the same numbers in another way
                its.insert(0, {**page, "says": f"{two}的画法改了"})
            elif grids[0] != grids[1]:
                its.insert(0, {**page, "says": f"{two}里的数改了" + _numbers_changed(*grids)})
            if one != two:
                its.insert(0, {**page, "was": one, "now": two})
            now = [*now[:c], *was[a:b], *now[d:]]
        rows += [(j, r, 1) for r in its]
        if its or was != now:
            some, n, _ = _lines_changed([(x, old[i][0]) for x in called(was)], [(x, new[j][0]) for x in called(now)], lambda _, j=j: f"第 {j + 1} 页")
            changed, places = changed + 1, places + len(its) + n["places"] + n["came"] + n["gone"] + n["moved"]
            rows += [(j, r, k) for r, k in some]
        elif was != same:
            changed, places = changed + 1, places + 1
            rows.append((j, {"at": f"第 {j + 1} 页", "of": "", "says": "图表的行和列对调了"}, 1))
    for some, js, what in ((new, m.came, "加的"), (old, m.gone, "删掉了")):
        for j in js:
            title, lines, _ = some[j]
            its = [lines[b - 1] for _, b in drawn(lines)]
            if some is new and len(its) == 1 and not [x for x in plain(lines) if x != title]:
                charts.append((j, {"at": "图表", "of": "", "says": f"新开了第 {j + 1} 页，放了{named(its[0], title)}"}, 0))
            else:
                rows.append((j, {"at": f"{'原来的' if some is old else ''}第 {j + 1} 页", "of": "", "says": f"{what}：{_short(' '.join([*plain(lines), *its]), 40) or '空白页'}"}, 0))
    rows += charts
    rows += [(m.pairs[i], {"at": f"第 {m.pairs[i] + 1} 页", "of": "", "says": f"从第 {i + 1} 页挪过来的"}, 0) for i in m.moved]
    if foot_old != foot_new:
        rows.append((EVERY, {"at": "每页下面的字", "of": "", "was": _short(foot_old), "now": _short(foot_new)}, 1))
    says = [(f"改了 {changed} 页" + (f"，共 {places} 处" if places > changed else "")) if changed else "", f"加了 {len(m.came)} 页" if m.came else "", f"删了 {len(m.gone)} 页" if m.gone else "",
            f"{len(m.moved)} 页换了位置" if m.moved else "", f"隐藏了 {len(off)} 页" if off else "", f"{len(on)} 页不再隐藏" if on else "", "每页下面的字改了" if foot_old != foot_new else ""]
    return _made([x for x in says if x], [(r, k) for _, r, k in sorted(rows, key=lambda x: x[0])], nothing="" if charts else "文字没变"), _alike(
        *([x for _, lines, _ in some for x in lines] for some in (old, new)))


_THINGS = {"图表": ("个", r"/charts/chart[^/]*\.xml$"), "图片": ("张", r"/media/[^/]+\.(?:png|jpe?g|gif|bmp|emf|wmf|tiff?|webp)$"),
           "文本框或形状": ("个", r"/xl/drawings/drawing[^/]*\.xml$"), "按钮或选项框": ("个", r"/ctrlProps/[^/]+\.xml$"), "切片器": ("个", r"/slicers/[^/]+\.xml$"),
           "透视表": ("个", r"/pivotTables/[^/]+\.xml$"), "宏": ("", r"/vbaProject\.bin$")}  # what a script that knows nothing of them loses
_COUNTED = {"按钮或选项框", "切片器", "透视表"}


def _drawn(raw: bytes, in_book: bool) -> Hashable:
    """What a chart shows: of what kind it is, the cells that it is made of, its words. How that is written down each program does in its own way."""
    kinds, cells, words, values = [], [], [], []
    for e in ET.fromstring(raw).iter():
        n, text = office._name(e), (e.text or "").strip()
        if n.endswith("Chart"):
            kinds.append(n)
        elif n in ("barDir", "grouping") and (how := office._get(e, "val")) in ("bar", "stacked", "percentStacked"):
            kinds.append(how)
        elif text and (some := {"f": cells, "t": words, "v": values}.get(n)) is not None:
            some.append(text.replace("'", "") if n == "f" else text)
    return tuple(kinds), tuple(cells), tuple(words), () if in_book and cells else tuple(values)  # (in a table the numbers are told of anyway)


def _things(raw: bytes) -> tuple[dict[str, collections.Counter], dict[Hashable, tuple[str, bytes]]]:
    """What else is in the file, each by what it is made of; and the charts themselves: which part it is, and that."""
    out: dict[str, collections.Counter] = {what: collections.Counter() for what in _THINGS}
    charts: dict[Hashable, tuple[str, bytes]] = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        away = _marked_as_deleted(z)
        for part in z.infolist():
            for what, (_, name) in _THINGS.items():
                if re.search(name, "/" + part.filename, re.I) and part.filename not in away:
                    try:
                        if what == "文本框或形状":
                            out[what].update(" ".join("".join(t.text or "" for t in e.iter() if office._name(t) == "t").split())
                                             for e in ET.fromstring(z.read(part)).iter() if office._name(e) in ("sp", "cxnSp"))
                            continue
                        key = 0 if what in _COUNTED else part.CRC
                        if what == "图表" and part.file_size < 2_000_000:
                            data = z.read(part)
                            key = _drawn(data, part.filename.startswith("xl/"))
                            charts[key] = part.filename, data
                    except office.BROKEN:
                        key = part.CRC
                    out[what][key] += 1
    return out, charts


def _marked_as_deleted(z: zipfile.ZipFile) -> set[str]:
    """The charts of a document that only wait for somebody to accept that they are gone."""
    try:
        pack = office._Pack(z)
        if not pack.main.startswith("word/") or not re.search(rb"<(?:\w+:)?(?:del|moveFrom)\s", z.read(pack.main)):
            return set()
        rels = pack.rels(pack.main)
        return {rels[office._get(c, "id")][1] for d in pack.xml(pack.main).iter() if office._name(d) in ("del", "moveFrom") for c in d.iter() if office._name(c) == "chart" and office._get(c, "id") in rels}
    except office.BROKEN:
        return set()


_called = lambda c, veil: c[0] + (f"「{_short(veil.over(c[1]), 40)}」" if c[1] else "")  # 柱形图「各店」


def _of_charts(off: collections.Counter, on: collections.Counter, old: dict[Hashable, tuple[str, bytes]], new: dict[Hashable, tuple[str, bytes]], raw: bytes, veil: _Veil) -> tuple[list[dict[str, str]], int, int, int] | None:
    """What has become of each chart that is not as it was, and how many are changed, gone and new; None when they are too many, or cannot be read. raw: the file as it is now."""
    if off.total() + on.total() > 10 or {*off.values(), *on.values()} - {1} or any(k not in old for k in off) or any(k not in new for k in on):
        return None
    before, after = [old[k] for k in off], [new[k] for k in on]
    try:
        read = [[office._chart(ET.fromstring(x)) for _, x in some] for some in (before, after)]
    except office.BROKEN:
        return None
    if any(c[0] == "别的图" for some in read for c in some):
        return None
    names, places = (lambda c: {x for x in (c[2][0][1:] if c[2] else ()) if x}), (lambda c: {r[0] for r in c[2][1:]})  # (its rows may be what were its columns)
    alike = lambda a, b, same_part: 3 * (a[1] == b[1] != "") + 2 * bool(names(a) & names(b)) + 2 * bool((names(a) | places(a)) & (names(b) | places(b))) + same_part  # (a new one may have the number of one that is gone)
    pairs: dict[int, int] = {}
    for _, i, j in sorted((-n, i, j) for i, a in enumerate(read[0]) for j, b in enumerate(read[1]) if (n := alike(a, b, before[i][0] == after[j][0])) > 1):
        if i not in pairs and j not in pairs.values():
            pairs[i] = j
    gone, came = [i for i in range(len(before)) if i not in pairs], [x for j, x in enumerate(after) if j not in pairs.values()]
    added = _charts_added(raw, came, veil) if came and not came[0][0].startswith("ppt/") else []
    if len(added) != len(came) and not came[0][0].startswith("ppt/"):
        return None
    return ([{"at": "图表", **r} for i, j in sorted(pairs.items()) for r in _chart_changed(before[i][1], after[j][1], veil, after[j][0].startswith("xl/"))]
            + [{"at": "图表", "says": f"删掉了{_called(read[0][i], veil)}"} for i in gone] + added), len(pairs), len(gone), len(came)


def _chart_changed(old: bytes, new: bytes, veil: _Veil, in_book: bool) -> list[dict[str, str]]:
    """柱形图「各店」 → 折线图「各店」, and 折线图「各店」里的数改了"""
    try:
        was, now = (office._chart(ET.fromstring(x)) for x in (old, new))
    except office.BROKEN:
        return [{"says": "改了 1 个"}]
    names, out = [_called(x, veil) for x in (was, now)], []
    if names[0] != names[1]:
        out.append({"was": names[0], "now": names[1]})
    if not out and sorted(zip(*was[2])) == sorted(zip(*now[2])) and sorted(was[3]) == sorted(now[3]) and (was.lines, was.second) != (now.lines, now.second):  # the same numbers in another way
        out.append({"says": veil.over(f"{names[1]}的画法改了：{'、'.join(now.lines)}画成折线{'，刻度在右边' * now.second}")})
    elif not out and was[2] == now[2] and was.points != now.points:
        out.append({"says": f"{names[1]}里点的名字{'改' if now.points else '去掉'}了"})
    elif in_book and was[3] != now[3] and not (out and was[4] != now[4]):  # (another kind may want the same cells the other way round)
        out.append({"says": f"{names[1]}画的格子变了"})
    elif not in_book and was[2] != now[2]:
        out.append({"says": f"{names[1]}里的数改了" + veil.over(_numbers_changed(*([[r[0], *(f"{float(x):.10g}" if k and re.fullmatch(r"-?[\d.]+(?:[eE][-+]?\d+)?", x) else x for x in r[1:])] for k, r in enumerate(t)] for t in (was[2], now[2]))))})
    return out or [{"says": "改了 1 个"}]


def _charts_added(raw: bytes, some: list[tuple[str, bytes]], veil: _Veil) -> list[dict[str, str]]:
    """在表「一月」里加了柱形图「各店」, for each of them; nothing when one of them cannot be read."""
    on: dict[str, str] = {}
    try:
        if some[0][0].startswith("word/"):
            return [{"at": "图表", "says": f"加了{_called(office._chart(ET.fromstring(data)), veil)}"} for _, data in some]
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            pack = office._Pack(z)
            sheets = pack.rels(pack.main)
            for s in office._kids(office._kid(pack.xml(pack.main), "sheets"), "sheet"):
                for kind, part in pack.rels(sheets.get(office._get(s, "id"), ("", ""))[1]).values():
                    if kind == "drawing":
                        on |= {t: office._get(s, "name") for k, t in pack.rels(part).values() if k == "chart"}
        return [{"at": "图表", "says": f"在表「{_short(veil.over(on[part]), 30)}」里加了{_called(office._chart(ET.fromstring(data)), veil)}"} for part, data in some]
    except office.BROKEN:
        return []


def _charts_moved(before: bytes, after: bytes, veil: _Veil) -> list[dict[str, str]]:
    """The charts that are as they were, but stand somewhere else: taken away, and drawn again there."""
    from . import office_change  # it needs much that is not needed otherwise
    was, now = ({} for _ in range(2))
    for its, raw in ((was, before), (now, after)):
        for t in office_change.found(raw):
            its.setdefault((t.kind, t.title), []).append(t.where)
    return [{"at": "图表", "says": f"{_called(k, veil)}换了地方：原来在{_short(veil.over(was[k][0]), 40)}，现在在{_short(veil.over(now[k][0]), 40)}"}
            for k in was if len(was[k]) == 1 == len(now.get(k, ())) and was[k] != now[k]]


def _beside(before: bytes, after: bytes, what: dict[str, Any], veil: _Veil) -> dict[str, Any]:
    """Told of the words and cells as well as of charts, pictures and macros."""
    (old, charts), (new, others), says, rows, less = _things(before), _things(after), [], [], []
    for name, (unit, _) in _THINGS.items():
        gone, came, n = (old[name] - new[name]).total(), (new[name] - old[name]).total(), new[name].total()
        told = _of_charts(old[name] - new[name], new[name] - old[name], charts, others, after, veil) if name == "图表" and (gone or came) else None
        other, gone, came = told[1:] if told else (min(gone, came), max(0, gone - came), max(0, came - gone))
        if other:
            says.append(f"{'换' if name == '图片' else '改'}了 {other} {unit}{name}" if unit else f"{name}改了")
        for some, how in ((gone, "少"), (came, "加")):
            if some:
                says.append(f"{how}了 {some} {unit}{name}" if unit else f"{name}没了" if how == "少" else f"有了{name}")
                less += [says[-1]] if how == "少" else []
        if name == "图表" and what["rows"] and any(part.startswith("ppt/") for some in (charts, others) for part, _ in some.values()):
            pass  # its page says it
        elif told:
            rows += told[0]
        elif other or gone or came:
            was = old[name].total()
            rows.append({"at": name, "says": (f"原来{f'有 {was} {unit}' if was else '没有'}，现在{f'有 {n} {unit}' if n else '没有了'}" if was != n else f"{'换' if name == '图片' else '改'}了 {other} {unit}") if unit else says[-1]})
    if not says and not what["rows"] and new["图表"] and (rows := _charts_moved(before, after, veil)):
        says = [f"{len(rows)} 个图表换了地方"]
    if not says:
        return what
    kept = what["rows"][:MOST - len(rows)]
    return {**what, "says": "，".join(([what["says"]] if what["rows"] and what["says"] and what["says"] not in says else []) + says), "rows": rows + kept, "more": what["more"] + len(what["rows"]) - len(kept),
            **({"check": {**what.get("check", {}), "gone": "，".join(less)}} if less else {})}


def _made(says: list[str], rows: list[tuple[dict[str, str], int]], check: dict[str, str] | None = None, nothing: str = "内容没变") -> dict[str, Any]:
    """nothing: what to say when all that is looked at is as it was. (How it looks may be different.)"""
    return {"says": "，".join(says) or nothing, "rows": [{k: v for k, v in r.items() if v or k in ("at", "was", "now")} for r, _ in rows[:MOST]], "more": sum(n or 1 for _, n in rows[MOST:]),
            **({"check": check} if check else {})}


# ---------- from outside ----------

def told(name: str, before: bytes | None, after: bytes | None) -> dict[str, Any]:
    """What became of the file of this name; {} for one that is not looked into, that is new or gone, or too large."""
    return compared(name, before, after)[0]


def compared(name: str, before: bytes | None, after: bytes | None) -> tuple[dict[str, Any], float]:
    """The same, and how much of the two is alike: from 0.5 on the one was made of the other."""
    ext = Path(name).suffix.lower()
    if ext not in SUFFIXES or not before or not after or before == after or max(len(before), len(after)) > LARGEST:
        return {}, 0.0
    try:
        return _told(ext, before, after)
    except (office.Unreadable, native_files.NotText, OverflowError, csv.Error, zipfile.BadZipFile, ET.ParseError) as e:
        log.info("not compared: %s: %s", type(e).__name__, e)
    except Exception:  # what it was changed to is on the disk all the same
        log.exception("comparing two versions of a %s", ext)
    return {}, 0.0


@functools.lru_cache(maxsize=1)  # asked about before it is written, and once more after
def _told(ext: str, before: bytes, after: bytes) -> tuple[dict[str, Any], float]:
    veil = _Veil()
    if ext in LISTS:
        what, share = _of_sheets(_listed(before, ext, veil), _listed(after, ext, veil))
        return veil.off(what), share
    a, b = office.kind(before), office.kind(after)
    if a != b or a not in ("xlsx", "docx", "pptx"):
        return {}, 0.0
    what, share = _of_sheets(_sheets(before, veil), _sheets(after, veil), "格子里的内容没变") if a == "xlsx" else (_of_words if a == "docx" else _of_slides)(before, after, veil)
    return veil.off(_beside(before, after, what, veil)), share


def line(row: dict[str, str]) -> str:
    """B2（房租，金额）：120 → 150"""
    return row["at"] + (f"（{row['of']}）" if row.get("of") else "") + "：" + (row.get("says") or f"{row['was'] or '空'} → {row['now'] or '空'}")


def cut(what: dict[str, Any], most: int, clean: Callable[[str], str] = str) -> dict[str, Any]:
    """A copy with no more rows than that, every word of it through clean."""
    if not what:
        return {}
    return {**what, "says": clean(what["says"]), "rows": [{k: clean(v) for k, v in r.items()} for r in what["rows"][:most]], "more": what["more"] + len(what["rows"][most:]),
            **({"check": {k: clean(v) for k, v in what["check"].items()}} if what.get("check") else {})}


def to_be(what: dict[str, Any]) -> dict[str, Any]:
    """Before it is done: 动 3 格，加 2 行."""
    return {**what, "says": re.sub(r"(?<=[动改加删换少])了(?= \d)", "", what["says"])} if what else {}


def brief(what: dict[str, Any]) -> str:
    """In a few words, to be asked about: B2 从 120 改成 150; 删掉饼图「费用」; or how much it is."""
    rows = [] if what.get("more") else what.get("rows") or []
    charts = [x for r in rows if (x := _of_a_chart(r))]
    if 0 < len(charts) <= 3:  # which ones, and how much else
        rest = re.sub(r"(?:，|^)(?:改|加|少) \d+ 个图表", "", to_be(what).get("says", "")).strip("，") if len(charts) < len(rows) else ""
        if (rest or len(charts) == len(rows)) and len(words := "；".join([rest] * bool(rest) + charts)) <= 100:
            return words
    if len(rows) == 1 and len(words := _heard({**rows[0], "of": ""}).replace("，", " ", 1)) <= 80:
        return words
    return to_be(what).get("says", "")


_A_CHART = rf"(?:(?:(?:百分比)?堆积)?(?:{'|'.join([*office._CHARTS.values(), '条形图'])})＋?)+(?<!＋)"


def _of_a_chart(r: dict[str, str]) -> str:
    """What is to become of a chart, as one would say it: 第 2 页的柱形图换成折线图. "" for a row about something else."""
    at, says, was, now = r["at"], r.get("says") or "", r.get("was") or "", r.get("now") or ""
    if at != "图表" and not re.fullmatch(r"第 \d+ 页", at):
        return ""
    of = "" if at == "图表" else f"{at}的"
    if m := re.fullmatch(rf"删掉了({_A_CHART}(?:「.*」)?|别的图.*)", says, re.S):
        return f"删掉{of}{m[1]}"
    if not of and (m := re.fullmatch(r"(?:(在表「.*」里加|在第 \d+ 页加|加)了|(新开)了(第 \d+ 页，放)了)(.*)", says, re.S)):
        return (m[1] or m[2] + m[3]) + m[4]
    if m := re.fullmatch(rf"({_A_CHART}(?:「.*」)?)(?:(里的数|的画法|里点的名字)(?:改|去掉)了(?:：.*)?|(画的格子)变了)", says, re.S):
        return f"{'去掉' if says.endswith('去掉了') else '改'}{of}{m[1]}{m[2] or m[3]}"
    a, b = (re.fullmatch(rf"({_A_CHART})(?:「(.*)」|，标题：(.*))?", x, re.S) for x in (was, now))
    if says or not a or not b:
        return ""
    title = b[2] or b[3]
    if a[1] != b[1]:
        return f"{of}{was}换成{b[1] if a[2] == title else now}"
    return f"{of}{was}的标题改成「{title}」" if a[2] and title else f"去掉{of}{was}的标题" if a[2] else f"{of}{was}加标题「{title}」"


def text(what: dict[str, Any], most: int = 20) -> str:
    """All of it, for the model and to be read on the screen."""
    if not what:
        return ""
    rows, more = what["rows"][:most], what["more"] + len(what["rows"][most:])
    return what["says"] + ("：\n" + "\n".join(f"- {line(r)}" for r in rows) if rows else "。") + (f"\n…还有 {more} 处没有列出" if more else "")


def _heard(r: dict[str, str]) -> str:
    """A formula is only called one: it is to be read, not heard. A long text is told by how it begins."""
    at = r["at"].replace(":", " 到 ") + (f"，{r['of']}" if r.get("of") else "")
    if r.get("says"):
        says = re.sub(r"(?<![^、：\s])=[^、；]+", "公式", re.sub(r"(?<=了)：=.*$", "", r["says"]))
        return f"{at}，{says.replace(' → ', ' 改成 ').rstrip('。；… ')}"
    was, now = ("公式" if re.match(r"=\S", r[k]) else r[k] if len(r[k]) <= HEARD else r[k][:HEARD].rstrip() + "……" for k in ("was", "now"))
    return f"{at}，公式改了" if was == now == "公式" else f"{at}，从 {was} 改成 {now}" if was and now else f"{at}，填上了 {now}" if now else f"{at}，清空了，原来是 {was}"


def spoken(what: dict[str, Any], most: int = 3) -> str:
    """To be heard: 动了 5 格。B2，房租，金额，从 120 改成 150；……"""
    rows = what["rows"]
    return what["says"] + "。" + ("；".join(map(_heard, rows[:most])) + ("，等等" if len(rows) > most or what["more"] else "") + "。" if rows else "")
