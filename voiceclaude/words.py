"""The words the recognizer gets wrong again and again: names, products, terms. Corrected once, they are right from then on, also
when they are misheard another way that sounds the same (裴听兰, 陪听栏 -> 裴听澜). In ~/.voice-claude/words.json, and only
there: the list goes to no model.

right() puts a recognized sentence right. taught() says what a sentence that the user has corrected teaches. How safe the first
one is, and how much one correction does, was measured: see _BY_SOUND."""
from __future__ import annotations

import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, NamedTuple

from . import files, memory, paths, sounds, text as textmod
from .sounds import GLUE, HAN, SMALL, SURNAMES, is_han

LONGEST, COUNT = 40, 300  # characters of a word; words
_MOST = 4000  # characters of a sentence that are looked at to learn from it
SPOKEN = 8  # so many are read out
# Times in 60 million words of ordinary text. A spelling that stands there more often is a word of its own: it is not taken for
# a misheard one because of its sound (two characters, more), and one correction does not turn it into another everywhere.
# Tried with 81 made-up names and terms in 1296 spoken sentences: after one correction 78 of 100 later mistakes in names were put right,
# 38 in firms, 35 in terms, 19 in English words; 83, 59, 74 and 24 when every question was answered with yes. In 220 000 characters of
# ordinary text nothing was changed because of its sound; of 149 sentences written to provoke it, 21 were (下周接孩子, with 周洁).
_BY_SOUND, _EVERYDAY = (5.0, 10.0), 20.0
_COMMON, _ALONE = 2000.0, 1000.0  # a character so often is a word by itself (买, 卖); two such ones are rather that than a name that is said with other tones
_SAID, _MAY_BE = 1000.0, 30.0  # as often a remembered word counts as said: where it is written as before, and where something only sounds like it
_ALIKE, _ALIKE_HAN, _ALIKE_LETTERS = 0.5, 0.75, 0.88  # sounds.alike: what a correction may be of, in Chinese only; what letters without a meaning may stand for
_SAME_SENTENCE = 0.8  # and a short sentence of which little has stayed
_TOKEN = re.compile(rf"[{HAN}]|[A-Za-z0-9]+(?:[.+#'_-]+[A-Za-z0-9]+)*[+#]*")
_LETTERS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{3,}(?![A-Za-z0-9])")
_IN_ONE = re.compile("[A-Za-z0-9]+")
_NUMBERS = set("零一二两三四五六七八九十百千万亿半几")
_GRAMMAR = [set(g) for g in ("他她它牠祂", "的地得", "在再", "做作", "那哪", "吗嘛么", "以已", "是事", "有又", "到道")]  # a slip of the pen, not a word
_AROUND = 4  # so many characters on either side of a change may belong to the same word
_LOCK = threading.Lock()


class Pair(NamedTuple):
    heard: str  # as the recognizer writes it
    means: str  # as it is written; the same as heard: it is left alone
    doubt: str = ""  # "word": heard is a word of its own (公式), or another one that is remembered; "part": it may be a change of mind


def file() -> Path:
    return paths.HOME_DIR / "words.json"


def load() -> list[dict]:
    """[{"heard", "means", "at"}], the newest first."""
    return [{"heard": str(r["heard"]), "means": str(r["means"]), "at": r.get("at") or 0} for r in files.read_rows(file())
            if str(r.get("heard") or "").strip() and str(r.get("means") or "").strip()]


def said(heard: str, sentence: str) -> bool:
    return _key(heard) in _key(sentence)


def listing(given: dict[str, str]) -> list[dict]:
    """For the settings page: with those of the configuration file ("given") that are not remembered otherwise."""
    rows = load()
    ours = {_key(r["heard"]) for r in rows}
    return rows + [{"heard": h, "means": m, "at": 0, "given": True} for h, m in given.items() if _key(h) not in ours]


