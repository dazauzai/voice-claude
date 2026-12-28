"""Pure text helpers: streaming sentence splitting, markdown stripping, exit-phrase detection."""
from __future__ import annotations

import re

CODE_NOTE = "代码在屏幕上。"
TERMINALS = "。！？!?；;\n"
SOFT = "，,、："
SOFT_MIN = 24  # split at a comma only once the sentence is this long (chars)
FIRST_SOFT_MIN = 12  # the first sentence of a reply may be shorter, so speech starts sooner

_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_ADDRESS = re.compile(r"https?://[^\s<>\"'`\\|（）()\[\]【】「」『』“”‘’《》，。；、！？\u4e00-\u9fff]+", re.I)
_ALOUD = re.compile(r"https?://[^\s<>\"'`\\|，。；、！？）】」』”’》]+", re.I)  # to its last letter, also through Chinese ones and brackets
_PLACE = re.compile(r"（[^（）]*\d+(?:\.\d+){3}[^（）]*）")  # （127.0.0.1:7890 上没有程序）
_MARKER = re.compile(r"^\s{0,3}(#{1,6}\s*|[-*+]\s+|\d+[.)]\s+|>\s?)", re.M)
_EMPH = re.compile(r"(?<![\w*_])[*_]{1,3}([^\s*_](?:[^*_\n]*?[^\s*_])?)[*_]{1,3}(?![\w*_])")
_STARS = re.compile(r"\*\*+")
_RULE = re.compile(r"[-=*_]{3,}")
_WS = re.compile(r"\s+")


def clean_for_speech(s: str) -> str:
    s = _LINK.sub(r"\1", s)
    s = _ALOUD.sub("链接", _PLACE.sub("", s))
    s = _MARKER.sub("", s)
    s = _EMPH.sub(r"\1", s)
    s = _STARS.sub("", s).replace("`", "").replace("|", " ")
    s = _RULE.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    # Drop fragments that are only punctuation.
    return s if re.search(r"[\w一-鿿]", s) else ""


_MARK = r"[^\w\s,.!?;:'，。！？；：、…-]"
# "(API)" is another word than "API" to it, GPT-5 would be GPT minus five, and the point in run.bat would end the sentence
_GLUED = re.compile(rf"(?<=[A-Za-z]){_MARK}|{_MARK}(?=[A-Za-z])|_|(?<![A-Za-z])['-](?=[A-Za-z])|(?<=[A-Za-z])['-](?![A-Za-z])"
                    r"|(?<=\w)\.(?=[A-Za-z])")
_ENGLISH = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")
_PARTS = re.compile(r"[A-Z]+(?=s?(?![a-z]))|[A-Z]?[a-z]+")  # DeepSeek: Deep, Seek; PDFs: PDF, s
_SAID = {"kimi": "key me", "json": "jason", "wifi": "wi-fi"}  # by words that are in the list


def in_known_words(text: str, known: set[str]) -> str:
    """For a voice that leaves out the English words it does not know (tts.py): each of them taken apart into words of
    `known`, or into letters. "DeepSeek 的 API" -> "Deep Seek 的 A P I"."""
    def pieces(word: str) -> list[str]:
        best: list[tuple[int, list[str]]] = [(0, [])]
        for end in range(1, len(word) + 1):  # few and long ones; a single letter only where nothing else fits
            best.append(min(((best[s][0] + {1: 5, 2: 4}.get(end - s, 2), best[s][1] + [word[s:end]])
                             for s in range(end) if end - s == 1 or word[s:end] in known), key=lambda b: b[0]))
        return best[-1][1]

    def said(m: re.Match) -> str:
        if m[0].lower() in known:
            return m[0]
        out: list[str] = []
        for part in _PARTS.findall(m[0]):
            low = part.lower()
            if low in _SAID:
                out.append(_SAID[low])
            elif part.isupper() and len(part) < 6 or len(part) < 4 and low not in known:
                out += part
            else:
                out += [part] if low in known else pieces(low)
        return f" {' '.join(out)} "
    return _WS.sub(" ", _ENGLISH.sub(said, _GLUED.sub(" ", text.replace("’", "'")))).strip()


def split_complete(text: str, soft_min: int = SOFT_MIN) -> tuple[list[str], str]:
    """Split off complete sentences; return (sentences, remainder)."""
    out, start = [], 0
    for i, ch in enumerate(text):
        if ch in TERMINALS or (ch in SOFT and i - start >= soft_min):
            out.append(text[start:i + 1])
            start = i + 1
            soft_min = SOFT_MIN
    return [s for s in out if s.strip()], text[start:]


class SentenceSplitter:
    """Feed streamed text deltas, get back speakable sentences. Code blocks are replaced by CODE_NOTE."""

    def __init__(self):
        self.buf = ""
        self.in_code = False
        self.started = False  # has anything been emitted yet?

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            fence = self.buf.find("```")
            if self.in_code:
                if fence < 0:
                    # keep a possible partial fence ("`" or "``") at the end, drop the rest
                    tail = len(self.buf) - len(self.buf.rstrip("`"))
                    self.buf = self.buf[-tail:] if tail else ""
                    break
                self.buf = self.buf[fence + 3:]
                self.in_code = False
                out.append(CODE_NOTE)
                continue
            text = self.buf if fence < 0 else self.buf[:fence]
            sentences, rest = split_complete(text, SOFT_MIN if self.started or out else FIRST_SOFT_MIN)
            out.extend(sentences)
            if fence < 0:
                self.buf = rest
                break
            if rest.strip():
                out.append(rest)
            self.buf = self.buf[fence + 3:]
            self.in_code = True
        cleaned = [c for c in (clean_for_speech(s) for s in out) if c]
        self.started = self.started or bool(cleaned)
        return cleaned

    def flush(self) -> list[str]:
        rest, self.buf = self.buf, ""
        if self.in_code:
            self.in_code = False
            return [CODE_NOTE]
        c = clean_for_speech(rest)
        return [c] if c else []


_PUNCT = re.compile(r"[\s。！？!?，,、.　]+")
_FILLER_CHARS = set("呃嗯啊哦额噢唔呀嘛哎诶欸")


def is_exit_phrase(text: str) -> bool:
    t = _PUNCT.sub("", text)
    return t in {"结束对话", "结束对话吧", "退出对话", "退出对话吧", "结束", "再见"} or t.endswith("结束对话")


# Answers to an approval question. A negation anywhere is a no; a yes needs every word of the answer to be a yes
# word (fillers and particles aside), so "好，跳过" or "OK, forget it" are asked again instead of approved.
_ZH_NO = ("不", "别", "停", "没", "算了", "取消", "等", "先不", "暂停", "慢着", "回头", "再说", "免了", "放弃", "拒绝", "否")
_EN_NO = {"no", "nope", "nah", "not", "never", "dont", "don't", "wait", "stop", "cancel", "later", "hold"}
_ZH_YES_WITH_NO = ("没问题", "没有问题", "没错", "没毛病", "不错")  # yes phrases that contain a negation character
_ZH_YES = ("可以", "好的", "好", "行", "确认", "确定", "同意", "允许", "继续", "当然", "对的", "对", "是的", "是",
           "没问题", "没有问题", "没错", "没毛病", "不错",
           "好嘞", "开始", "就这样", "就这个", "照做", "按你说的",
           "做吧", "执行吧", "切吧", "换吧", "删吧", "开吧", "去吧", "来吧", "装吧", "发吧", "输入吧", "打开吧", "点吧")
