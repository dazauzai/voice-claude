"""Numbers that the recogniser writes wrongly. SenseVoice writes the digits itself, and now and then 七万四 comes out as 7000, 7400 or 7万4, 二十万零八千 as 2008000
and 两千一个月 as 2100个月. The same model asked for words only has them right. So a sentence with digits in it is heard once more, as words (asr.py), and where
the two do not say the same number the words count. All the rest stays as it was written first: the signs, the other words, the numbers that agree."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from itertools import combinations, pairwise
from math import comb, prod

_ONES = {**{c: i for i, c in enumerate("零一二三四五六七八九")}, "〇": 0, "两": 2, "幺": 1}
_SMALL, _BIG = {"十": 10, "百": 100, "千": 1000}, {"万": 10**4, "亿": 10**8}
_NUMERALS = "".join((*_ONES, *_SMALL, *_BIG))
_PER_CENT = re.compile(f"百分之((?:(?!百分之)[{_NUMERALS}])+(?:点[{_NUMERALS}]+)?)")
_POINT = re.compile(r"(?<=\d)\.(?=\d)")
_GROUP = re.compile(f"[0-9%{_NUMERALS}]+")
_WRITTEN = re.compile(r"(\d+)([十百千]?[万亿]|万亿|[百千])?")  # the way in which the recogniser writes a number: 350, 35万
_MUDDLE = re.compile(r"[零〇一二两三四五六七八九幺十]\d|\d[零〇一二两三四五六七八九幺]|[百千万亿]\d")  # 十2, 90一0, 7万4; not the 20万千 of 20万千瓦
_ABOUT = re.compile("[一二两三四五六七八九]{2}")  # 七八百, 十五六
_LOOSE = re.compile("(.*[百千万亿][一二三四五六七八九]?)([一二三四五六七八九])")  # its last digit has no unit: 七万四, 两千一, 三千五一
_COUNTED = set("个位晚平年月天次张件斤公瓶盒箱套台本米吨小节课人份只条双把间桌顿场趟股亩辆部集期杯碗包袋串颗粒支枝根头匹棵株门科首篇页字行列组队班周季秒户家手")
_ONE = _COUNTED | set("起共定样直些旦般下点半")  # 一 goes with what follows: 两千一个月, 三万一直没动
_SOME = _COUNTED - {"年"} | set("岁成倍块元毛分楼号层点")  # 三四个 is not 34, but 九八年 is 98
_WHICH = set("月号日楼层")  # a digit may go with it: 预付一万五号打款


def value(words: str) -> int | None:
    """七万四 → 74000, 二十万零八千 → 208000. None: not one number (七八百, 一万二两万六, 万一)."""
    whole = low = 0  # what 万 and 亿 have closed; what has been read since
    digit, unit, below, after_zero = None, 1, 10**4, False  # a digit that waits for its unit; the unit before it; units have to go down; 零 stands before it
    for c in words:
        if c in _ONES:
            if digit is not None:
                return None
            digit, after_zero = _ONES[c] or None, after_zero or not _ONES[c]
        elif c in _SMALL:
            if digit is None and c == "十" and (unit == 100 or not whole + low):  # 十二, 一百十五
                digit = 1
            if digit is None or _SMALL[c] >= below:
                return None
            unit = below = _SMALL[c]
            low, digit, after_zero = low + digit * unit, None, False
        elif c in _BIG:
            if digit is not None and unit > 10 and not after_zero or digit is None and after_zero:  # 一百二万
                return None
            part = low + (digit or 0)
            if not part + whole or whole % 10**8 and c == "万" or whole >= 10**8 and c == "亿":
                return None
            whole = (whole + part) * 10**8 if c == "亿" else whole + part * 10**4
            low, digit, unit, below, after_zero = 0, None, _BIG[c], 10**4, False
        else:
            return None
    if digit is not None:  # the loose end: 七万四, 三千二, 一百二
        low += digit * (1 if after_zero else max(unit // 10, 1))
    elif after_zero:
        return None
    return whole + low or None


def _digits(words: str) -> str:
    """一二零六 → 1206; "" when it is not read digit by digit."""
    return "".join(str(_ONES[c]) for c in words) if all(c in _ONES and c != "两" for c in words) else ""


def _written(words: str) -> str:
    """The way the recogniser writes it: 三十五万 → 35万, 一亿两千万 → 1亿2000万, 七万四 → 74000, 一亿八 → 1.8亿."""
    n = value(words)
    if words.endswith("万亿"):
        return f"{n // 10**12}万亿"
    if words.endswith("亿"):
        return f"{n // 10**8}亿"
    if words.endswith("万"):
        return (f"{n // 10**8}亿" if n >= 10**8 else "") + f"{n % 10**8 // 10**4}万"
    return f"{n / 10**8:g}亿" if words[-2:-1] == "亿" else str(n)


def _says(written: str) -> int | None:
    """The number in the way in which the recogniser writes it. None: a muddle (7万4, 90一0, 十2), or in two parts (1亿2000万)."""
    m = _WRITTEN.fullmatch(written)
    return prod({**_SMALL, **_BIG}[c] for c in m[2] or "") * int(m[1]) if m else None


def _agree(written: str, words: str) -> bool:
    if not re.search(r"\d", written):
        return written == words
    return written == _digits(words) if _digits(words) else (n := value(words)) is not None and _says(written) == n


def _apart(words: str, written: list[str]) -> list[str]:
    """Numbers one after the other, 一万二两万六, that have signs between them, or other ways to write them, in what was written. []: it is not clear where
    they end."""
    if len(written) == 1:
        return [words]
    if comb(len(words) - 1, len(written) - 1) > 3000:
        return []
    ways = []
    for cuts in combinations(range(1, len(words)), len(written) - 1):
        parts = [words[i:j] for i, j in zip((0, *cuts), (*cuts, len(words)))]
        if all(_digits(p.rstrip("%")) or value(p.rstrip("%")) if re.search(r"\d", w) else p == w for w, p in zip(written, parts)):
            ways.append((sum(_agree(w.rstrip("%"), p.rstrip("%")) for w, p in zip(written, parts)), parts))
    ways.sort(key=lambda w: -w[0])
    return ways[0][1] if ways and (len(ways) == 1 or ways[0][0] > ways[1][0]) else []


def _follow(written: str, words: str) -> bool:
    """9500二 beside 九千五二: two numbers, one after the other, both right. Not 20一二 beside 二十一二: 二十 goes on."""
    tokens = re.findall(r"\d+(?:[十百千]?[万亿]|[百千])?|\D", written)
    parts = _apart(words, tokens) if len(tokens) > 1 and tokens == sorted(tokens, key=str.isalpha) else []  # (七800: a muddle)
    return bool(parts) and all(map(_agree, tokens, parts)) and all(value(p + q[0]) is None for p, q in pairwise(parts))


def _better(written: str, words: str, before: str = "", after: str = "") -> str:
    """What to write instead; the same when there is nothing to put right. before, after: the characters on both sides of it."""
    if (lead := re.match("[百千万亿]+", written)) and words.startswith(lead[0]):  # 量亿1000万, for 两亿一千万
        return lead[0] + _better(written[lead.end():], words[lead.end():], "", after)
    if written[-1:] == words[-1:] == "千" and after and after in "克瓦米卡" and value(words) is None:  # 三百千克
        return _better(written[:-1], words[:-1], before) + "千"
    loose = _LOOSE.fullmatch(words)
    head = loose[1] if loose and value(loose[1]) else ""
    if before == "块" and re.fullmatch("[一二三四五六七八九]一", words) and after in _COUNTED:  # 三块五一斤
        return _digits(words[0]) + "一"
    if re.fullmatch("[一二三四五六七八九]{2}", words) and after in _SOME and before != ".":
        return words
    if head and loose[2] == "一" and after in _ONE:
        if (n := _says(written)) and n in (value(words + "十"), value(head + "十一")):
            return words  # 810张 for 八百一张: it may have been 八百一十, said quickly
        return _better(written.removesuffix("一"), head) + "一"
    if not words or _agree(written, words):
        return written
    if d := _digits(words):
        return d
    if words[-1] == "亿" and words[-2:-1] in _SMALL.keys() | _BIG.keys() and ("亿" not in written or _says(written) is None):
        words = words[:-1] + "一"  # 2000 for 两千亿: it was 两千一
    n = value(words)
    if head and after in _WHICH:
        return _written(head) + loose[2] if n is None else f"{_written(head)}{_ONES[loose[2]]}" if head[-1] in _BIG else words  # 9500二楼, 1万5号
    if n and n < 100 and 0 < (small := _says(written) or 0) < 100 and (small >= n or not set(written) <= set(str(n))):
        return written  # 11 for 十: the small ones are only written too short (1 for 十), so this one was heard less well the second time
    if n is not None:
        return _written(words)
    return words if not _follow(written, words) and (_ABOUT.search(words) or _MUDDLE.search(written)) else written


def _others(text: str) -> list[int]:
    """Where the letters and characters stand that belong to no number."""
    return [i for i, c in enumerate(text) if c.isalnum() and not c.isdecimal() and c not in _NUMERALS]


def right(written: str, spoken: str) -> str:
    """`written` with the numbers put right that the same sentence in words only, `spoken`, has otherwise. A number is only looked at where the words on both
    sides of it are the same in the two, or as many of others in their place (欠, 倩)."""
    if not re.search("块[一二三四五六七八九]块", spoken):  # 1块5块 for 一块五
        written = re.sub(r"(\d块\d)块", r"\1", written)
    a, b = _POINT.sub("点", written), re.sub("(?<=[十百千万])亿(?=[十百千])", "一", _PER_CENT.sub(r" \1%", spoken))  # (四千亿百: 亿 and 一 sound alike)
    ia, ib = [-1, *_others(a), len(a)], [-1, *_others(b), len(b)]
    ta, tb = (["<", *(s[i].lower() for i in at[1:-1]), ">"] for s, at in ((a, ia), (b, ib)))
    where = {j + n: i + n for how, i, i2, j, j2 in SequenceMatcher(None, ta, tb, autojunk=False).get_opcodes() if i2 - i == j2 - j for n in range(i2 - i)
             if how == "equal" or not {ta[i + n], tb[j + n]} & set("点块元毛角分")}  # 36.45元 for 三十六块四毛五
    out, done = [], 0
    for k in range(len(ib) - 1):
        words, j = _GROUP.findall(b[ib[k] + 1:ib[k + 1]]), where.get(k)
        if not words or j is None or where.get(k + 1) != j + 1:
            continue
        groups = list(_GROUP.finditer(written, ia[j] + 1, ia[j + 1]))
        if not any(re.search(r"\d", m[0]) for m in groups) or re.search(r"\.\d+.$", written[:groups[0].start()]):  # 1.7米8, for 一米七八
            continue
        first = "".join(words[:-1]) if len(groups) == 1 and "%" in words[-1] else ""  # 便一百分之八, for 便宜百分之八: this 一 is no part of the number
        for m, w in zip(groups, _apart("".join(words)[len(first):], [m[0] for m in groups])):
            it = m[0].removeprefix(first).rstrip("%") if m[0].startswith(first) else ""  # (18% for 一百分之八)
            out += written[done:m.start()], first, _better(it, w.rstrip("%"), written[:m.start()][-1:], written[m.end():m.end() + 1])
            out.append("%" * ("%" in (m[0][-1], w[-1])))
            done = m.end()
    return "".join(out) + written[done:]
