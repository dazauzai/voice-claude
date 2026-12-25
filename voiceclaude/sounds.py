"""How words sound, and where in a sentence they begin and end. It is all in the lists that come with the local voice (Kokoro's
folder): a Chinese dictionary with how often each word is used, how unknown names are made, how each character and each
English word is said. They are read when first asked for, in half a second. Without them (there() is False) nothing here
knows a word, and what builds on it (words.py) goes by the letters alone."""
from __future__ import annotations

import logging
import math
import re
import threading

from . import config

log = logging.getLogger(__name__)

HAN = "\u3400-\u9fff"
_RUN = re.compile(f"[{HAN}]*")
GLUE = set("的了是在我你他她它们这那有和与或就都也还又把被给让对向从到为以于不没很太更最来去说要会能可着过得地吗呢吧啊请问用做作叫")
SMALL = GLUE | set("一二三四五六七八九十上下里外中")
_BETWEEN = set("的了和与或在是就都也还又把被给让对向从到不没很吗呢吧啊请")  # never inside a name
SURNAMES = set("王李张刘陈杨黄赵吴周徐孙朱胡郭何林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范廖石贾韦傅邹孟"
               "熊秦邱江尹薛闫段雷侯龙史陶黎贺顾龚郝邵毛钱严覃武戴莫孔汤裴祁温章乔冉欧阎齐付")
_ALSO = set("方高马夏白康柳施洪牛樊葛邢岳俞柯庄倪骆翟聂鲁颜焦苗耿鲍甘童毕凌辛祝霍殷舒阮蓝梅盛褚戚詹靳艾桂厉宫涂谷")  # surnames too, and words of their own
# what stands right before a name, and right after one, more often than the dictionary says; and what it says of these is of no use: they end names
_BEFORE = set("找问约查催见等帮陪替听学换关装搜删选记贴签读讲存寄订退画拍刷搬扔修洗拆停跑调夸骂撤惹哄训辞抓救背喊聊念翻译算排盯批评测连招顺再先")
_AFTER = set("组群部店楼款版页表图号稿课姐哥总工好早晚多少真个次些每此您第两发开查管加")
_ENDS = set("越达飞若之如凡超爱")
_TITLE = re.compile("老师|律师|医生|大夫|护士|同学|师傅|院长|处长|局长|科长|部长|校长|厂长|行长|所长|队长|组长|店长|班长|总经理|经理|主任|主管|教授|博士|总监|总裁|"
                    "董事长|秘书|会计|助理|顾问|工程师|设计师|导演|编辑|记者|警官|法官|书记|主席|教练|师兄|师姐|学长|学姐|先生|女士|小姐|阿姨|叔叔|伯伯|[总工姐哥导董局处队]")