def spoken(given: dict[str, str] | None = None) -> str:
    names = list(dict.fromkeys(r["means"] for r in listing(given or {}) if r["heard"] != r["means"]))
    if not names:
        return "还没有记着认错的词。"
    return f"记着 {len(names)} 个词：" + "、".join(names[:SPOKEN]) + ("。" if len(names) <= SPOKEN else "，还有别的，在设置的「认错的词」里。")


def _key(s: str) -> str:
    return "".join(s.split()).lower()


# ---------- a recognized sentence is put right ----------

def right(raw: str, given: dict[str, str] | None = None, learned: bool = True) -> str:
    """given: [replacements] of the configuration file. learned False: only those, for an answer to 可以吗: what is remembered must
    not make a yes of a no."""
    return "".join(new for _, new in _changes(raw, given or {}, learned))


def warm() -> None:
    """Half a second of reading and looking up, before the first sentence needs it."""
    if load():
        right("qwx")


def _changes(raw: str, given: dict[str, str], learned: bool = True) -> list[tuple[str, str]]:
    """The sentence in pieces, each as it was heard and as it is written."""
    rows = load()
    if not raw or not rows and not given:
        return [(raw, raw)]
    if textmod.fixed_phrase(raw) or textmod.is_exit_phrase(raw):  # it is understood as it was heard
        learned = False
    ours = {_key(r["heard"]): r for r in reversed(rows)}
    table = {_key(h): (h, m, False) for h, m in given.items() if h.strip() and _key(h) not in ours}
    if learned:
        table.update({key: (r["heard"], r["means"], True) for key, r in ours.items()})
        for r in rows:  # what is right already stays, and gets its capitals: excel -> Excel
            if len(_key(r["means"])) > 3 or is_han(r["means"]):
                table.setdefault(_key(r["means"]), (r["means"], r["means"], False))
    if not table:
        return [(raw, raw)]
    known = re.compile("|".join(_as_said(h, h == m) for h, m, _ in sorted(table.values(), key=lambda t: -len(t[0]))), re.I)
    by_sound, letters = _sounds(rows) if learned else ({}, [])
    out, i = [], 0
    while i < len(raw):
        m = known.match(raw, i)
        if m:
            _, new, checked = table[_key(m.group())]
            if not (checked and is_han(m.group()) and sounds.torn(raw, i, m.end(), _SAID)):
                out.append((m.group(), new))
                i = m.end()
                continue
        n, new = _heard_as(raw, i, by_sound, letters)
        out.append((raw[i:i + n], new or raw[i:i + n]))
        i += n
    return out


def _as_said(heard: str, whole: bool) -> str:
    """A pattern for it. Letters only as a word: Cloud is not in iCloud, but, unless it has to be the whole word, in cloud3.5. DeepSeek is
    deep seek as well."""
    p = r"\s*".join(map(re.escape, re.sub("(?<=[a-z])(?=[A-Z])", " ", heard).split()))
    return (r"(?<![A-Za-z0-9])" if heard[:1].isascii() and heard[:1].isalnum() else "") + p + \
        ((r"(?![A-Za-z0-9])" if whole or heard[-1:].isdigit() else "(?![A-Za-z])") if heard[-1:].isascii() and heard[-1:].isalnum() else "")


def _sounds(rows: list[dict]) -> tuple[dict[tuple, tuple[str, set[str]]], list[str]]:
    """How the remembered words sound -> how they are written, and their tones; and those in letters. Two that sound the same: neither."""
    by_sound: dict[tuple, tuple[str, set[str]]] = {}
    changed = [r for r in rows if r["heard"] != r["means"]]
    for r in changed:
        for s in {r["heard"], r["means"]}:
            if is_han(s) and 1 < len(s) <= 6 and (key := sounds.syllables(s)):
                means, tones = by_sound.get(key, (r["means"], set()))
                by_sound[key] = means if means == r["means"] else "", tones | {sounds.tones(s)}
    return by_sound, list(dict.fromkeys(r["means"] for r in changed if re.search("[A-Za-z]{3}", r["means"]) and not re.search(f"[{HAN}]", r["means"])))