_ZH_FILLER = "嗯呃啊哦额吧的了呀呢啦嘛请那"
_ZH_YES_LONGEST_FIRST = sorted(set(_ZH_YES), key=len, reverse=True)  # 好嘞 before 好
_EN_YES = {"ok", "okay", "yes", "yeah", "yep", "yup", "sure", "alright", "fine", "please", "proceed", "go", "ahead",
           "do", "it", "noproblem", "absolutely", "of", "course", "thing", "right", "correct"}
_CLAUSE = re.compile(r"[\s。！？!?，,、.　;；:：…~～]+")


def _yes_words(clause: str) -> int | None:
    """How many yes words the clause is made of (0 = only fillers); None when anything else is in it."""
    if clause.isascii():
        return 1 if clause in _EN_YES else None
    i, n = 0, 0
    while i < len(clause):
        if clause[i] in _ZH_FILLER:
            i += 1
            continue
        word = next((w for w in _ZH_YES_LONGEST_FIRST if clause.startswith(w, i)), None)
        if word is None:
            return None
        i, n = i + len(word), n + 1
    return n


def yes_or_no(text: str) -> bool | None:
    """Classify a spoken answer to an approval question. None = could not tell (it asks again).
    False when any clause negates ("嗯，不行", "不，错了", "Yeah, no", "好，等下"): wrongly refusing costs one more
    question, wrongly approving runs the action. True only when every word is a yes word ("好的", "对，切吧",
    "OK, go ahead"). A question back ("可以吗", "可以？") and anything else ("好，跳过") ask again."""
    raw = text.lower().replace("no problem", "noproblem").replace("not a problem", "noproblem")
    clauses = [c for c in _CLAUSE.split(raw) if c]
    if not clauses:
        return None
    for c in clauses:
        if c.strip(_ZH_FILLER) in _ZH_YES_WITH_NO:
            continue
        if any(w in c for w in _ZH_NO) or c in _EN_NO:
            return False
    if "?" in text or "？" in text or any("吗" in c or c.endswith(("么", "呢")) for c in clauses):
        return None
    counts = [_yes_words(c) for c in clauses]
    if None not in counts and sum(counts) > 0:
        return True
    return None


# A typed answer to a request card is one of these words and nothing else: what you type is a message far more often
# than an answer ("好的" to the line in front, "等它跑完再提交"), so only the card's own words answer it.
_TYPED_YES = {"可以", "同意", "允许", "确定", "确认", "批准", "ok", "okay", "yes"}
_TYPED_NO = {"不行", "不可以", "拒绝", "不同意", "不允许", "no"}


def typed_answer(text: str) -> bool | None:
    """True, False ("不行", or "不行，改成发给张三"), None = not an answer."""
    t = _PUNCT.sub("", text).lower().strip(_ZH_FILLER)
    if t in _TYPED_YES or always(text):
        return True
    first = next((c for c in _CLAUSE.split(text.lower()) if c), "")
    return False if t in _TYPED_NO or first in _TYPED_NO else None


# 以后都允许, said or typed to a card: a yes that also covers the next steps of the kind the card names (allowed.py)
_ALWAYS = re.compile(r"(?:都(?:允许|同意|批准)|(?:以后|后面|今后|接下来|这类|这种|这样|这些)(?:的|就)?(?:都|全都|全部)(?:可以|行|好|不用问)|"
                     r"(?:以后|后面|今后|接下来|这类|这种|这样|这些)(?:的|就|都)*(?:不用|不要|别|不必)(?:再)?(?:问|确认)(?:我)?)(?:了|吧)?$")


_ALWAYS_LEAD = re.compile("(?:那么?|以后|后面|今后|接下来|你|就|反正|像|遇到|碰到|只要是|这|类|种|样|些|个|事情?|操作|步骤|文件|的|时候|时)*")


def _says_always(clause: str, and_nothing_else: bool = False) -> bool:
    """以后发邮件都允许, and not 除了发邮件以后都允许."""
    if not (m := _ALWAYS.search(clause)):
        return False
    lead = clause[:m.start()]
    if and_nothing_else:
        return bool(_ALWAYS_LEAD.fullmatch(lead)) or _yes_words(lead) is not None
    return not re.search("[不别没除但]|[以之]外|只有|如果|要是|的话", lead)


def always(text: str) -> bool:
    """可以，以后都不用问 / 这类都允许: every other word of it must be a yes."""
    clauses = [c for c in _CLAUSE.split(text.lower()) if c]
    said = [c for c in clauses if _says_always(c)]
    return bool(said) and "?" not in text and "？" not in text and all(c in said or _yes_words(c) is not None for c in clauses)


# 先出方案 (plan.py): what your words do to it. Each clause is looked at by itself, without the small words before it.
_PLAN_LEAD = re.compile(r"^(?:那|好的|好|行|可以|没问题|你|请|麻烦|现在|等一下|等等|停|但是?|不过|还是|要不|能不能|能|可不可以|我(?:是|都|跟你)?说(?:了|过)?|[嗯呃啊])+")
_HANDS_OFF = re.compile(r"(?:先(?:别|不要|不用|不)(?:急着|着急)?|(?:别|不要)(?:急着|着急))动手(?![机表脚指套臂术])")
_SOMEBODY = re.compile(r"[让叫](?!你)|[跟说]|通知|告诉|转告|提醒|要求|他|她|你们|对方|客户|师傅|施工|队|大家")  # it is they who are to keep their hands off
_PLAN_NAMES = r"(?:出来|给我看|给我|我看看?|看看|再说|吧)*(?:好吗|行吗|可以吗|好不好|行不行|吗)?"
_PLAN_FIRST = re.compile(r"别动手了?|先(?:别|不要)乱?(?:[动改弄做删搞移搬]|整理|处理|执行)(?:了|吧)?|先?别(?:急着|着急)(?:[动改弄做删搞]|整理|处理)|"
                         r"(?:等|要)?我(?:同意|点头|确认|看过|说可以)(?:了|以后)?你?再(?:动手|动|做|改)|"
                         r"(?:动手|[做改弄])(?:之前|以前|前)先(?:给我|让我)看看?(?:你的)?(?:方案|计划)|先看看?(?:方案|计划)再(?:动手|[做改弄])|"
                         rf"就?先(?:给我?(?:看看?)?|帮我)?[出拿列]?一?[个份下]?你?的?方案{_PLAN_NAMES}|"
                         rf"就?先(?:给我|帮我)?(?:[出列]一?[个份下]?|一?[个份])计划{_PLAN_NAMES}")
_BY_IT = r"就?(?:按照|按|照着|照)"
_PLAN_GO = re.compile(r"就(?:这么|这样)[做办来弄干](?:吧|了)?|就?直接(?:动手|[做干弄改])(?:吧|就行|了)?|动手[吧了]|"
                      rf"{_BY_IT}(?:这个|你的|你这个|上面的|刚才的)?方案(?:[做办来弄走]|执行)(?:吧|就行|就好)?|{_BY_IT}你说的[做办来弄]吧?|"
                      r"(?:不用|不要|别|不必)[再先]*[出给写]?方案了吧?")