# in use today, and hardly known to the dictionary, whose texts are older: at least so frequent
_NOW, _NEW = 3000, """微信 微博 抖音 淘宝 天猫 京东 支付宝 拼多多 小红书 知乎 快手 美团 滴滴 盒马 高德 谷歌 必应 腾讯 百度网盘 飞书 钉钉 语雀 剪映 千问 比亚迪 蔚来
官网 网红 主播 网课 直播间 短视频 弹幕 粉丝 点赞 热搜 带货 种草 打赏 公众号 小程序 朋友圈 二维码 验证码 扫码 群聊 私聊 群主 群里 群发 红包 转账 充值 续费 订阅 会员
下单 包邮 拼单 秒杀 优惠券 退款 退货 售后 客服 外卖 快递 网购 网约车 顺风车 共享单车 打车 充电宝 充电桩 充电器 电动车 新能源 动车 民宿 自驾 奶茶 预制菜 口罩 考公 查重
房贷 车贷 首付 网签 个税 社保 报税 开票 对账 差旅 考勤 打卡 入职 工位 工单 待办 周会 例会 晨会 早会 周报 月报 复盘 对齐 赋能 闭环 抓手 迭代 灰度 埋点 上架 下架 限流
截图 截屏 录屏 投屏 锁屏 黑屏 蓝屏 白屏 花屏 闪退 卡死 卡顿 死机 宕机 掉线 断网 重启 重连 重试 报错 弹窗 置顶 拖拽 双击 单击 右键 左键 加粗 粘贴 剪贴板 快捷键 另存为 重命名
文件夹 压缩包 安装包 回收站 卸载 客户端 浏览器 路由器 局域网 内网 外网 公网 网盘 本机 虚拟机 显卡 显存 网卡 声卡 主板 摄像头 麦克风 触控板 数据线 蓝牙 邮箱 收件人 发件人 抄送 草稿箱
昵称 用户名 账号 帐号 登出 页眉 页脚 页码 行距 批注 水印 单元格 工作表 透视表 幻灯片 柱状图 折线图 散点图 饼图 热图 标准差 前端 后端 全栈 运维 命令行 线程 进程 主键 外键 字段 索引 断点
回滚 重构 压测 异步 镜像 插件 开源 闭源 大模型 智能体 提示词 知识库 微调 机器学习 深度学习 神经网络 人工智能 语音识别 语音助手 语音合成 转写 字幕 剪辑 配音 产品经理 项目经理 程序员"""
# and names in letters that are in no English dictionary
_NAMES = set("""github gitlab gitee npm pnpm yarn webpack vite vue nodejs javascript typescript golang mysql sqlite postgres postgresql mongodb redis nginx kafka docker kubernetes
numpy scipy pytorch tensorflow keras cuda opencv ffmpeg jupyter vscode pycharm vim ubuntu debian centos macos ios iphone ipad macbook airpods xiaomi huawei nvidia amd
cpu gpu npu tpu ram rom ssd hdd usb hdmi wifi vpn dns http https ssh ftp api sdk cli gui url html css xml json yaml toml csv pdf ppt pptx doc docx xls xlsx txt png jpg jpeg gif svg mp3 mp4 wps
chatgpt gpt openai gemini kimi qwen deepseek llama mistral copilot codex ollama midjourney langchain dify coze notion obsidian figma zotero latex overleaf matlab spss dna rna mrna pcr qpcr
bilibili tiktok youtube wechat alipay taobao""".split())
_LONGEST = 8  # characters of a word of the dictionary; the few longer ones are no loss
_NAME = 6  # and of one that is not in it
_OFTEN = 55000  # what stands beside a name counts as at least so frequent
_REACH = 6  # characters to either side that say where a word ends
_NEVER = -3.14e100
_LOCK = threading.Lock()

# the signs of the lists -> roughly what is heard, the same letters for both languages
_ZH = dict(zip("ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄗㄘㄙㄖ", "ppmfttnlkkksssssssssl")) | {
    "ㄚ": "a", "ㄛ": "o", "ㄜ": "e", "ㄝ": "ie", "ㄞ": "ai", "ㄟ": "ei", "ㄠ": "ao", "ㄡ": "ou", "ㄢ": "an", "ㄣ": "en", "ㄤ": "an", "ㄥ": "en",
    "ㄦ": "el", "ㄧ": "i", "ㄨ": "u", "ㄩ": "u", "言": "ien", "十": "i", "ㄭ": "i", "应": "in", "中": "on", "为": "uei", "我": "uo",
    "要": "iao", "阴": "in", "万": "uan", "阳": "ian", "又": "iou", "文": "uen", "压": "ia", "月": "ue", "元": "uen", "王": "uan",
    "穵": "ua", "云": "un", "用": "ion", "外": "uai", "瓮": "uen"}
_EN = {"ə": "e", "ɪ": "i", "i": "i", "ɛ": "e", "æ": "a", "ɑ": "a", "ʌ": "a", "O": "ou", "I": "ai", "A": "ei", "ɔ": "o", "u": "u", "ᵻ": "i",
       "ɜ": "e", "W": "ao", "ʊ": "u", "Y": "oi", "n": "n", "m": "m", "ŋ": "n", "l": "l", "ɹ": "l", "t": "t", "d": "t", "ɾ": "t", "k": "k",
       "ɡ": "k", "h": "k", "p": "p", "b": "p", "s": "s", "z": "s", "ʃ": "s", "ʒ": "s", "ʤ": "s", "ʧ": "s", "θ": "s", "ð": "s", "f": "f",
       "v": "f", "w": "u", "j": "i"}