def _heard_as(raw: str, i: int, by_sound: dict[tuple, tuple[str, set[str]]], letters: list[str]) -> tuple[int, str]:
    """How many characters from here on belong together, and what they stand for by their sound ("" = for nothing remembered)."""
    if by_sound and is_han(raw[i]):
        for n in sorted({len(k) for k in by_sound}, reverse=True):
            s = raw[i:i + n]
            new, tones = by_sound.get(sounds.syllables(s), ("", ())) if len(s) == n and is_han(s) else ("", ())
            if new and sounds.usual(s) < _BY_SOUND[n > 2] and (n > 2 or s[0] in SURNAMES or sounds.tones(s) in tones or min(map(sounds.usual, s)) < _ALONE) \
                    and (s[0] == new[0] or not sounds.leads(s[0])) and not sounds.torn(raw, i, i + n, _MAY_BE):  # (喝|瓶, 是|佳琪)
                return n, new
        return 1, ""
    m = _LETTERS.match(raw, i)
    if m and letters and not sounds.english(m.group()) and not sounds.named(m.group()):  # codeex, kimy: no word at all
        how, new = max((sounds.alike(m.group(), w), w) for w in letters)
        return len(m.group()), new if how >= _ALIKE_LETTERS else ""
    m = _IN_ONE.match(raw, i)
    return (len(m.group()) if m else 1), ""


# ---------- what a corrected sentence teaches ----------

def taught(raw: str, now: str, given: dict[str, str] | None = None) -> list[Pair]:
    """raw: as it was recognized; now: as the user sends it, or has corrected it. Nothing when it has become another sentence, and
    nothing where they only changed their mind: what was misheard sounds alike."""
    lines, out = [x for x in now[:_MOST].split("\n") if x.strip()], []
    for said in raw[:_MOST].split("\n") if lines else []:
        if said.strip():
            how = lambda x: SequenceMatcher(None, said, x, autojunk=False).ratio()
            out += _taught(said, max(lines, key=how) if len(lines) > 1 else lines[0], given or {})
    there = lambda p: p.heard != p.means and p.heard in now.replace(p.means, "")  # 张伟和章伟: there are two of them
    return list(dict.fromkeys(p._replace(doubt="word") if not p.doubt and there(p) else p for p in out))


def still(raw: str, now: str) -> bool:
    """now is that sentence, corrected, and not another one."""
    old, new = ([t.group() for t in _TOKEN.finditer(s[:_MOST])] for s in (raw, now))
    return _still(raw, now, old, new, SequenceMatcher(None, old, new, autojunk=False).get_opcodes())


def _still(raw: str, now: str, old: list[str], new: list[str], ops: list[tuple]) -> bool:
    same = sum(i2 - i1 for tag, i1, i2, _, _ in ops if tag == "equal")
    other = sum(min(i2 - i1, max(j2 - j1, 1)) for tag, i1, i2, j1, j2 in ops if tag != "equal")  # (吉特哈布 -> GitHub is one change)
    return other <= same and (same * 2 >= len(new) or same >= .7 * len(old)) or len(old) <= 6 and sounds.alike(raw, now) >= _SAME_SENTENCE


