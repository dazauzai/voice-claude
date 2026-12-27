import re
import unittest
from pathlib import Path

from voiceclaude import text

from voiceclaude.text import (CODE_NOTE, SentenceSplitter, clean_for_speech, fixed_phrase, in_known_words, is_exit_phrase,
                              typed_answer, is_filler, split_complete, yes_or_no)


class CleanTests(unittest.TestCase):
    def test_markdown_removed(self):
        self.assertEqual(clean_for_speech("**结论**：用 `pytest` 看 [文档](http://x.y)。"), "结论：用 pytest 看 文档。")
        self.assertEqual(clean_for_speech("## 标题\n- 第一点\n1. 第二点"), "标题 第一点 第二点")
        self.assertEqual(clean_for_speech("**晴**，一共 **3** 份，***都***在，*x* 是 2*3*4"), "晴，一共 3 份，都在，x 是 2*3*4")  # one letter only
        self.assertEqual(clean_for_speech("详见 https://example.com/a?b=c 这里"), "详见 链接 这里")
        for said, aloud in (("地址是 https://example.com/a，然后点开", "地址是 链接，然后点开"), ("看 https://zh.wikipedia.org/wiki/苹果_(公司)。", "看 链接。"),
                            ("https://a.cn/search?q=网络代理&type=x 里", "链接 里"), ("（见 https://a.cn/b）", "（见 链接）"),
                            ("代理软件没开（127.0.0.1:7890 上没有程序）：打开它。", "代理软件没开：打开它。"), ("填好（http://127.0.0.1:7890），再重开", "填好，再重开"), ("新版（1.2.3）", "新版（1.2.3）")):
            self.assertEqual(clean_for_speech(said), aloud)

    def test_underscores_in_identifiers_survive(self):
        self.assertEqual(clean_for_speech("变量 snake_case_name 没问题"), "变量 snake_case_name 没问题")

    def test_punctuation_only_dropped(self):
        self.assertEqual(clean_for_speech("---"), "")
        self.assertEqual(clean_for_speech("。"), "")


class KnownWordsTests(unittest.TestCase):
    """For a voice that leaves out the English words it does not know."""
    KNOWN = {*"abcdefghijklmnopqrstuvwxyz", "deep", "seek", "git", "hub", "key", "open", "read", "me", "file", "local", "host", "con", "fig",
             "don't", "me", "it", "id", "voice", "wi-fi"}

    def said(self, s):
        return in_known_words(s, self.KNOWN)

    def test_taken_apart_into_known_words_or_letters(self):
        for word, said in (("DeepSeek", "Deep Seek"), ("deepseek", "deep seek"), ("GitHub", "Git Hub"), ("OpenAI", "Open A I"), ("README", "read me"),
                           ("API", "A P I"), ("PDFs", "P D F s"), ("url", "u r l"), ("localhost", "local host"), ("Kimi", "key me"), ("qix", "q i x"),
                           ("zzread", "z z read"), ("Wi-Fi", "Wi-Fi"), ("WiFi", "W i F i"), ("wifi", "wi-fi"), ("voice-key", "voice key")):
            self.assertEqual(self.said(word), said)

    def test_the_rest_of_the_sentence_stays(self):
        self.assertEqual(self.said("把 DeepSeek 的 API key 填进去，约 50%，2026/12/24 前。"), "把 Deep Seek 的 A P I key 填进去，约 50%，2026/12/24 前。")
        self.assertEqual(self.said("用GitHub打开"), "用 Git Hub 打开")
        self.assertEqual(self.said("don’t read it"), "don't read it")
        self.assertEqual(self.said("没有英文。"), "没有英文。")

    def test_signs_that_would_make_a_known_word_another_one(self):
        for s in ("(key)", "'key'", "“key”", "`key`", "key/", "_key_", "-key"):
            self.assertEqual(self.said(s), "key", s)
        self.assertEqual((self.said("GPT-5"), self.said("零下 -5 度")), ("G P T 5", "零下 -5 度"))
        self.assertEqual((self.said("read_file"), self.said("打开 key.file。"), self.said("Read it. Read me.")),
                         ("read file", "打开 key file。", "Read it. Read me."))

    def test_with_the_real_list(self):
        from voiceclaude.config import TTS_DIR
        lexicon = TTS_DIR / "lexicon-us-en.txt"
        if not lexicon.is_file():
            self.skipTest("the speech models are not here")
        known = {line.split(" ", 1)[0] for line in lexicon.read_text("utf-8").splitlines()}
        said = in_known_words("DeepSeek、Kimi、GitHub 的 API key，pywebview 和 numpy，config.toml，JSON，wifi", known)
        self.assertEqual([w for w in re.findall(r"[A-Za-z'-]+", said) if w.lower() not in known], [])
        self.assertTrue(set("abcdefghijklmnopqrstuvwxyz") <= known)
        self.assertTrue(said.startswith("Deep Seek 、 key me 、 Git Hub 的 A P I key"), said)