_SPELLED = dict(zip("abcdefghijklmnopqrstuvwyz", "apktefkkisklmnopklstufuis")) | {"x": "ks"}  # a word that is not in the list
_LETTER = dict(a="ei", b="pi", c="si", d="ti", e="i", f="ef", g="si", h="eis", i="ai", j="sei", k="kei", l="el", m="em", n="en", o="ou", p="pi",
               q="kiu", r="al", s="es", t="ti", u="iu", v="fi", w="tapu", x="eks", y="uai", z="si")
_VOWELS = set("aeiou")
# what is easily taken for one another: 平翘舌, n and l, 前后鼻音
_NEAR = dict(zip("ㄓㄔㄕㄋ", "ㄗㄘㄙㄌ")) | {"ㄤ": "ㄢ", "ㄥ": "ㄣ", "应": "阴", "阳": "言", "王": "万", "十": "ㄭ"}


class _Lists:
    def __init__(self, folder):
        read = lambda name: (folder / name).read_text("utf-8")
        self.often: dict[str, int] = {}
        words = set()  # characters that are one by themselves
        for row in read("dict/jieba.dict.utf8").splitlines():
            word, often, kind = (row.split(" ") + ["", ""])[:3]
            if "\u3400" <= word[:1] <= "\u9fff" and len(word) <= _LONGEST and not (kind[:1] == "m" and len(word) > 2):  # (no 一下张, 三千余种)
                self.often[word] = int(often)
                if len(word) == 1 and kind in ("v", "vn", "vg", "p", "d", "r", "c", "u", "f", "y") and int(often) >= 2500:
                    words.add(word)
        self.often.update((w, _NOW) for w in _NEW.split() if self.often.get(w, 0) < _NOW)
        ends = dict.fromkeys(words, 0)
        for word, often in self.often.items():
            if len(word) > 1 and word[-1] in ends:
                ends[word[-1]] += often
        self.before = SMALL | _BEFORE | words
        self.after = SMALL | _AFTER | {c for c, n in ends.items() if self.often[c] > .3 * (self.often[c] + n)} - _ENDS  # (看, not 言: that rather ends a word)
        self.log_all = math.log(sum(self.often.values()))
        rows = [r for r in read("dict/hmm_model.utf8").splitlines() if r and not r.startswith("#")]
        self.start = [float(x) for x in rows[0].split()]  # a character begins a word, ends one, is inside one, or is one
        self.next = [[float(x) for x in r.split()] for r in rows[1:5]]
        self.is_a = [{m[0]: float(m[2:]) for m in re.findall(r"(?:^|,)(.:[-\d.e+]+)", r)} for r in rows[5:9]]
        self.said: dict[str, str] = {}  # without the tone
        self.tone: dict[str, str] = {}
        for row in read("lexicon-zh.txt").splitlines():
            char, _, sound = row.partition(" ")
            if len(char) == 1 and char not in self.said:
                self.said[char], _, self.tone[char] = sound.rpartition(" ")
        self.english = "\n" + read("lexicon-us-en.txt")  # looked up in one piece (2 ms a word): as a dictionary it would take 40 MB
        self.rough: dict[str, str] = {}  # what was asked for already


_lists: _Lists | None = None
_missing = False


def _get() -> _Lists | None:
    global _lists, _missing
    if _lists is None and not _missing:
        with _LOCK:
            if _lists is None and not _missing:
                try:
                    _lists = _Lists(config.TTS_DIR)
                except (OSError, ValueError, IndexError) as e:
                    log.warning("no word lists, words go by their letters: %s", e)
                    _missing = True
    return _lists