_PLAN_GO_ALONE = re.compile(r"开始(?:动手|[做干弄改])?(?:吧|了)?|[做干弄搞]吧|我?同意(?:这个|你的)?(?:方案)?|"  # with a task behind it, it begins that
                            rf"{_BY_IT}(?:这个|你的|你这个|上面的)[做办来弄](?:吧|就行|就好)?")
_PLAN_DROP = re.compile(r"(?:算了|不做了|不弄了|不搞了|不用做了|不用弄了|不整理了|取消|放弃)吧?")
_THANKS = re.compile(r"(?:太|多|非常)?(?:谢谢|多谢|感谢|辛苦|麻烦)(?:你|您|啦|了)*$")
_QUOTED = re.compile("“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|\"[^\"\n]*\"")
_ITEM = re.compile(r"\s*(?:[-*•·]|\d+[.、)）])")


def _plan_clauses(text: str) -> list[str]:
    return [c for c in (_PLAN_LEAD.sub("", _THANKS.sub("", x)) for x in _CLAUSE.split(text)) if c]


def _said_itself(text: str) -> tuple[list[list[str]], bool]:
    """(the clauses of each line, whether that is all of it), without what is only quoted: what stands behind a colon (标题改成：开始),
    the line or the list below one, what is in quotation marks, the attachments."""
    out, whole, below = [], True, ""
    for line in _QUOTED.sub("“”", text.lower().strip()).splitlines():
        if below and (below == "next" or _ITEM.match(line)):
            below, whole = "list", False
            continue
        before, colon, after = re.match("([^:：]*)([:：]?)(.*)", line).groups()
        out.append(_plan_clauses(before))
        below, whole = "next" if colon and not after.strip() else "", whole and not colon
    return out, whole and len(out) == 1


def plan_words(text: str) -> str:
    """"first": nothing is to be changed yet (先别动手，给我个方案); "go": act (就这么做, 直接做吧); "drop": leave it (算了 or 停 and
    nothing else); "" = none of them for sure. When in doubt it is not a go: that costs one more click."""
    if fixed_phrase(text) == "stop":
        return "drop"
    lines, whole = _said_itself(text)
    for c in (c for line in lines for c in line):
        hands_off = _HANDS_OFF.search(c)
        if hands_off and not _SOMEBODY.search(c[:hands_off.start()]) or _PLAN_FIRST.fullmatch(c):
            return "first"
    said = lines[0] if lines else []
    if not said or re.search("[?？吗]", text.strip().splitlines()[0]):
        return ""
    if whole and all(_PLAN_DROP.fullmatch(c) for c in said):
        return "drop"
    said = [c for c in said if not re.fullmatch("不用改了|不改了|算了", c)]
    return "go" if said and (_PLAN_GO.fullmatch(said[0]) or whole and all(_PLAN_GO.fullmatch(c) or _PLAN_GO_ALONE.fullmatch(c) for c in said)) else ""


_PLAN_YES = re.compile(r"(?:我)?(?:看起来|看上去|感觉|觉得|看)?(?:这个|这样|你的|你这个|这)?(?:方案|计划)?(?:都|也|就|还|挺|很|是)*"
                       r"(?:可以|行|好|不错|没问题|没有问题|没意见|没毛病|同意|批准|通过|对|ok)(?:的|了|吧|啊|呀)*|"
                       r"(?:去|来)?(?:[做弄干搞整来]|执行)吧|执行|开干吧?|动手|走起|安排(?:上|吧)?|就(?:这样|这么)(?:定)?(?:了|吧)*|"
                       rf"[就都]?(?:[动移搬挪分放]|整理|移动|收拾)吧|{_BY_IT}(?:这个|清单|方案|计划)(?:吧|了)?|"
                       rf"{_BY_IT}?你(?:的意思|说的)(?:[做办来弄])?(?:吧|就行|就好)?|(?:都)?听你的|你(?:看着办|定)(?:吧|就行|就好)?")
_PLAN_WAIT = re.compile(r"先?稍?等(?:一下|一等|等|会儿?|下|片刻)?[啊哈]?|先?[等让容]?我先?再?(?:[看想瞧]{1,2}|[看想瞧]一?[下眼想看])[啊吧]?|"
                        r"知道了|看到了|收到|明白了?|了解了?")
_JUST_A_SOUND = re.compile("[哦噢喔嗯呃啊哈]+")
_PLAN_LEAVE = re.compile(r"(?:先)?(?:算了|不[做弄搞]了|不用[做弄搞]?了|不用|不整理了|取消|放弃|放着|放一放|放一边)吧?|(?:回头|以后|改天|下次|等会儿?|过会儿?|晚点)再(?:说|弄|做)吧?")


def plan_answer(text: str, late: bool = False) -> str:
    """What the answer to a plan (…这样做吗？) comes to. "go" and "drop" as above, but a plain yes is one too, and 不用了 a no. "instead":
    given up for something else (算了，帮我写个通知). "wait": nothing to pass on yet, the card stays (等一下，我看看). "" = what to change,
    or a question. late: said long after it was read out, when 对对对 may be meant for somebody else."""
    word = plan_words(text)
    if word:
        return "" if word == "first" else word
    if re.search("[?？吗]", text):
        return ""
    kinds = []
    for c in (_THANKS.sub("", x) for x in _CLAUSE.split(text.lower())):
        core = _PLAN_LEAD.sub("", c)
        if c and not _JUST_A_SOUND.fullmatch(c):
            kinds.append("wait" if _PLAN_WAIT.fullmatch(c) else "drop" if _PLAN_LEAVE.fullmatch(core) else
                         "go" if _yes_words(c) or any(p.fullmatch(x) for p in (_PLAN_YES, _PLAN_GO, _PLAN_GO_ALONE) for x in (c, core)) else "")
    if "" in kinds:
        return "instead" if kinds[0] == "drop" else ""
    if not kinds or "wait" in kinds:
        return "wait"
    if "drop" in kinds:
        return "drop"
    return "wait" if late and typed_answer(text) is None else "go"


_THESE = "(?:(?:它们?|他们|这些|那些|这几个|这个|这)(?:文件|东西)?|东西)"
_OF_NO_USE = r"(?:它们|这些|反正|都|也|是|早就?|已经|我)*(?:不(?:要|需要)(?:它们|这些)?了|(?:没用|没有用|用不[着到上]|过期)(?:的|了)*|垃圾)"
_SEEN = r"我?(?:都|刚|已经)*(?:看|确认|检查)(?:过|完|好)?了|没有?(?:什么)?要留的|不用留了?|(?:一个)?都?不留了?|不用看了?|(?:别|不用)再?问了|别废话|放心|对?就是?这些"
_DELETE_YES = re.compile(
    rf"(?!你(?:都|全部?|全都)*删了$|你(?:真的?|是)*(?:确[定认]|要|同意)|.*了啊$)(?:{_OF_NO_USE}|{_SEEN})?"  # 你删了, 你确定删除 and 都删了啊 may well be asked, or said in alarm
    rf"(?:(?:好的?|行|嗯|对|是的?|那|就|这么|这样|先|都|全|全部|统统|通通|一起|一块儿?|可以|我?(?:确认|确定|同意|要)|没错|直接|帮忙|帮我|给我|你|麻烦你?|请|赶紧|赶快|快点?|马上|"
    rf"立刻|放心|大胆|继续|[按照](?:这个|清单|这个清单|你说的)|把?{_THESE})*"
    r"(?:(?:删|扔|丢|清理?|清空|移)(?:除|掉|光|干净)*|(?:处理|干)掉|(?:放|移|扔|丢|删)(?:进|到)?(?:回收站|进去))"
    rf"(?:了|吧|的|一下|{_THESE}|就行|就好|可以|啊|呗|啦|哈)*)+")