class SplitTests(unittest.TestCase):
    def test_terminal_punctuation(self):
        self.assertEqual(split_complete("好的。我看了一下！还没完"), (["好的。", "我看了一下！"], "还没完"))

    def test_comma_only_when_long(self):
        short = "好的，我看一下"
        self.assertEqual(split_complete(short), ([], short))
        long = "好的，我看了一下 README 的 install 和 CI 的 pipeline，一共有二十三个问题"
        sentences, rest = split_complete(long)
        self.assertEqual(sentences, ["好的，我看了一下 README 的 install 和 CI 的 pipeline，"])
        self.assertEqual(rest, "一共有二十三个问题")


class StreamingSplitterTests(unittest.TestCase):
    def feed_all(self, deltas):
        sp = SentenceSplitter()
        out = []
        for d in deltas:
            out += sp.feed(d)
        return out + sp.flush()

    def test_sentences_across_deltas(self):
        self.assertEqual(self.feed_all(["好的。我看", "了一下。", "还有"]), ["好的。", "我看了一下。", "还有"])

    def test_code_block_replaced_once(self):
        deltas = ["结果如下：\n```python\nprint(1)\n", "print(2)\n``", "`\n后面继续。"]
        self.assertEqual(self.feed_all(deltas), ["结果如下：", CODE_NOTE, "后面继续。"])

    def test_unterminated_code_block(self):
        self.assertEqual(self.feed_all(["看这个 ```\nls -la"]), ["看这个", CODE_NOTE])

    def test_markdown_list_streamed(self):
        self.assertEqual(self.feed_all(["**要点**：\n- 第一\n- 第二\n"]), ["要点：", "第一", "第二"])

    def test_first_sentence_may_be_short(self):
        sp = SentenceSplitter()
        # 12+ chars before the first comma: speak it right away instead of waiting for 24
        self.assertEqual(sp.feed("Python 是最常用的一种脚本语言，被称为胶水语言之一，"), ["Python 是最常用的一种脚本语言，"])
        self.assertEqual(sp.feed("诞生于一九九一年，"), [])  # later sentences wait for the normal length
        self.assertEqual(sp.flush(), ["被称为胶水语言之一，诞生于一九九一年，"])