def there() -> bool:
    return _get() is not None


def is_han(s: str) -> bool:
    return bool(s) and _RUN.fullmatch(s) is not None


def _best(k: _Lists, s: str, named: set[str] | None = None) -> list[tuple[float, int]]:
    """For each place in s: how likely the rest is, cut in the best way, and where its first word ends. named: s stands beside a name,
    where these characters often do."""
    best = [(0.0, 0)] * (len(s) + 1)
    for i in range(len(s) - 1, -1, -1):
        one = k.often.get(s[i]) or 1
        if named:
            one = max(one, _OFTEN) if s[i] in named else one / math.e  # a lone character is more likely a part of the name
        best[i] = max((math.log(one if j == i + 1 else k.often[s[i:j]]) - k.log_all + best[j][0], j)
                      for j in range(i + 1, min(len(s), i + _LONGEST) + 1) if j == i + 1 or s[i:j] in k.often and not (named and _two(k, s[i:j])))
    return best


def _two(k: _Lists, w: str) -> bool:
    """Behind a name this is no word: 陆晚晴和我."""
    return len(w) == 2 and w[1] in "和与的在是了都也" and k.often.get(w, 0) < 500


def usual(s: str) -> float:
    """How often these characters stand together in as much ordinary text as the dictionary was counted from (60 million words)."""
    k = _get()
    return math.exp(_best(k, s)[0][0] + k.log_all) if k and s else 0.0


def listed(s: str) -> bool:
    """Is it in the dictionary?"""
    k = _get()
    return k is not None and s in k.often


def torn(text: str, i: int, j: int, often: float = 0.0) -> bool:
    """Would another word be torn apart if text[i:j] were a word? (的物 in 我的物品) often: it is one, and so frequent (see usual)."""
    k = _get()
    if k is None:
        return False
    a = i
    while a > max(0, i - _REACH) and is_han(text[a - 1]):
        a -= 1
    b = min(_RUN.match(text, j).end(), j + _REACH)
    how = lambda s: _best(k, s)[0][0]
    rest, word = how(text[a:b]) - how(text[a:i]) - how(text[j:b]), how(text[i:j])
    return rest - max(word, math.log(often) - k.log_all) > 0.01 if often else rest - word > 1


def cut(s: str) -> list[str]:
    """Characters -> words: those of the dictionary; what is left over is made into names the way names are usually made."""
    k = _get()
    if k is None:
        return list(s)
    best, out, i, single = _best(k, s), [], 0, ""
    while i < len(s):
        j = best[i][1]
        if j == i + 1:
            single += s[i]
        else:
            out += _names(k, single) + [s[i:j]]
            single = ""
        i = j
    return out + _names(k, single)


def reach(s: str, i: int, j: int, left: int, right: int) -> tuple[int, int]:
    """s[i:j] was heard wrongly. How many of the "left" characters before it, and of the "right" ones after it, are of the same word?
    Every way of cutting is weighed: how likely this is one word, and how likely the rest is without it."""
    k = _get()
    if k is None:
        return (0, 0) if j - i > 1 else (1, 0) if left and s[i - 1] not in SMALL else (0, 1) if right and s[j] not in SMALL else (0, 0)
    for l in range(1, left + 1):
        if s[i - l] in "张段章" and s[i - l - 1:i - l] in set("这那哪一二三四五六七八九十百两几每第半某各整"):  # 那张公示
            left = l - 1
            break
    title = _TITLE.match(s, j) if j - i == 1 and s[i] in SURNAMES | _ALSO | set("于万文易时") and not (left and s[i - 1] in "老小阿") else None
    if title and title.end() - j <= right and not torn(s, i, title.end()):  # 跟|章律师, but 每周|总结
        return 0, title.end() - j
    _, l, r = _one(k, s, i, j, left, right)
    a = i - l - 1
    if j + r - a < 4 and l < left and s[a] in SURNAMES | _ALSO and not torn(s, a, j + r):
        return l + 1, r
    if l and s[i - l] not in SURNAMES:  # 谷歌方子轩: the name begins with its surname
        l = next((n for n in range(l - 1, -1, -1) if s[i - n] in SURNAMES | _ALSO and j + r - i + n in (2, 3) and not _inside(k, s[i - l:j + r], l - n)), l)
    return l, r


