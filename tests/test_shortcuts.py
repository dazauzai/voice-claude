"""常用语 (shortcuts.py): what is kept under a name, and which words are that name and nothing more."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import attachments, paths, session_store, shortcuts, text

WEEKLY = "把 D:\\日报 里这周的日报合成一份周报，存成 Word。"


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(paths, "HOME_DIR", self.home)
        p.start()
        self.addCleanup(p.stop)

    def keep(self, name, words=WEEKLY, **k):
        ok, said = shortcuts.keep(name, words, now=lambda: 1000.0, **k)
        self.assertTrue(ok, said)
        return said

    def names(self):
        return [r["name"] for r in shortcuts.load()]

    def test_kept_and_found_by_its_name(self):
        self.assertEqual((shortcuts.load(), shortcuts.text_for("周报")), ([], ""))
        self.assertEqual(self.keep(" 周报 ", f"\n{WEEKLY}\n"), "存好了：周报")
        self.keep("对账", "把【哪个月】的流水对一遍")
        self.assertEqual(shortcuts.load()[1], {"name": "周报", "text": WEEKLY, "at": 1000})
        self.assertEqual(self.names(), ["对账", "周报"])  # the newest first
        for said in ("周报", "周报。", "/周报", "帮我做一下周报吧", "好，再来一份周报"):
            self.assertEqual(shortcuts.text_for(said), WEEKLY, said)
        for said in ("", "报", "周报怎么写", "明天做周报", "不做周报", "别做周报", "把周报发给老张", "周报和对账", "周报吗"):
            self.assertEqual(shortcuts.text_for(said), "", said)
        self.assertEqual((shortcuts.kept("周报"), shortcuts.kept("月报")), (WEEKLY, ""))

    def test_the_longer_name_counts(self):
        self.keep("报表", "一")
        self.keep("做报表", "二")
        self.assertEqual((shortcuts.text_for("做报表"), shortcuts.text_for("写报表")), ("二", "一"))

    def test_names_that_begin_like_a_lead_in(self):
        self.keep("请假条", "写请假条")
        self.keep("对账", "对一遍")
        self.assertEqual((shortcuts.text_for("请假条"), shortcuts.text_for("帮我对账")), ("写请假条", "对一遍"))

    def test_what_cannot_be_kept(self):
        self.keep("周报")
        for name, words, why in (("报", "x", "至少两个字"), ("周" * 21, "x", "最多 20 个字"), ("好的", "x", "别的意思"), ("新对话", "x", "别的意思"),
                                 ("停停停", "x", "别的意思"), ("说完了", "x", "别的意思"), ("再见", "x", "别的意思"), ("嗯嗯", "x", "两个字|别的意思"),
                                 ("登录", "密码是 Abc123456", "密码"), ("登录", " \n", "没有内容"), ("长的", "字" * 4001, "4000 字")):
            ok, said = shortcuts.keep(name, words)
            self.assertFalse(ok, name)
            self.assertRegex(said, "^没有存：.*(" + why + ")")
        self.assertEqual(self.names(), ["周报"])
        self.keep("开票信息", "税号 91330100MA2XXXXX0K，账号 6222 0200 1234 5678 901")  # numbers are what it is for

    def test_changed(self):
        self.keep("周报")
        self.keep("对账", "一")
        self.keep("周 报", "新的")  # the same name: in its place
        self.assertEqual([(r["name"], r["text"]) for r in shortcuts.load()], [("对账", "一"), ("周 报", "新的")])
        self.keep("月报", "新的", was="周报")
        self.assertEqual(self.names(), ["对账", "月报"])
        self.assertEqual(shortcuts.keep("对账", "二", was=""), (False, "没有存：已经有一条叫「对账」。"))  # a new one does not write over it
        self.assertEqual(shortcuts.keep("对账", "二", was="月报")[0], False)
        self.keep("月报", "改了", was="月报")
        self.assertEqual(shortcuts.kept("月报"), "改了")
        self.assertEqual(shortcuts.drop("月报。"), (True, "去掉了：月报"))
        self.assertEqual(shortcuts.drop("月报"), (False, "没有叫「月报」的常用语。"))
        self.assertEqual(self.names(), ["对账"])

    def test_not_without_end(self):
        with mock.patch.object(shortcuts, "COUNT", 2):
            self.keep("周报")
            self.keep("月报")
            self.assertEqual(shortcuts.keep("年报", "x"), (False, "没有存：最多 2 条，先去掉用不到的。"))
            self.keep("月报", "换了")

    def test_said_about(self):
        self.keep("工资表", "做【哪个月】的工资表")
        self.assertEqual(shortcuts.named_in("做十一月的工资表"), ["工资表"])
        self.assertEqual(shortcuts.named_in("做十一月的表"), [])
        self.assertEqual(shortcuts.named_in("做【哪个月】的工资表"), [])  # the text itself has just gone out
        self.assertIn("- 工资表：做【哪个月】的工资表", shortcuts.listing())
        self.assertEqual(shortcuts.listing("工资表"), "「工资表」：\n做【哪个月】的工资表")
        self.assertEqual(shortcuts.listing("周报"), "没有叫「周报」的常用语。有：工资表。")
        self.assertEqual(shortcuts.spoken(), "有 1 条常用语：工资表。")
        for i in range(12):
            self.keep(f"第{i}条", "x")
        self.assertTrue(shortcuts.spoken().endswith("，还有别的。"))

    def test_a_file_changed_by_hand(self):
        f = shortcuts.file()
        f.write_text(json.dumps([{"name": "周报", "text": "一"}, {"name": "", "text": "x"}, "x", {"name": "空"}], ensure_ascii=False), "utf-8-sig")
        self.assertEqual(shortcuts.load(), [{"name": "周报", "text": "一", "at": 0}])
        f.write_text("[{", "utf-8")
        self.assertEqual((shortcuts.load(), f.with_suffix(".bad").read_text("utf-8")), ([], "[{"))  # put aside, not lost
        self.keep("周报")
        self.assertEqual(self.names(), ["周报"])

    def test_a_conversation_goes_by_the_name(self):
        self.keep("周报")
        self.assertEqual(session_store.title_from(WEEKLY), "周报")
        self.assertEqual(session_store.title_from(attachments.with_attachments(WEEKLY, [r"C:\a\日报.docx"])), "周报")
        self.assertEqual(session_store.title_from(WEEKLY + "再加一段"), (WEEKLY + "再加一段")[:28] + "…")
        self.assertEqual(session_store.title_from(""), "")

    def test_the_phrase(self):
        self.assertEqual({text.fixed_phrase(w) for w in ("有哪些常用语", "我的常用语", "看看常用语")}, {"shortcuts"})
        self.assertIsNone(text.fixed_phrase("把这个存成常用语"))  # for the model


if __name__ == "__main__":
    unittest.main()