def _taught(raw: str, now: str, given: dict[str, str]) -> list[Pair]:
    a, b = list(_TOKEN.finditer(raw)), list(_TOKEN.finditer(now))
    old, new = [t.group() for t in a], [t.group() for t in b]
    ops = SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    if memory.SECRET.search(raw) or memory.SECRET.search(now) or not _still(raw, now, old, new, ops):
        return []
    ends, borders = _word_ends(b), set()

    def pair(i1: int, i2: int, j1: int, j2: int) -> tuple[float, Pair]:
        was, meant = old[i1:i2], new[j1:j2]
        i1, i2, j1, j2 = _whole(a, b, borders, i1, i2, j1, j2)
        heard, means = raw[a[i1].start():a[i2 - 1].end()], now[b[j1].start():b[j2 - 1].end()]
        return _alike(heard, means), Pair(heard, means, "part" if _slip(was, meant, heard, means) else "" if _sure(heard, means) else "word")

    # put right by us, and wrongly: it stays as it is heard
    out = [Pair(h, h, "word" if _everyday(h, m) else "") for h, m in _changes(raw, given) if h != m and m not in now and h in now]
    places = _changed(ops, a, b, borders)
    for i1, i2, j1, j2 in places:
        n, m, whole = i2 - i1, j2 - j1, (i1, i2, j1, j2)
        cuts = [j for j in sorted(ends) if j1 < j < j2 and not (b[j - 1].group().isascii() and b[j].group().isascii() and not now[b[j - 1].end():b[j].start()].strip())]
        found = [pair(i1, i2, j1, j2)]
        if n == m and not found[0][0]:  # more than one word: each for itself
            sure = [j for j in cuts if _own(b, new, ends, now, j, j, j2) or _own(b, new, ends, now, j, max(e for e in ends if e < j), j)]
            at = [j1, *sure, j2]
            found = [pair(i1 + x - j1, i1 + y - j1, x, y) for x, y in zip(at, at[1:]) if old[i1 + x - j1:i1 + y - j1] != new[x:y]] if sure else []
        elif n < m:  # it may stand beside something that the user has added
            found += [pair(i1, i2, *here) for j in cuts for here, more in (((j1, j), (j, j2)), ((j, j2), (j1, j))) if _own(b, new, ends, now, j, *more)]
            found = [max(found, key=lambda f: f[0])]
        elif n > m:  # or taken away
            found = [max([*found, pair(i1, i1 + m, j1, j2), pair(i2 - m, i2, j1, j2)], key=lambda f: f[0])]
        some = [p for how, p in found if how]
        if not some and len(places) < 3 and not set(old[i1:i2] + new[j1:j2]) <= GLUE:
            some = [p._replace(doubt="part") for _, p in [pair(*whole)] if _far(p.heard, p.means)]
        if not (len(some) == 1 and _capital(some[0], now, b[j1].start())):
            out += [p for p in some if not refused(p.heard, p.means) and right(p.heard, given) != p.means]
    return out


def _capital(p: Pair, now: str, at: int) -> bool:
    """please, Please: only a capital, and inside of an English sentence, where any word may get one."""
    return p.heard.lower() == p.means.lower() and sounds.english(p.heard) \
        and (re.search(r"[A-Za-z][,;]?\s+$", now[:at]) or re.match(r"\w+[,;]?\s+[A-Za-z]", now[at:])) is not None


def _own(b, new, ends, now, j, x, y) -> bool:
    """Tokens x to y of the corrected sentence, which begin or end at j, are something of their own: not the rest of a name (沈知|微)."""
    if now[b[j - 1].end():b[j].start()].strip():
        return True  # (a comma between them)
    first = "".join(new[x:min(e for e in ends if e > x)]) if x < y else ""
    return first in GLUE if len(first) == 1 else not is_han(first) or sounds.usual(first) >= _EVERYDAY