_LIST_YES = re.compile("(?:(?:这个|这样|这些|全|全部|全都|都|我|那|就|看|是)*(?:可以|行|好|同意|确认|确定|允许|没(?:有|什么|啥)?问题)(?:的|了|吧|啊|呀|嘞|勒|咧|滴|哒)*)+|[成妥](?:吧|了|啊)?|准了|得嘞")
_NO_YES = re.compile("(?:对|是|好|行|开始)了|还好|(?:[对是](?:的|啊|呀)*|没错|不错|没问题|确定|打开|去|开|点|发|切|换|装|输入)吧")  # 对了，… / 是吧


def _to_a_list(clause: str, deletes: bool) -> str:
    """What one clause of the answer to a list is: "yes", "why" (what may stand beside a yes), "hm" (no yes for sure), "wait", "drop",
    "sound", or "": something else."""
    if len(clause) > 30:
        return ""
    core = _PLAN_LEAD.sub("", clause)
    if _JUST_A_SOUND.fullmatch(clause):
        return "sound"
    if _NO_YES.fullmatch(clause) or deletes and core == "放吧":  # 放着吧?
        return "hm"
    if deletes and _DELETE_YES.fullmatch(clause):
        return "yes"
    if re.fullmatch(_SEEN, clause) or deletes and re.fullmatch(_OF_NO_USE, clause):
        return "why"
    if _PLAN_WAIT.fullmatch(clause):
        return "wait"
    if _PLAN_LEAVE.fullmatch(core):
        return "drop"
    return "yes" * bool(_says_always(clause, True) or _yes_words(clause) or deletes and clause in ("delete", "remove", "them", "all")
                        or any(p.fullmatch(x) for p in (_LIST_YES, _PLAN_YES, _PLAN_GO, _PLAN_GO_ALONE) for x in (clause, core)))


def list_answer(text: str, late: bool = False, deletes: bool = False) -> bool | str | None:
    """What the answer to a list of files to be moved or deleted (…，可以吗？) comes to: True; False, and what beyond_no() leaves of it is for
    whoever made the list (PDF 不要动 / 按年份分就行); "wait": the card stays (等一下，我看看); None: cannot tell. deletes: 都删了吧 is a yes.
    A yes is one when nothing else is said: 就这么做，但是合同不要删 is a change of the list. late: as with a plan; then 可以 and its like only."""
    kinds = {_to_a_list(c, deletes) for c in (_THANKS.sub("", x) for x in _CLAUSE.split(text.lower())) if c} - {"sound"}
    if not kinds & {"", "drop"} and not re.search("[?？吗]", text):
        if "wait" in kinds or not kinds:
            return "wait"
        if "yes" in kinds:
            return not late or typed_answer(text) is True and not always(text) or "wait"  # 这些都行 may be about the dishes
        return "wait" if late else None
    return False if kinds == {"drop"} or beyond_no(text) or yes_or_no(text) is False else None


_GO_BACK = re.compile("(?:好的?|行|嗯|对|是的?|那|就|都|全|全部|先|可以|要|帮我|给我|麻烦|把?(?:它们?|这些|那些|东西|文件))*(?:放回(?:去|来|原处|原位)?|拿回(?:来|去)?|改回(?:去|来)?|恢复(?:原样)?|还原)(?:了|吧|的|一下|就行|就好|啊|呗)*")


def goes_back(text: str) -> str:
    """The answer to 要把 a.txt 放回原处吗？ in which 放回去吧 is a yes: 可以."""
    parts = [c for c in _CLAUSE.split(text) if c]
    return text if re.search("[?？吗]", text) or not any(map(_GO_BACK.fullmatch, parts)) else "，".join("可以" if _GO_BACK.fullmatch(c) else c for c in parts)


_ONLY_NO = re.compile("|".join(sorted({*_ZH_NO, "不行", "不可以", "不要", "不用", "不同意", "不允许", "不能", "先别", "别做", "先不要", "停下", "等一下", "等下",
                                       "不对", "谢谢", *_ZH_YES}, key=len, reverse=True)) + rf"|\b(?:{'|'.join(_EN_NO)})\b|[{_ZH_FILLER}先]")


def beyond_no(text: str) -> str:
    """What a refusal says besides no ("不行，改成发给张三"): all of it, for whoever asked. "" when it is only a no."""
    return text.strip() if len(_ONLY_NO.sub("", _CLAUSE.sub(" ", text.lower())).replace(" ", "")) > 1 else ""


_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_NUMBER = r"\d{1,2}|[一二两三四五六七八九]"
_PICKS = re.compile(rf"^(?:我|就|要|选择|选|用|那|还是|嗯|呃|吧|第|个|号|项|种|条|方案|和|跟|与|加|的|了|可以|好|行|\d|[一二两三四五六七八九])+$")  # (nothing in two ways, 选项 as 选 and 项 or 12 as 1 and 2: a long row of them took minutes)


def choice(text: str, options: list[str], many: bool = False) -> list[int]:
    """Which of the options (counted from 0) an answer means: 第二个, 选 2, 一和三, 前两个, 都要, 最后一个, or an option in its own
    words. [] = none of them for sure: it is an answer in words of its own."""
    t = _PUNCT.sub("", re.sub(r"(?<=\d)[\s,，、.]+(?=\d)", "和", text)).lower()
    names = [_PUNCT.sub("", re.split(r"[：:（(]", o, maxsplit=1)[0]).lower() or _PUNCT.sub("", o).lower() for o in options]
    whole = [i for i, n in enumerate(names) if n == t.strip(_ZH_FILLER) or n == t]
    if whole:
        return whole[:1]
    if many and re.fullmatch(r"(?:我)?(?:都|全|全都|全部)(?:都)?(?:要|选|选上|可以|行)?(?:了|吧)?", t):
        return list(range(len(options)))
    if re.fullmatch(r"(?:我)?(?:就|要|选|用)*最后(?:一|那)?(?:个|项|种|条)?(?:吧)?", t):
        return [len(options) - 1]
    first = re.fullmatch(rf"(?:我)?(?:就|要|选|用)*前({_NUMBER})(?:个|项|种|条)(?:吧)?", t)
    if first and many:
        n = _DIGITS.get(first.group(1)) or int(first.group(1))
        return list(range(n)) if 0 < n <= len(options) else []
    if _PICKS.match(t) and (re.search(_NUMBER, t)):
        found = list(dict.fromkeys(_DIGITS.get(n) or int(n) for n in re.findall(_NUMBER, re.sub(r"[一两](?=个(?!人)|种|条|项)(?<!第[一两])", "", t) or t)))
        return [n - 1 for n in found] if found and all(0 < n <= len(options) for n in found) and (many or len(found) == 1) else []
    said = [i for i, n in enumerate(names) if len(n) > 1 and n in t]
    said = [i for i in said if not any(i != j and names[i] in names[j] for j in said)]  # 红 within 深红
    short = len(t) <= 2 * max((len(names[i]) for i in said), default=0) + 6 * max(1, len(said))
    return said if said and short and (many or len(said) == 1) and not re.search(r"[不别]", t) else []