class ExitPhraseTests(unittest.TestCase):
    def test_phrases(self):
        for t in ["结束对话", "结束对话。", "好，结束对话", "退出对话吧"]:
            self.assertTrue(is_exit_phrase(t), t)
        for t in ["结束对话之前先帮我看一下", "我们讨论一下怎么结束这个实验"]:
            self.assertFalse(is_exit_phrase(t), t)

    def test_yes_or_no(self):
        for t in ["可以。", "可以的", "好的", "好", "行", "对，切吧", "OK", "Yes.", "没问题"]:
            self.assertIs(yes_or_no(t), True, t)
        for t in ["不行", "不要", "不可以", "算了", "取消", "No", "等一下"]:
            self.assertIs(yes_or_no(t), False, t)
        for t in ["", "呃", "你说什么", "换成哪个"]:
            self.assertIsNone(yes_or_no(t), t)

    def test_a_negation_anywhere_is_no(self):
        # an approval must never be read into an answer that says no somewhere (宁可错拒不错批)
        for t in ["嗯，不行", "好像不行", "行不行啊", "可以，不过先等等", "好，先别", "停", "停一下", "没事，算了", "No problem? no.",
                  "嗯不要", "OK wait", "对，不对"]:
            self.assertIs(yes_or_no(t), False, t)
        for t in ["做吧", "嗯，好的", "嗯，可以", "没问题，做吧", "行吧", "是的", "对的", "yes, do it", "sure"]:
            self.assertIs(yes_or_no(t), True, t)
        for t in ["可以吗", "是要删除吗？", "好吗", "嗯"]:  # a question back, or a bare filler, is not an answer
            self.assertIsNone(yes_or_no(t), t)

    def test_english_refusals_later_ways_to_wait_and_rising_tones(self):
        for t in ["Yeah, no.", "Okay, no.", "Sure, not now", "OK, never mind", "yes, don't", "OK hold on",
                  "好，等下", "行，稍等", "好的，等会儿", "好的，慢着", "可以，回头再说"]:
            self.assertIs(yes_or_no(t), False, t)
        for t in ["可以？", "OK?", "Yes?", "好？"]:  # a rising tone is written as a question mark
            self.assertIsNone(yes_or_no(t), t)
        for t in ["没错，删吧", "没有问题", "No problem", "不错，做吧", "没毛病"]:  # yes phrases with a negation in them
            self.assertIs(yes_or_no(t), True, t)

    def test_yes_only_when_every_word_is_a_yes(self):
        # a negation next to a yes phrase is a no, even once the comma is gone ("不，错了" is not "不错了")
        for t in ["不，错了", "没，错了", "没有，问题很大"]:
            self.assertIs(yes_or_no(t), False, t)
        # anything that is not entirely a yes asks again: later, skip, but, forget it
        for t in ["好，待会儿", "好的，以后再弄", "好，下次吧", "可以，但是先让我看看", "好，跳过", "OK, forget it",
                  "OK, skip it", "Okay, hang on", "OK, nevermind", "好的，那个文件", "可以，顺便把桌面也清一下"]:
            self.assertIsNot(yes_or_no(t), True, t)
        for t in ["确定", "允许", "继续", "当然", "执行吧", "alright", "proceed", "可以吧", "好的好的", "行行行", "OK, go ahead",
                  "yes please", "嗯，确定", "对对对", "好嘞", "好，开始吧", "请继续", "对，就这个", "Sure thing"]:
            self.assertIs(yes_or_no(t), True, t)

    def test_every_phrase_of_the_guide_is_one(self):
        guide = (Path(__file__).parent.parent / "docs" / "guide.md").read_text("utf-8")
        table = guide[guide.index("## 固定说法"):].split("\n## ")[0]
        said = [p for row in table.splitlines() if row.startswith('| "') for p in re.findall(r'"([^"]+)"', row.split("|")[1])]
        self.assertGreater(len(said), 40)
        self.assertEqual([p for p in said if not (fixed_phrase(p) or text.wants_text(p, alone=True) or text.goes_on(p) or text.wants_word(p))], [])  # (the last three: with a recording, transcripts.py, minutes.py)

    def test_fixed_phrases(self):
        cases = {"回到总机。": "back_to_manager", "好，回到 manager": "back_to_manager", "接杂项": "scratch",
                 "进入后台模式。": "background_mode", "后台怎么样了？": "background_status",
                 "关掉后台服务": "shutdown_daemon", "撤销排队。": "cancel_queue", "刚才的别发了": "cancel_queue",
                 "打开接入页。": "open_access", "打开 AI 服务商。": "open_access", "A I 服务商": "open_access",
                 "打开白板。": "open_board", "帮我开白板": "open_board",
                 "打开通透模式。": "transparent_on", "开启通透模式": "transparent_on", "请关闭通透模式": "transparent_off",
                 "退出通透模式。": "transparent_off"}
        for text, key in cases.items():
            self.assertEqual(fixed_phrase(text), key, text)
        for text in ["", "总机是什么", "帮我看一下后台的日志文件", "改过哪些词？", "你记住了哪些词"]:
            self.assertIsNone(fixed_phrase(text), text)

    def test_a_negated_phrase_is_not_one(self):
        for text in ["别打开通透模式", "不要关掉后台服务", "先别回到总机", "我不想进入通透模式"]:
            self.assertIsNone(fixed_phrase(text), text)
        for text, key in {"不错，回到总机": "back_to_manager", "没事了回到总机": "back_to_manager",
                          "能不能回到总机": "back_to_manager", "能不能回到总机？": "back_to_manager",
                          "要不回到总机": "back_to_manager", "你能不能切到后台": "background_mode",
                          "要不切到后台": "background_mode", "可不可以切到后台": "background_mode",
                          "回到总机吧": "back_to_manager", "不如回到总机": "back_to_manager",
                          "能不能关掉后台服务？": "shutdown_daemon", "后台做完了吗": "background_status"}.items():
            self.assertEqual(fixed_phrase(text), key, text)

    def test_a_question_or_a_remark_about_a_phrase_is_not_one(self):
        for text in ["要不要关掉后台服务？", "装了新版以后，要不要关掉后台服务？", "是不是关掉后台服务了？", "怎么关掉后台服务啊？",
                     "关掉后台服务了", "是不是取消排队了？", "要不要切到后台？", "回到总机吗",
                     # turned around, put off, or inside a sentence: for Claude
                     "不需要关掉后台服务。", "没必要关掉后台服务。", "不要马上关掉后台服务。", "别急着关掉后台服务。",
                     "我没说要关掉后台服务。", "等它跑完再关掉后台服务。", "待会儿再关掉后台服务。", "如果卡住就关掉后台服务。",
                     "我不知道能不能关掉后台服务。", "托盘菜单里加一个选项，可以关掉后台服务"]:
            self.assertIsNone(fixed_phrase(text), text)

    def test_polite_and_corrected_forms_still_count(self):
        for text, key in {"能不能先回到总机？": "back_to_manager", "能不能帮我回到总机？": "back_to_manager",
                          "能不能现在切到后台？": "background_mode", "要不先放到后台？": "background_mode",
                          "能不能帮我取消排队？": "cancel_queue", "排队的别发了。": "cancel_queue", "刚说的别发了。": "cancel_queue",
                          "算了，排队的别发了。": "cancel_queue", "能不能先关掉通透模式？": "transparent_off",
                          "回到总机吧？": "back_to_manager", "现在后台怎么样了？": "background_status",
                          "哎呀，说错了，撤回上一句。": "rewind_last", "我说错了，撤回上一句。": "rewind_last",
                          "唉，撤回上一句。": "rewind_last", "OK，撤回上一句。": "rewind_last", "不好意思，撤回上一句。": "rewind_last",
                          "那就回到总机吧": "back_to_manager", "那就取消排队吧": "cancel_queue", "呃，那个，取消排队": "cancel_queue",
                          "对了，回到总机。": "back_to_manager", "行了，回到总机。": "back_to_manager", "谢谢，回到总机": "back_to_manager",
                          "快关掉通透模式！": "transparent_off"}.items():
            self.assertEqual(fixed_phrase(text), key, text)

    def test_stop_and_wait_only_before_what_stops_or_takes_back(self):
        for text, key in {"停！关掉通透模式。": "transparent_off", "不行，关掉通透模式。": "transparent_off",
                          "等一下，撤回上一句。": "rewind_last", "不是，撤回上一句。": "rewind_last",
                          "等等，取消排队": "cancel_queue"}.items():
            self.assertEqual(fixed_phrase(text), key, text)
        for text in ["停停停，关掉通透模式", "不行不行，关掉通透模式", "等等等等，关掉通透模式", "哎不行不行，关掉通透模式",
                     "不要，关掉通透模式", "别别别，关掉通透模式", "停下，关掉通透模式", "哎呀，停停停，关掉通透模式",
                     "嗯，停，关掉通透模式", "等等等，关掉通透模式"]:
            self.assertEqual(fixed_phrase(text), "transparent_off", text)
        self.assertEqual(fixed_phrase("不不不，撤回上一句"), "rewind_last")
        for text in ["等一下，关掉后台服务", "等等，回到总机", "不行，打开通透模式", "停，切到后台", "不是撤回上一句",
                     "停停停，关掉后台服务", "不要关掉通透模式", "哎呀，等等，回到总机", "不不不，打开通透模式"]:
            self.assertIsNone(fixed_phrase(text), text)

    def test_rewind_phrases(self):
        for text in ["撤回上一句", "嗯，撤回上一句吧", "回到上一句", "退回上一句", "撤回一句", "不对，撤回上一句",
                     "说错了撤回上一句", "能不能撤回上一句", "能不能撤回上一句？", "帮我撤回上一句", "好的，撤回上一句", "撤回上一句话"]:
            self.assertEqual(fixed_phrase(text), "rewind_last", text)
        # the bare verb is an answer to Claude ("要把这个提交撤回吗？" "撤回吧"); questions and mentions go to Claude too
        for text in ["撤回", "撤回。", "撤回吧", "撤回了", "请撤回", "那撤回", "帮我把上一个提交撤回", "把那个 commit 撤回",
                     "把对 config.py 的修改撤回", "不要撤回上一句", "我不想撤回上一句", "把光标回到上一句", "撤回上一句了",
                     "刚才是不是撤回上一句了？", "怎么撤回上一句？", "到底要不要撤回上一句？", "我说的是要不要撤回上一句",
                     "给聊天框加个功能：长按可以撤回上一句", "把端口改成8080，不对，撤回上一句"]:
            self.assertIsNone(fixed_phrase(text), text)

    def test_a_typed_card_answer_is_the_cards_own_words(self):
        for text, want in {"可以": True, "可以。": True, "OK": True, "同意": True, "嗯，不行": False, "拒绝": False,
                           "不可以": False, "好的": None, "行": None, "等它跑完再提交": None, "可以，先等一下": None}.items():
            self.assertIs(typed_answer(text), want, text)

    def test_an_answer_that_asks(self):
        for t in ("要不要我继续？", "Continue?", "**要我接着画图吗？**", "要我接着画图吗？😊", "用哪种图？\n1. 柱状图\n2. 折线图", "旧的 图.png 要盖掉吗？（回“可以”我就盖）",
                  "用柱状图还是折线图？你说了我再画。", "用柱状图还是折线图？\n\n你说了我再画。", "先选一个：\n- 要不要目录？\n- 要不要页码？", "「要发给他吗？」"):
            self.assertTrue(text.asks(t), t)
        for t in ("", "做完了。", "你问为什么？因为有三笔流水没有对上，我已经改好了。", "1. 柱状图\n2. 折线图", "地址是 https://a.cn/x?id=3", "为什么慢？\n磁盘满了，删掉一些旧的安装包就好了。\n已经删了。"):
            self.assertFalse(text.asks(t), t)

    def test_fillers(self):
        for t in ["呃.", "嗯嗯", "啊", ".", "", "呃，嗯。"]:
            self.assertTrue(is_filler(t), t)
        for t in ["嗯，好的", "呃 Python", "对", "H Bob."]:
            self.assertFalse(is_filler(t), t)