def _changed(ops: list[tuple], a: list[re.Match], b: list[re.Match], borders: set[int]) -> list[tuple[int, int, int, int]]:
    """What was put in the place of something. Two changes in one word (江一鸣, 姜奕铭) are one; in two names side by side, or on either
    side of a comma, they are two. borders: where in b such a second name begins is added to it."""
    old, new = [t.group() for t in a], [t.group() for t in b]
    out: list[list[int]] = []
    for tag, i1, i2, j1, j2 in ops:
        if tag == "equal":
            continue
        if out and i1 - out[-1][1] == 1 == j1 - out[-1][3] and is_han("".join(old[out[-1][0]:i2] + new[out[-1][2]:j2])) and old[i1 - 1] not in SMALL:
            out[-1][1], out[-1][3] = i2, j2
        else:
            out.append([i1, i2, j1, j2])
    parts = []
    for i1, i2, j1, j2 in out:
        x, y = _gaps(a, i1, i2), _gaps(b, j1, j2)
        if i2 - i1 == j2 - j1:
            x = y = sorted({*x, *y})
        if len(x) == len(y):
            parts += zip([i1, *(i1 + k for k in x)], [*(i1 + k for k in x), i2], [j1, *(j1 + k for k in y)], [*(j1 + k for k in y), j2])
        else:
            parts.append((i1, i2, j1, j2))
    done = []
    while parts:
        i1, i2, j1, j2 = parts.pop(0)
        if k := _apart(old[i1:i2], new[j1:j2]):
            i, j = (i1 + k, j1 + k) if k > 0 else (i2 + k, j2 + k)
            parts[:0] = [(i1, i, j1, j), (i, i2, j, j2)]
            continue
        if i2 - i1 == j2 - j1 > 1 and is_han("".join(new[j1:j2])):
            left, right, x, y = _room(a, b, borders, i1, i2, j1, j2)
            if k := sounds.second("".join(new[x:y]), j1 - x, j2 - x, left, right):
                k += x - j1
                borders.add(j1 + k)
                parts[:0] = [(i1, i1 + k, j1, j1 + k), (i1 + k, i2, j1 + k, j2)]
                continue
        done.append((i1, i2, j1, j2))
    return [p for p in done if p[0] < p[1] and p[2] < p[3] and old[p[0]:p[1]] != new[p[2]:p[3]]]


def _apart(was: list[str], meant: list[str]) -> int:
    """兰克劳德, 澜Claude: how many characters in front belong to a word of their own, beside one in letters; behind it: less than 0."""
    for way in (1, -1):
        k, pairs = 0, list(zip(was[::way], meant[::way]))
        while k < len(pairs) and sounds.near(*pairs[k]):
            k += 1
        if 0 < k < len(pairs) and not is_han(pairs[k][1]):
            return k * way
    return 0


def _gaps(t: list[re.Match], i: int, j: int) -> list[int]:
    """Where in t[i:j] something stands between two tokens: a comma, or a space between Chinese characters."""
    between = lambda k: t[k].string[t[k - 1].end():t[k].start()]
    return [k - i for k in range(i + 1, j) if between(k).strip() or between(k) and is_han(t[k - 1].group() + t[k].group())]


def _word_ends(b: list[re.Match]) -> set[int]:
    """Between which tokens of the corrected sentence words begin and end."""
    ends, run, first = {0, len(b)}, "", 0
    for k, t in enumerate(b + [None]):
        if t is not None and is_han(t.group()) and (not run or b[k - 1].end() == t.start()):
            first, run = first if run else k, run + t.group()
            continue
        n = first
        for w in sounds.cut(run):
            n += len(w)
            ends.add(n)
        ends |= {first, k}
        run = ""
        if t is not None and is_han(t.group()):
            first, run = k, t.group()
        elif t is not None:
            ends.add(k + 1)
    return ends


def _room(a: list[re.Match], b: list[re.Match], borders: set[int], i1: int, i2: int, j1: int, j2: int) -> tuple[int, int, int, int]:
    """How many characters on the left and on the right of a change are the same in both sentences, with nothing between them; and
    from where to where the corrected one goes on without a break."""
    on = lambda j: 0 < j < len(b) and b[j - 1].end() == b[j].start() and is_han(b[j - 1].group() + b[j].group()) and j not in borders
    same = lambda i, j: 0 < i < len(a) and a[i - 1].end() == a[i].start() and on(j)
    left, right, x, y = 0, 0, j1, j2
    while left < _AROUND and same(i1 - left, j1 - left) and a[i1 - left - 1].group() == b[j1 - left - 1].group():
        left += 1
    while right < _AROUND and same(i2 + right, j2 + right) and a[i2 + right].group() == b[j2 + right].group():
        right += 1
    while j1 - x < 2 * _AROUND and on(x):
        x -= 1
    while y - j2 < 2 * _AROUND and on(y):
        y += 1
    return left, right, x, y