def _tuned(way: str) -> tuple[str, ...]:
    """思考调深一点, 把思考再调深一点, 思考调得深一些, ... (not 思考深一点: 你思考深一点 may be about this one answer)"""
    return tuple(f"{a}思考{b}{way}{c}" for a in ("", "把") for b in ("调", "再调", "调得", "调得再") for c in ("", "一点", "点", "一些"))


# Fixed phrases the front end acts on itself (no Claude call): spoken text -> key.
_FIXED = [
    ("back_to_manager", ("回到总机", "返回总机", "切回总机", "回到manager", "切回manager", "回总机")),
    ("scratch", ("接杂项", "接到杂项", "去杂项", "杂项线")),
    ("background_status", ("后台怎么样了", "后台怎么样", "后台进度", "后台情况", "后台做完了吗")),
    ("delivery", ("交付单", "看交付单", "看看交付单", "看一下交付单", "念交付单", "念一下交付单", "念一念交付单", "做了哪些文件", "做出了哪些文件", "做好了哪些文件",
                  "动了哪些文件")),
    ("changes", tuple(f"{all_}{did}{n}{what}" for all_ in ("", "一共", "总共", "都", "刚才") for did in ("改了", "动了") for n in ("哪几", "哪些", "几", "多少")
                      for what in ("格", "个格", "格子", "个格子", "段", "个字", "字", "页"))),  # of tables, Word files, slides
    ("progress", ("做到哪了", "做到哪儿了", "做到哪里了", "做到哪", "做到哪一步了", "做到第几步了", "到哪了", "到哪一步了", "进度怎么样", "进度怎么样了",
                  "什么进度", "什么进度了", "进度", "进度如何", "进展怎么样", "进展怎么样了", "进展如何", "还剩几步", "还有几步", "还剩多少", "做得怎么样了",
                  "做完了吗", "做完了没", "做完没", "弄完了吗", "弄完了没", "做好了吗", "做好了没", "弄好了吗", "弄好了没", "好了吗", "好了没", "快好了吗",
                  "完成了吗", "完成了没", "搞定了吗", "还要多久", "还要多长时间", "还得多久", "还有多久", "还需要多久", "在干什么", "在干什么呢", "在干嘛",
                  "在干嘛呢", "在干", "在做什么", "在做什么呢", "卡住了吗")),  # only while it works
    # both handled by the front end, while there is something to stop: the work, and only the voice
    ("stop", ("停", "停停", "停停停", "停下", "停下来", "停一下", "停一停", "停了吧", "停手", "停止", "暂停", "暂停一下", "打住", "别做了", "别弄了",
              "别跑了", "别干了", "不做了", "不弄了", "不要做了", "不要再做了", "别再做了", "不用做了", "不用再做了", "不用弄了", "stop",
              *(f"{no}{do}" for no in ("别", "先别", "不", "先不", "不要", "不用", "别再", "不要再", "不用再") for do in ("转了", "转文字了", "转写了", "转录了")),
              *(f"{no}{do}" for no in ("停止", "取消", "停掉") for do in ("转文字", "转写", "转录")))),
    ("hush", ("别说了", "不要说了", "别念了", "不要念了", "不用念了", "不念了", "别读了", "不要读了", "不用读了", "闭嘴", "安静", "安静点", "安静一点")),
    ("background_mode", ("进入后台模式", "后台模式", "切到后台", "放到后台")),
    ("shutdown_daemon", ("关掉后台服务", "关闭后台服务", "停掉后台服务")),
    ("cancel_queue", ("撤销排队", "取消排队", "排队的别发", "排队的别发了", "排队的都别发了", "排队的不要了", "刚才的别发了",
                      "刚说的别发", "刚说的别发了")),
    ("new_chat", ("新对话", "新的对话", "新建对话", "开新对话", "开个新对话", "开一个新对话", "开一个新的对话", "开始新对话", "新开一个对话",
                  "另开一个对话", "另起一个对话", "换个新对话")),
    ("rollback_files", ("改回文件", "把文件改回去", "把文件改回来", "文件改回去", "文件改回来", "撤销文件改动", "撤回文件改动", "撤掉文件改动")),
    # (not 放回去 alone: that may be about anything; the model has a tool for it)
    ("put_back_files", ("放回原处", "文件放回原处", "把文件放回原处", "把文件都放回原处", "都放回原处", "全部放回原处", "放回原来的地方", "把文件放回原来的地方", "把文件放回去", "文件放回去",
                        "把文件都放回去", "把文件放回来", "把文件移回去", "把文件移回来", "把文件挪回去", "把文件挪回来", "把文件搬回去", "把文件搬回来", "把文件名改回去", "把文件名改回来",
                        "文件名改回去", "撤销移动文件", "撤回移动文件", "撤销整理文件")),
    # (not 把删掉的拿回来: that may be about a paragraph)
    ("bring_back_files", ("把删掉的文件拿回来", "把删的文件拿回来", "把刚删的文件拿回来", "把刚才删的文件拿回来", "把刚删掉的文件拿回来", "把刚才删掉的文件拿回来", "删掉的文件拿回来",
                          "把删掉的文件找回来", "把删掉的文件都拿回来", "恢复删掉的文件", "恢复删除的文件", "恢复刚删的文件", "恢复刚才删的文件", "把删掉的文件恢复", "撤销删除文件", "撤回删除文件",
                          "从回收站拿回来", "把文件从回收站拿回来")),
    # (not 恢复对话: that may be about going on talking)
    ("restore_chat", (*(words.format(what + "对话") for what in ("删掉的", "删除的", "删的", "刚删的", "刚删掉的", "刚才删的", "刚才删掉的")
                        for words in ("把{}找回来", "把{}拿回来", "把{}恢复", "把{}恢复一下", "{}找回来", "找回{}", "恢复{}")), "撤销删除对话", "撤回删除对话", "对话删错了", "刚才的对话删错了")),
    ("read_aloud_off", ("关掉朗读", "关闭朗读", "关朗读", "把朗读关掉", "把朗读关了", "朗读关掉", "不要朗读", "不用朗读", "别朗读了", "不用念出来",
                        "不要念出来")),
    ("read_aloud_on", ("打开朗读", "开启朗读", "开朗读", "把朗读打开", "朗读打开", "恢复朗读")),
    # (what else is said of it goes to the model, which has a tool for it)
    ("think_deeper", _tuned("深")),
    ("think_less", _tuned("浅")),
    ("think_deep", ("打开深度思考", "开启深度思考", "开深度思考", "用深度思考", "深度思考打开", "把深度思考打开", "深度思考模式", "打开深度思考模式", "进入深度思考模式")),
    ("think_on", ("打开思考", "开启思考", "思考打开", "把思考打开")),
    ("think_off", ("关掉深度思考", "关闭深度思考", "关深度思考", "不用深度思考", "不要深度思考", "别深度思考了", "深度思考关掉", "把深度思考关掉", "把深度思考关了",
                   "关掉思考", "关闭思考", "思考关掉", "把思考关掉", "把思考关了")),
    ("notify_off", ("关掉通知", "关闭通知", "关通知", "把通知关掉", "把通知关了", "通知关掉", "别弹通知", "别弹通知了", "不要弹通知", "不要弹通知了")),
    ("notify_on", ("打开通知", "开启通知", "开通知", "把通知打开", "通知打开", "恢复通知")),
    ("live_text_on", ("边说边出字", "打开边说边出字", "开启边说边出字", "开边说边出字", "把边说边出字打开", "边说边出字打开", "恢复边说边出字")),
    ("live_text_off", ("关掉边说边出字", "关闭边说边出字", "关边说边出字", "把边说边出字关掉", "把边说边出字关了", "边说边出字关掉", "边说边出字关了", "不要边说边出字", "不要边说边出字了",
                       "不用边说边出字", "别边说边出字", "别边说边出字了")),
    # (not 别让电脑睡着 alone: that may be meant for the whole night, work or not; the model has a tool, and the words for it)
    ("keep_awake_on", ("干活时别让电脑睡着", "干活时不要让电脑睡着", "干活的时候别让电脑睡着", "干活的时候不要让电脑睡着", "干活时电脑别睡着", "干活时别睡眠", "做事时别让电脑睡着",
                       "打开防睡眠", "开启防睡眠", "把防睡眠打开", "防睡眠打开")),
    ("keep_awake_off", ("让电脑照常睡眠", "让电脑照常睡", "干活时让电脑照常睡", "干活时让电脑照常睡眠", "关掉防睡眠", "关闭防睡眠", "把防睡眠关掉",
                        "把防睡眠关了", "防睡眠关掉")),
    ("ask_again", ("再问一遍", "再问一次", "再问我一遍", "刚才问什么", "刚才问我什么", "刚才问了什么", "什么在等我", "什么在等我回答", "有什么要我回答",
                   "有什么要我回答的", "有没有要我回答的")),
    ("forget_allowed", ("以后还是问我", "以后还是要问我", "以后都问我", "以后都要问我", "以后每次都问我", "以后先问我", "还是每次都问我", "每次都问我",
                        "取消都允许", "收回都允许", "关掉都允许", "别自动允许了", "不要自动允许了", "别自动同意了", "不要自动同意了")),
    ("rewind_last", ("撤回上一句", "撤回上一句话", "撤回一句", "退回上一句", "回到上一句")),
    ("usage_status", ("用量怎么样", "用量怎么样了", "用量", "查一下用量", "看一下用量", "token用了多少", "用了多少token",
                      "还剩多少额度", "额度还剩多少", "额度怎么样", "额度怎么样了", "还剩多少token")),
    # (not 一共花了多少钱, 还剩多少钱, 余额多少: just as often about the user's own; the model has a tool for the rest)
    ("money", ("花了多少钱", "花多少钱了", "花了多少钱了", "今天花了多少钱", "余额还有多少", "余额还剩多少", "还剩多少余额", "还有多少余额", "查一下余额",
               "看一下余额", "余额够不够", "余额还够吗")),
    ("network", ("查一下网络", "查下网络", "查查网络", "检查网络", "检查一下网络", "检查下网络", "看一下网络", "看看网络", "测一下网络", "网络通不通", "网通不通",
                 "网络正常吗", "网络有没有问题", "网络是不是断了", "是不是断网了", "是不是没网了")),
    ("memories", ("你记得我什么", "记得我什么", "都记得我什么", "你记住了什么", "记住了什么", "都记住了什么", "你记着什么", "记着什么", "都记着什么",
                  "你记了我什么", "记了我什么", "都记了我什么", "都记了什么", "看看记忆", "看一下记忆", "看看你的记忆", "你有什么记忆", "有什么记忆")),
    ("tasks", ("定时任务", "有哪些定时任务", "有什么定时任务", "定时任务有哪些", "看一下定时任务", "看看定时任务", "我的定时任务")),
    # (not 装了哪些工具: that is asked of the model, about what it has just installed)
    ("own", ("有哪些自己加的工具", "有哪些自己加的技能", "有哪些自己加的技能和工具", "自己加的工具有哪些", "自己加的技能有哪些", "自己加的技能和工具有哪些",
             "我加了哪些技能", "我加了哪些工具", "我装了哪些技能", "我装了哪些工具", "我加的技能", "我加的工具", "我装的技能", "我装的工具", "自己加的技能", "自己加的工具", "自己加的技能和工具",
             "看看我加的技能", "看看我加的工具", "看看我装的技能", "看看我装的工具", "看看自己加的工具", "看看自己加的技能")),
    ("words", ("有哪些认错的词", "有什么认错的词", "认错的词有哪些", "认错的词", "看看认错的词", "看一下认错的词")),
    ("shortcuts", ("有哪些常用语", "有什么常用语", "常用语有哪些", "常用语", "我的常用语", "看看常用语", "看一下常用语")),
    ("export_chat", ("导出这个对话", "导出对话", "把这个对话导出来", "把这个对话导出", "把对话导出来", "导出这段对话", "把这段对话导出来", "这个对话导出来",
                     "把这个对话存成文件", "把这个对话存成word", "把这个对话存下来", "把这段对话存下来", "保存这个对话", "导出聊天记录", "把聊天记录导出来",
                     "导出这个聊天", "把这个聊天导出来", "对话导出")),
    ("transparent_on", ("打开通透模式", "开启通透模式", "进入通透模式")),
    ("transparent_off", ("关闭通透模式", "关掉通透模式", "退出通透模式")),
    ("open_access", ("打开接入页", "打开接入", "接入设置", "打开登录页", "打开ai服务商", "打开服务商", "ai服务商")),  # handled by the front end itself
    ("open_board", ("打开白板", "白板", "开白板", "看白板", "打开画板", "白板过来", "白板到前面", "白板拉到前面", "白板放前面",
                    "白板放到前面", "白板最前面", "白板到最前面", "白板置顶", "把白板拉过来", "把白板拉到前面", "把白板放前面",
                    "把白板放到前面", "把白板置顶", "白板呢", "白板在哪", "白板在哪儿")),  # handled by the front end itself
    ("undo_update", ("退回上一版", "退回上一个版本", "退回更新", "撤销更新", "撤回更新", "回退更新", "更新退回去", "退回到更新前",
                     "回到上一版", "回到上一个版本", "恢复到上一版", "恢复上一版")),  # handled by the front end itself
    ("attach_clipboard", ("看我剪贴板", "看看我剪贴板", "看我的剪贴板", "看看我的剪贴板", "附上剪贴板", "把剪贴板发给它", "把剪贴板发过去",
                          "剪贴板发给它", "剪贴板发过去", "把刚复制的发给它", "把刚复制的发过去", "刚复制的发给它", "附上刚复制的",
                          "把复制的发给它", "把我复制的发给它", "发我剪贴板")),  # handled by the front end itself
    ("end_by_phrase", ("说完了模式", "切到说完了模式", "切换到说完了模式", "换到说完了模式", "打开说完了模式", "开启说完了模式",
                       "进入说完了模式", "用说完了模式", "开说完了模式", "等我说完了再发", "等我说说完了再发", "我说完了再发")),
    ("end_by_pause", ("停顿模式", "切到停顿模式", "切换到停顿模式", "换到停顿模式", "切回停顿模式", "回到停顿模式",
                      "关掉说完了模式", "关闭说完了模式", "退出说完了模式", "不用说完了模式", "取消说完了模式")),
]