if __name__ == "__main__":
    unittest.main()


class ClosingTests(unittest.TestCase):
    """说完了模式: only a closing clause of its own ends what you say, and it is not sent."""

    def test_closing_clause_at_the_end(self):
        self.assertEqual(text.closing("把这个函数改一下，再加个测试。说完了"), ("把这个函数改一下，再加个测试。", True))
        self.assertEqual(text.closing("好了，发吧"), ("好了", True))
        self.assertEqual(text.closing("帮我看看这个 bug，呃 说完了。"), ("帮我看看这个 bug", True))
        self.assertEqual(text.closing("说完了"), ("", True))
        self.assertEqual(text.closing("我觉得应该改一下 over"), ("我觉得应该改一下", True))

    def test_not_a_closing(self):
        self.assertEqual(text.closing("把这个改好了"), ("把这个改好了", False))
        self.assertEqual(text.closing("说完了之后再跑一遍测试"), ("说完了之后再跑一遍测试", False))
        self.assertEqual(text.closing(""), ("", False))

    def test_mode_phrases_and_board_to_front(self):
        for s, key in {"切到说完了模式": "end_by_phrase", "等我说完了再发": "end_by_phrase", "好，切回停顿模式": "end_by_pause",
                       "关掉说完了模式吧": "end_by_pause", "白板过来": "open_board", "哎呀，白板呢": "open_board",
                       "把白板拉过来": "open_board", "白板置顶": "open_board"}.items():
            self.assertEqual(text.fixed_phrase(s), key, s)
        self.assertIsNone(text.fixed_phrase("说完了模式有什么用"))