def second(s: str, i: int, j: int, left: int, right: int) -> int:
    """Two names side by side, 裴听澜陆知遥, and s[i:j] of them was heard wrongly: where in it the second one begins. 0: it is one word."""
    k = _get()
    if k is None or not any(c in SURNAMES for c in s[i + 1:j]):
        return 0
    after, ways = _best(k, s, k.after), [(_one(k, s, i, j, left, right)[0], 0)]
    for q in range(i + 1, j):
        for a in (q - 2, q - 3):
            for b in (q + 2, q + 3):
                if s[q] in SURNAMES and i - left <= a <= i and s[a] in SURNAMES and j <= b <= j + right:
                    names = _as_one(k, s[a:q], i - a, 0, 0) + _as_one(k, s[q:b], 0, b - j, 0)
                    ways.append((_best(k, s[:a], k.before)[0][0] + names + after[b][0] + 4, q))  # (two names are as good as one)
    return max(ways)[1]


def _one(k: _Lists, s: str, i: int, j: int, left: int, right: int) -> tuple[float, int, int]:
    """The likeliest word around s[i:j]: how likely that is, and how far it goes to the left and to the right."""
    ways, after = [(-math.inf, 0, 0)], _best(k, s, k.after)
    for l in range(left + 1):
        before = _best(k, s[:i - l], k.before)[0][0]
        for r in range(right + 1):
            if 1 < j - i + l + r <= max(_NAME, j - i):
                torn_ = _inside(k, s[:i], i - l) + _inside(k, s[j:], r)
                if not (r and _two(k, s[i - l:j + r]) and any(c in SURNAMES for c in s[max(0, i - 2):i])):
                    ways.append((before + _as_one(k, s[i - l:j + r], l, r, torn_) + after[j + r][0], l, r))
    return max(ways)


def _as_one(k: _Lists, s: str, l: int, r: int, torn_: int) -> float:
    """How likely s is as one word: of the dictionary, two of them, or a name. l, r: so much of it, before and after, was heard rightly;
    torn_: so many words of what is around it would be torn apart."""
    often = lambda w: math.log(k.often[w]) - k.log_all if len(w) > 1 and w in k.often else -math.inf
    name = k.is_a[0].get(s[0], -16) - 2 - 3 * torn_
    for a, c in enumerate(s[1:], 1):
        name += k.next[0 if a == 1 else 2][1 if a == len(s) - 1 else 2] + k.is_a[1 if a == len(s) - 1 else 2].get(c, -16)
    for c, beside in ([(s[0], k.before)] if l and s[0] not in SURNAMES else []) + ([(s[-1], k.after)] if r else []):
        name -= 6 if c in SMALL else 3 if c in beside else 0  # it rather stands beside the name
    name -= 6 * len(_BETWEEN & set(s[1:l] + s[len(s) - r:-1]))
    return max(name, often(s), *(often(s[:a]) + often(s[a:]) - 2 for a in range(2, len(s) - 1)))


def _inside(k: _Lists, s: str, at: int) -> bool:
    """Does a word of s go on over this place?"""
    return 0 < at < len(s) and any(k.often.get(s[a:b], 0) >= 20 and not _two(k, s[a:b]) for a in range(max(0, at - 4), at) for b in range(at + 1, min(len(s), at + 4) + 1))