# In 说完了模式 (end_by = "phrase") a pause does not send what you said: only a closing clause does, said on its own
# at the end ("……，说完了", "好了，发吧"). The clause itself is not sent.
_CLOSERS = {"说完了", "我说完了", "说完", "好了", "好了说完了", "就这样", "就这些", "就这样吧", "就这些吧", "发吧", "发出去吧",
            "发过去吧", "发给它吧", "发出去", "发过去", "完毕", "over", "结束", "说完了发吧", "好了发吧", "ok说完了"}


def closing(text: str) -> tuple[str, bool]:
    """(the text without its closing clause, whether it had one). The closer must be the last clause of its own:
    "改好了" is not one (it is inside a clause), "把这个改一下，好了" is."""
    clauses = [c for c in _CLAUSE.split(text) if c.strip()]
    if not clauses:
        return text, False
    last = _CLAUSE.sub("", clauses[-1]).lower().strip("嗯呃啊哦额呀啦嘛哎唉诶欸噢唔 ")  # not 吧: 发吧
    if last not in _CLOSERS:
        return text, False
    rest = text[: text.rfind(clauses[-1])].rstrip("，,、：:；; 嗯呃啊哦额呀啦嘛哎唉诶欸噢唔")  # "……，呃，说完了"
    return rest, True