def _whole(a: list[re.Match], b: list[re.Match], borders: set[int], i1: int, i2: int, j1: int, j2: int) -> tuple[int, int, int, int]:
    """The change, wider: with what belongs to the same word on either side of it, and was heard rightly."""
    if not is_han("".join(t.group() for t in b[j1:j2])):
        return i1, i2, j1, j2
    left, right, x, y = _room(a, b, borders, i1, i2, j1, j2)
    l, r = sounds.reach("".join(t.group() for t in b[x:y]), j1 - x, j2 - x, left, right)
    return i1 - l, i2 + r, j1 - l, j2 + r


def _slip(was: list[str], meant: list[str], heard: str, means: str) -> bool:
    """One word was put for another that sounds the same (买菜, 卖菜): it may just as well be a change of mind."""
    return len(was) == len(meant) == 1 and is_han(was[0]) and is_han(meant[0]) and min(sounds.usual(was[0]), sounds.usual(meant[0])) >= _COMMON \
        and (sounds.listed(heard) or not sounds.listed(means)) and not {heard[0], means[0]} & SURNAMES \
        and not (means[0] in "老小阿" and {was[0], meant[0]} & SURNAMES)


def _another(heard: str, means: str) -> bool:
    """Another number (V3, V4), or a slip of the pen (的, 得): that is no word that was misheard."""
    if re.search(r"\d", means) and re.findall(r"\d+", heard) != re.findall(r"\d+", means):
        return True
    if re.search(r"\d", heard) and _key(re.sub(r"\d+(?:\.\d+)*", "", heard)) == _key(means):  # iPhone15, iPhone
        return True
    other = [(x, y) for x, y in zip(heard, means) if x != y] if is_han(heard) and is_han(means) and len(heard) == len(means) else []
    return bool(other) and (all(x in _NUMBERS and y in _NUMBERS for x, y in other) or any({x, y} <= g for x, y in other for g in _GRAMMAR))


def _far(heard: str, means: str) -> bool:
    """It does not sound like that, and may have been misheard all the same (reund, Grafana). Not one ordinary word for another (红色, 蓝色);
    Blender is a name."""
    return not _another(heard, means) and all(2 <= len(w) <= 12 and (is_han(w) or not re.search(f"[{HAN}]", w)) for w in (heard, means)) \
        and not (_everyday(heard, means) and _everyday(means, heard) and means == means.lower())


def _alike(heard: str, means: str) -> float:
    """Was this heard wrongly? How much alike the two sound, up to 1; 0: no, the user has changed their mind."""
    if _another(heard, means):
        return 0.0
    if is_han(heard) and is_han(means) and len(heard) == len(means):
        return float(heard != means and all(x == y or sounds.near(x, y) for x, y in zip(heard, means)))
    how = 1.0 if _key(heard) == _key(means) else sounds.alike(heard, means)
    return how if how >= (_ALIKE_HAN if is_han(heard + means) else _ALIKE) and heard != means else 0.0


def _everyday(heard: str, means: str) -> bool:
    """A word of its own as well: 公式, dog, CPU."""
    if is_han(heard):
        return sounds.usual(heard) >= _EVERYDAY
    same = _key(heard) == _key(means)
    if re.search(f"[{HAN}]", heard) or same and len(_key(heard)) > 3:
        return False
    name = lambda w: sounds.named(w) or len(w) > 1 and (w[1:] != w[1:].lower() or not set(w.lower()) & set("aeiou"))
    return all(sounds.english(w) or not same and name(w) for w in re.findall("[A-Za-z]+", heard))


def _sure(heard: str, means: str) -> bool:
    return not _everyday(heard, means) and (_key(heard) == _key(means) or all(_key(r["means"]) != _key(heard) for r in load()))


def plainly_misheard(heard: str, means: str) -> bool:
    """It sounds like that and is no word of its own: nobody has to be asked whether it is always wrong."""
    return _alike(heard, means) > 0 and _sure(heard, means)


# ---------- the list ----------

