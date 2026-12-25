"""How words sound and where they end (sounds.py): what the remembered words go by."""
import unittest

from tests import word_lists
from voiceclaude import sounds


class SoundsTests(unittest.TestCase):
    def setUp(self):
        word_lists.use(self)

    def test_words_and_names_are_found_in_a_sentence(self):
        self.assertEqual(sounds.cut("我们明天去开会"), ["我们", "明天", "去", "开会"])
        self.assertIn("裴听澜", sounds.cut("帮我查一下裴听澜的资料"))  # in no dictionary: made up the way names are
        self.assertEqual((sounds.cut(""), sounds.cut("我")), ([], ["我"]))

    def test_how_usual_it_is(self):
        self.assertGreater(sounds.usual("公式"), 100)
        self.assertLess(sounds.usual("裴听兰"), 1)
        self.assertEqual(sounds.usual(""), 0)

    def test_no_word_is_torn_apart(self):
        self.assertTrue(sounds.torn("我的物品在哪", 1, 3))  # 物品
        self.assertFalse(sounds.torn("打开的物看看", 2, 4))
        self.assertFalse(sounds.torn("张伟大概不来了", 0, 2))  # 大概, not 伟大

    def test_characters_that_sound_the_same(self):
        for a, b in ("江姜", "是四", "兰蓝", "兰澜", "静靖", "林玲", "朱租", "兰南"):  # 平翘舌, 前后鼻音, n and l
            self.assertTrue(sounds.near(a, b), a + b)
        for a, b in ("明后", "买卖"[0] + "天", "三四"):
            self.assertFalse(sounds.near(a, b), a + b)

    def test_how_much_alike_two_spellings_sound(self):
        for a, b in (("派森", "Python"), ("deep sick", "DeepSeek"), ("kimy", "Kimi"), ("codeex", "Codex"), ("拉tx", "LaTeX"), ("克劳德", "Claude"),
                     ("通益", "通义"), ("getHub", "GitHub"), ("沈之", "沈知微")):
            self.assertGreaterEqual(sounds.alike(a, b), 0.5, a)
        for a, b in (("表格", "Excel"), ("苹果", "香蕉"), ("飞书", "钉钉"), ("星期五", "Friday"), ("", "Claude"), ("！", "？")):
            self.assertLess(sounds.alike(a, b), 0.5, a)
        self.assertEqual(sounds.alike("Claude", "claude"), 1)

    def test_an_english_word(self):
        self.assertTrue(sounds.english("Dog"))
        for w in ("codeex", "", "a", "docke"):  # (not the beginning of one)
            self.assertFalse(sounds.english(w), w)

    def test_how_much_alike(self):
        for a, b, how in (("鸡屁踢", "GPT", 1), ("派森", "Python", .93), ("deep sick", "DeepSeek", 1), ("VSQ", "VS Code", .77), ("vercel", "cursor", .85),
                          ("ollama", "llama", .8), ("狗", "dog", .19), ("。", "dog", 0)):
            self.assertAlmostEqual(sounds.alike(a, b), how, delta=.005, msg=a)

    def test_a_character_that_is_in_no_list(self):
        self.assertEqual((sounds.syllables("㐀"), sounds.cut("㐀公式"), sounds.usual("㐀公式") < sounds.usual("公式")), ((), ["㐀", "公式"], True))


    def test_how_far_a_word_goes(self):
        for before, left, wrong, right, after in (("帮我查一下", "裴听", "澜", "", "的资料"), ("把", "裴听", "澜", "", "加到表格里"), ("找", "裴", "听", "澜", "有事"), ("上次", "", "幂", "等", "怎么办"), ("约", "", "柳", "经理", "明天来"),
                                                  ("谷歌", "方", "梓", "萱", "来了"), ("去查", "", "常", "征", "的资料"), ("那张", "公", "示", "", "贴出来了")):
            s, i = before + left + wrong + right + after, len(before + left)
            self.assertEqual(sounds.reach(s, i, i + 1, min(i, 4), min(len(s) - i - 1, 4)), (len(left), len(right)), s)
        self.assertEqual(sounds.reach("找裴听澜有事", 1, 4, 0, 0), (0, 0))  # (nothing beside it is the same in both sentences)

    def test_two_names_side_by_side(self):
        for s, i, j, where in (("请裴听澜陆知遥开会", 3, 6, 4), ("章伟黎雷明天来", 0, 3, 2), ("找黎小龙明天来", 1, 4, 0), ("请姜奕铭来", 1, 4, 0), ("去江苏徐州出差", 1, 4, 3)):
            self.assertEqual(sounds.second(s, i, j, min(i, 4), min(len(s) - j, 4)), where, s)


class WithoutListsTests(unittest.TestCase):
    def test_nothing_is_known_and_nothing_breaks(self):
        word_lists.none(self)
        with self.assertLogs("voiceclaude.sounds", "WARNING") as said:
            self.assertFalse(sounds.there())
        self.assertFalse(sounds.there())
        self.assertEqual(len(said.output), 1)
        self.assertEqual((sounds.usual("公式"), sounds.cut("公式"), sounds.syllables("公式"), sounds.alike("a", "a")), (0, ["公", "式"], (), 0))
        self.assertFalse(sounds.torn("我的物品", 1, 3) or sounds.near("江", "姜") or sounds.english("dog") or sounds.second("请裴听澜陆知遥开会", 3, 6, 3, 3))
        for s, i, j, how in (("找裴听澜有事", 3, 4, (1, 0)), ("让他章伟去", 2, 3, (0, 1)), ("姜奕铭来", 0, 3, (0, 0)), ("他", 0, 1, (0, 0))):
            self.assertEqual(sounds.reach(s, i, j, min(i, 4), min(len(s) - j, 4)), how, s)


if __name__ == "__main__":
    unittest.main()