# A fixed phrase is the whole utterance, after at most a few lead-ins and fillers ("好，回到总机", "能不能先关掉通透模式？",
# "哎呀，说错了，撤回上一句"). Anything else goes to Claude: a phrase inside a sentence ("托盘菜单里加个选项，可以关掉后台服务"),
# turned around ("别…", "不需要…"), put off ("等它跑完再…"), or asked about ("要不要…", "是不是…了").
# None of the lead-ins can negate, delay or question what follows.
_LEAD_INS = sorted({"不对", "说错了", "我说错了", "刚才说错了", "刚刚说错了", "错了", "算了", "哎呀", "不好意思", "对不起",
                    "帮我", "给我", "麻烦你", "麻烦", "能不能", "可不可以", "可以", "要不", "不如", "请你", "你", "我要", "我想",
                    "好的", "好了", "好嘞", "好", "行了", "行", "对了", "对", "不错", "没事了", "没事", "没问题", "可以了",
                    "谢谢", "知道了", "明白了", "那就", "那个", "就", "现在", "先", "马上", "赶紧", "赶快", "快点", "快",
                    "ok", "okay"}, key=len, reverse=True)
_LEAD_FILLER = "嗯呃啊哦额吧呀啦嘛请那哎唉诶欸噢唔"  # not 了 ("关掉后台服务了" says it is done) and not 呢 / 吗 (questions)
# Said as a clause of their own ("停！关掉通透模式", "等一下，撤回上一句"), these only add urgency to the phrases whose
# effect is to stop or take back something; before any other phrase they could mean "not yet".
_STOP_WORDS = ("等等", "等一下", "等下", "等会儿", "等会", "等", "停", "停下", "停一下", "不行", "不行了", "不是", "不用了", "不要",
               "不", "别")
_STOPPING = {"transparent_off", "cancel_queue", "rewind_last", "forget_allowed"}