def refused(heard: str, means: str, was: str | None = None) -> str:
    """Why this cannot be kept ("" = it can). was: see keep."""
    heard, means = " ".join(heard.split()), " ".join(means.split())
    if not heard or not means:
        return "两边都要写。"
    if len(heard) > LONGEST or len(means) > LONGEST:
        return f"一个词最多 {LONGEST} 个字。"
    if len(textmod.bare(heard)) < 2:
        return "听成的至少两个字。"
    if textmod.means_something(heard):
        return f"「{heard}」说出来有别的意思。"
    if memory.SECRET.search(heard + " " + means):
        return "里面有密码或 key，不能记。"
    rows = load()
    if len(rows) >= COUNT and not any(_key(r["heard"]) in (_key(heard), _key(was or heard)) for r in rows):
        return f"最多 {COUNT} 个词，先去掉用不到的。"
    return ""


def keep(heard: str, means: str, was: str | None = None, now: Callable[[], float] = time.time, given: dict[str, str] | None = None,
         before: list[dict] | None = None) -> tuple[bool, str]:
    """From now on heard is written as means. The same twice: it is left as it is heard. was: what the row was for until now; one of the
    configuration file ("given") counts no more then. before: the rows that had to change are put into it (take_back)."""
    heard, means = " ".join(heard.split()), " ".join(means.split())
    with _LOCK:
        why = refused(heard, means, was)
        if why:
            return False, "没有记：" + why
        gone = {_key(heard), _key(was or heard)} | ({_key(means)} if heard != means else set())
        old, new = load(), [{"heard": heard, "means": means, "at": int(now())}]
        if was and _key(was) != _key(heard) and any(_key(h) == _key(was) for h in given or {}):
            new.append({"heard": was, "means": was, "at": int(now())})
        rows = [{**r, "means": means} if _key(r["means"]) == _key(heard) else r for r in old if _key(r["heard"]) not in gone]  # what led there leads on
        if before is not None:
            before += [r for r in old if r not in rows]
        files.write_json(file(), [*new, *rows])
    other = next((r["means"] for r in old if _key(r["heard"]) == _key(heard) and r["means"] not in (heard, means)), "")
    return True, as_kept(heard, means) + (f"，不再写成「{other}」" if other else "")


def take_back(heard: str, means: str, before: list[dict]) -> tuple[bool, str]:
    """What keep() has just done is undone. before: the rows it had to change. Nothing when heard stands for something else by now."""
    with _LOCK:
        now = {_key(r["heard"]): r for r in load()}
        if now.get(_key(heard), {}).get("means") != means:
            return True, ""
        del now[_key(heard)]
        for r in before:
            row = {"heard": str(r.get("heard") or ""), "means": str(r.get("means") or ""), "at": r.get("at") or 0}
            if row["heard"] and row["means"] and now.get(_key(row["heard"]), {}).get("means", means) == means:
                now[_key(row["heard"])] = row
        files.write_json(file(), sorted(now.values(), key=lambda r: -r["at"]))
        there = now.get(_key(heard))
    return True, as_kept(there["heard"], there["means"]) if there else f"「{heard}」不记了"


def as_kept(heard: str, means: str) -> str:
    return f"以后「{heard}」都写成「{means}」" if heard != means else f"以后「{heard}」不改"


def drop(heard: str, given: dict[str, str] | None = None) -> tuple[bool, str]:
    """heard may also be what it is written as: that is how the model reads it. given: what the configuration file says is not in our list
    to be taken out; it is left alone from now on."""
    with _LOCK:
        rows = load()
        file_says = {_key(h): (h, m) for h, m in (given or {}).items()}
        gone = [r for r in rows if _key(r["heard"]) == _key(heard)]
        if gone:
            said = as_kept(*file_says[_key(heard)]) if _key(heard) in file_says else f"「{heard}」不记了"
        elif _key(heard) in file_says:
            rows, said = [{"heard": heard, "means": heard, "at": int(time.time())}, *rows], as_kept(heard, heard)
        else:
            gone = [r for r in rows if _key(r["means"]) == _key(heard)]
            if not gone:
                return False, f"没有记着「{heard}」。"
            said = "、".join(f"「{r['heard']}」" for r in gone) + f"不再写成「{heard}」"
        files.write_json(file(), [r for r in rows if r not in gone])
    return True, said