def _names(k: _Lists, s: str) -> list[str]:
    if len(s) < 2:
        return [s] if s else []
    score = [k.start[t] + k.is_a[t].get(s[0], _NEVER) for t in range(4)]
    back = []
    for c in s[1:]:
        step = [max((score[a] + k.next[a][t], a) for a in range(4)) for t in range(4)]
        back.append([a for _, a in step])
        score = [step[t][0] + k.is_a[t].get(c, _NEVER) for t in range(4)]
    t = 1 if score[1] >= score[3] else 3  # the last one ends a word, or is one
    ends = [t]
    for b in reversed(back):
        t = b[t]
        ends.append(t)
    out, word = [], ""
    for c, t in zip(s, reversed(ends)):
        word += c
        if t in (1, 3):
            out.append(word)
            word = ""
    return out


def syllables(s: str) -> tuple[str, ...]:
    """The sound of each character, without the tone; () when one is not known."""
    k = _get()
    out = tuple(k.said.get(c, "") for c in s) if k else ()
    return out if all(out) else ()


def tones(s: str) -> str:
    k = _get()
    return "".join(k.tone.get(c, "") for c in s) if k else ""


def near(a: str, b: str) -> bool:
    """Two characters that sound the same, or nearly."""
    x, y = syllables(a), syllables(b)
    rough = lambda s: [_NEAR.get(p, p) for p in s[0].split()]
    return bool(x and y) and rough(x) == rough(y)


def leads(c: str) -> bool:
    """Does it stand before a name (是, 找), and begin none?"""
    return (c in GLUE or c in "找等送带里接") and c not in SURNAMES


def english(word: str) -> bool:
    k = _get()
    return k is not None and len(word) > 1 and f"\n{word.lower()} " in k.english


def named(word: str) -> bool:
    """GitLab, npm: something of its own, though no English word."""
    return word.lower() in _NAMES


def _said(k: _Lists, word: str) -> str | None:
    i = k.english.find(f"\n{word.lower()} ")
    if i < 0:
        return None
    signs = k.english[i + len(word) + 2:k.english.find("\n", i + 1)]
    return "".join(_EN.get(p, "") for p in signs.split())


def _rough(k: _Lists, s: str) -> str:
    if s not in k.rough:
        k.rough[s] = _heard(k, s)
    return k.rough[s]


def _heard(k: _Lists, s: str) -> str:
    out = ""
    for w in re.findall(f"[{HAN}]|[A-Za-z]+", s):
        if is_han(w):
            out += "".join(_ZH.get(p, "") for p in k.said.get(w, "").split())
            continue
        whole = _said(k, w)
        for p in [w] if whole is not None else re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", w):  # DeepSeek: Deep, Seek
            known = _said(k, p) if len(p) > 1 else None
            if known is not None and not (p.isupper() and len(p) < 4):
                out += known
            elif p.isupper() and len(p) <= 4 or len(p) == 1:  # GPT
                out += "".join(_LETTER[c] for c in p.lower())
            else:
                p = re.sub(r"(.)\1+", r"\1", p.lower())
                for a, b in (("ph", "f"), ("sh|ch|th", "s"), ("ck", "k"), ("c(?=[eiy])", "s"), ("(?<=[a-z]{2})e$", "")):
                    p = re.sub(a, b, p)
                out += "".join(_SPELLED[c] for c in p)
    return out


def alike(a: str, b: str) -> float:
    """0 to 1: how much two spellings sound the same, in either language (派森 and Python: 0.9)."""
    k = _get()
    if k is None:
        return 0.0
    x, y = _rough(k, a), _rough(k, b)
    if not x or not y:
        return 0.0
    cost = lambda c: 0.35 if c in _VOWELS else 0.6 if c == "n" else 1.0
    row = [0.0]
    for c in y:
        row.append(row[-1] + cost(c))
    for c in x:
        before, row[0] = row[0], row[0] + cost(c)
        for j, d in enumerate(y, 1):
            other = 0.0 if c == d else 0.25 if c in _VOWELS and d in _VOWELS else 0.7 if (c in _VOWELS) == (d in _VOWELS) else 1.2
            before, row[j] = row[j], min(row[j] + cost(c), row[j - 1] + cost(d), before + other)
    return 1 - row[-1] / max(sum(map(cost, x)), sum(map(cost, y)))