def _is_stop(clause: str) -> bool:
    """A clause made of one stop word, said once or over again: 停 / 停停停 / 不行不行 / 等等等等."""
    c = _without_lead_ins(clause)
    return any(c and len(c) % len(w) == 0 and c == w * (len(c) // len(w)) for w in _STOP_WORDS)


def _without_lead_ins(t: str) -> str:
    while True:
        w = next((w for w in _LEAD_INS if t.startswith(w)), None)  # before the fillers: 那就 / 那个 start with 那
        if w is not None:
            t = t[len(w):]
        elif t and t[0] in _LEAD_FILLER:
            t = t[1:]
        else:
            end = t.rstrip(_LEAD_FILLER)
            return end + "额" if end.endswith("余") and t[len(end):len(end) + 1] == "额" else end  # 余额 is no 额……


def fixed_phrase(text: str) -> str | None:
    """Key of the fixed phrase the text is, give or take lead-ins and fillers, else None."""
    t = _CLAUSE.sub("", text).lower()
    if not t:
        return None
    core = _without_lead_ins(t)
    clauses = [c for c in _CLAUSE.split(text.lower()) if c]
    while len(clauses) > 1 and (not _without_lead_ins(clauses[0]) or _is_stop(clauses[0])):  # "哎呀，停停停，…"
        clauses = clauses[1:]
    after_stop = _without_lead_ins("".join(clauses))
    for key, phrases in _FIXED:
        if t in phrases or core in phrases or (key in _STOPPING and after_stop in phrases):
            return None if key.startswith(("keep_awake", "live_text")) and text.rstrip().endswith(("?", "？")) else key  # asked, not told
    return "got_it" if acknowledges(text) == "知道了" else None  # (the window's: only for what a 定时任务 has said, voice_tasks.py)


# 「转成文字」, said with a recording: the program does it, no model is needed (transcripts.py). What asks for anything more than that is for the model, which has a
# tool for it. The first list: words that say nothing else beside it (路音, 专程: 录音, 转成, as they are misheard). No row of characters can be read as these words in
# two ways: with 这里 beside 这 and 里, a long sentence of them would take for ever.
_BESIDE = (r"能|可以|把|将|从|给|请|再|先|都|也|还有|和|跟|全|整|所有|完整|一起|统统|直接|就是?|现在|帮忙?|麻烦|[我他它]们?|你|[这那]些?|里面?|刚才?|上面|下面|拖进来|附上|发|录|其?中|几|每|"
           r"[一二两三四五六七八九十\d个段条份部场节次]|[录路陆][音应因]|大[陆路]音|视频|音频|语音|录像|影片|附件|文件|东西|声音|的|[嗯呃啊额哦]")
_TALK = r"会议|开会|[周例晨早]会|访谈|采访|讲座|培训|上课|课堂|课程?|通话|电话|微信|手机|[今昨前]天|[上下]午|早上|晚上|内容|对话|谈话|说|讲|话"  # nor these, when the recording is there
_TEXT = "(?:文字儿?|文本|文稿|逐字稿|字|txt)(?:版|稿|文件|文档)?"
_ONCE = "(?:一[遍次下]|下)?"
_MADE = rf"(?:转换?|转化|识别|提取|转写|转录){_ONCE}[成为出]?(?:来)?{_ONCE}{_TEXT}|专程{_TEXT}"
_HEARD = "转写|转录|听写"
_END = r"(?P<once>一[遍次])?(?:一下|下|出来|下来)?(?:发?给我)?(?:吧|啊|呀|哈|嗯|就行|就好|就可以|可以|好的?|行|辛苦|[吗嘛么])*(?:谢谢|多谢)?[你您啦了]*"
_OF_SOUND = re.compile(rf"(?:{_BESIDE}|{_TALK})*(?P<again>重新?)?(?:{_MADE}|(?:变|翻|弄|写|导|听写?|读|做|生){_ONCE}[成为出]{_ONCE}[个份]?{_TEXT}|出[个份]?(?:文字稿|逐字稿)|转(?:一[遍次下]|下)?(?:(?=吧)|$)|"
                       rf"(?:{_HEARD}|识别|转(?=一下)){_ONCE}(?:{_BESIDE}|{_TALK})*){_END}")
_OF_IT = re.compile(rf"(?:{_BESIDE})*(?P<again>重新?)?(?:{_MADE}|{_HEARD}){_END}")
_ONCE_MORE = re.compile(r"(?:重新?再?(?:转换?|识别|转写|转录|听写)|再(?:转换?|识别|转写|转录|听写)(?=一[遍次]))(?:一[遍次下])?(?:[成出]?文字)?(?:一[遍次下])?(?:吧|啊|呀)*")
_ON_WITH_IT = re.compile(r"(?:继续|接着|往下|接下去)+(?:再?(?:转写|转录|识别|听写|[转传]换?|做|弄|来|干|听)(?:[成出]?文字)?(?:下去|完)?)?(?:吧|啊|呀|了)*")


def _bare(said: str) -> str:
    return _without_lead_ins(_CLAUSE.sub("", said).lower())


def wants_text(said: str, alone: bool = False) -> str:
    """"new": a recording is to be made into text, and nothing else is asked for; "again": although that was done before. Else "". alone: no recording
    comes with these words: 写成文稿 is not about one then. (Said twice, or on two lines, it is the same wish.)"""
    def one(part: str) -> str:
        if not (t := _bare(part)) or len(t) > 60:
            return ""
        if _ONCE_MORE.fullmatch(t):
            return "again"
        m = (_OF_IT if alone else _OF_SOUND).fullmatch(t)
        return "" if m is None else "again" if m["again"] or m["once"] else "new"
    each = {one(line) or "+".join({one(c) for c in _CLAUSE.split(line) if _bare(c)}) for line in said.split("\n") if line.strip()}
    return found if len(each) == 1 and (found := each.pop()) in ("new", "again") else ""


def goes_on(said: str) -> bool:
    """继续 / 接着转, and nothing else."""
    return bool(_ON_WITH_IT.fullmatch(_bare(said)))


# 「存成 Word」, when the minutes of a meeting have been shown: the program does that by itself as well (minutes.py). Where to, under which name, what else: for the model.
_THIS = r"能不能|可不可以|能|可以|把|将|请|再|先|就|现在|直接|帮忙?|麻烦|给?我们?|你|它|[这那](?:[个份]|一份)?|刚才|上面|内容|结果|的|[嗯呃啊额哦]"
_MINUTES = r"(?:今天|这次|这场|刚才)?的?(?:会议|开会)?的?[纪记]要(?:的?内容)?"
_WORD = r"(?:一?[个份])?(?:(?:word|docx?)的?(?:文档|文件|格式|版本?)?|(?<=[成为])文档|(?<=[成为][个份])文档|(?<=[成为]一[个份])文档)"  # (整理文档 is something else)
_TO_WORD = re.compile(rf"(?:{_THIS})*(?P<minutes>{_MINUTES})?(?:{_THIS})*(?:(?:保存|另存|存|导出|导|输出|转换?|生成|做|弄|写|整理)(?:一[下份个])?[成为到出]?|要|来){_WORD}{_END}(?<!(?<!谢)了)")


def wants_word(said: str) -> str:
    """"minutes": the 会议纪要 are to be a Word file, and nothing else is asked for; "it": what is to be one is not named. Else ""."""
    m = _TO_WORD.fullmatch(t) if len(t := _bare(said)) <= 40 else None
    return "" if m is None else "minutes" if m["minutes"] else "it"


# What one says to a reminder: 知道了, with the small words around it (哦，知道了，谢谢), or only those (好的，谢谢).
_ACKNOWLEDGED = re.compile(rf"(?:(?P<got>(?:我|都|已经|早就?)*(?:知道|晓得|收到|看到|听到|明白|了解|记住|记得)[了啦咯]*)|"
                           rf"(?P<fine>好[的了嘞吧]*|行[了吧]*|ok(?:ay)?|没问题|(?:谢谢|多谢|感谢)(?:[你您啦了哈]|提醒)*)|[{_LEAD_FILLER}])+")


def acknowledges(text: str) -> str:
    """"知道了" when the words are that and nothing else, "好的" when they are only as much as that, else ""."""
    m = _ACKNOWLEDGED.fullmatch(_CLAUSE.sub("", text).lower())
    return "" if m is None else "知道了" if m["got"] else "好的" if m["fine"] else ""


# Said before a name the user has given to what they ask for again and again (shortcuts.py): 帮我做一下周报
_DO = re.compile(r"(?:再|开始|去|来)?(?:(?:做|写|跑|来|弄|搞|出|执行|用)(?:个|一个|下|一下|一份|一遍|一次)?)?")


def bare(text: str) -> str:
    """Without spaces and marks, in small letters."""
    return re.sub(r"[\W_]+", "", text).lower()


_ASKED = re.compile(r"？|\?(?![\w=&%/-])")  # (not the ? of an address)
_OPTION = re.compile(r"\s*(?:[-*•·|]|[(（]?[0-9a-z一二三四五六七八九十]{1,2}[.、)）:：])\s*\S", re.I)


def asks(words: str) -> bool:
    """Does an answer end by asking the user something? The question may be followed by its options, or by one short remark
    ("要盖掉吗？（回「可以」我就盖）")."""
    after = 0
    for line in reversed([x for x in words.splitlines() if x.strip()]):
        asked = [m.end() for m in _ASKED.finditer(line)][-1:]
        if asked or not _OPTION.match(line):
            after += len(bare(line[asked[0]:] if asked else line))
        if asked or after > 14:
            return after <= 14
    return False


def link(url: str) -> str:
    """One spelling for one address: a.cn/b for https://www.A.cn/b/#c."""
    host, sep, rest = re.sub(r"^https?://(?:www\.)?", "", url.split("#")[0].rstrip(".,;:!?*_~/"), flags=re.I).partition("/")
    return host.lower() + sep + rest


def links(words: str) -> set[str]:
    return {link(m) for m in _ADDRESS.findall(words)}


def says(text: str, name: str) -> bool:
    """The whole of it is this name, after at most a few lead-ins and a word for doing it ("好，帮我做一下周报吧")."""
    said, name = bare(text), bare(name)
    return any(name and t.endswith(name) and _DO.fullmatch(_without_lead_ins(t[:-len(name)])) for t in (said, said.rstrip(_LEAD_FILLER)))


def means_something(text: str) -> bool:
    """Said alone, it already does something: a fixed phrase, an answer to a question, the end of what you say."""
    return bool(fixed_phrase(text) or is_exit_phrase(text) or yes_or_no(text) or typed_answer(text) is not None or _is_stop(text) or closing(text)[1]
                or is_filler(text))


def is_filler(text: str) -> bool:
    """True for noise or thinking sounds ('呃', '嗯嗯', '.') that should not be sent to Claude."""
    t = _PUNCT.sub("", text)
    return not re.search(r"[\w一-鿿]", t) or (len(t) <= 3 and set(t) <= _FILLER_CHARS)
