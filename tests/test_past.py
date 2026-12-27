"""Finding what was said before, reading it again, and a conversation as a document (past.py)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import attachments, documents, minutes, past, paths, session_store

NOW = time.mktime((2026, 12, 24, 10, 0, 0, 0, 0, -1))
DAY = 86400


class Case(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.home, self.work = Path(d.name) / "home", Path(d.name) / "财务"
        self.work.mkdir()
        for p in (mock.patch.object(paths, "HOME_DIR", self.home), mock.patch.object(paths, "known_folders", lambda: {"文档": Path(d.name)})):
            p.start()
            self.addCleanup(p.stop)

    def chat(self, line, title, *turns, days=0.0):
        """turns: (you, the answer[, a file it wrote])."""
        s = session_store.SessionStore(line)
        s.set_meta(title=title, cwd=str(self.work), provider="deepseek")
        for i, (said, answer, *wrote) in enumerate(turns):
            at = NOW - days * DAY + i * 60
            with mock.patch.object(session_store.time, "time", lambda at=at: at):
                t = s.begin_turn(said, provider="deepseek", turn_id=f"{line}-{i}")
                for f in wrote:
                    s.record_file_diff(t["id"], str(self.work / f), None, "x")
                s.finish_turn(t["id"], answer)
        return s

    def find(self, words, **how):
        return past.search(words, now=lambda: NOW, **how)

    def names(self, words, **how):
        return [r["title"] for r in self.find(words, **how)]


class FindTests(Case):
    def setUp(self):
        super().setUp()
        self.chat("a", "三月工资", ("把三月的工资表发我一份", "做好了，在 **财务** 文件夹里。", "三月工资表.xlsx"), ("谢谢", "不客气。"), days=9)
        self.chat("b", "周报", ("写周报", "写好了。工资那一段留给你填。"), days=1)
        self.chat("c", "Python 脚本", ("Fix the BUG in run.py", "已经改好 `run.py`。"), days=0)

    def test_the_latest_first_and_every_word(self):
        self.assertEqual(self.names("工资"), ["周报", "三月工资"])
        self.assertEqual(self.names("工资 三月"), ["三月工资"])
        self.assertEqual(self.names("工资，留给"), ["周报"])
        self.assertEqual(self.names("bug"), ["Python 脚本"])
        self.assertEqual((self.names("没说过"), self.names("  "), self.names("")), ([], [], []))

    def test_where_it_was(self):
        a = self.find("工资表")[0]
        self.assertEqual((a["line"], a["cwd"], a["more"]), ("a", str(self.work), 0))
        self.assertEqual([(h["turn"], h["who"], h["text"], h["old"]) for h in a["hits"]], [("a-0", "you", "把三月的工资表发我一份", False)])
        self.assertEqual(a["hits"][0]["files"], [str(self.work / "三月工资表.xlsx")])
        self.assertEqual(self.find("财务 文件夹")[0]["hits"][0]["text"], "做好了，在 财务 文件夹里。")  # without the Markdown
        file = self.find("xlsx")[0]["hits"][0]
        self.assertEqual((file["who"], file["text"]), ("file", "三月工资表.xlsx"))

    def test_a_long_answer_is_cut_around_the_word(self):
        self.chat("d", "长", ("问", "前" * 100 + "合同编号" + "后" * 100))
        text = self.find("合同编号")[0]["hits"][0]["text"]
        self.assertTrue(text.startswith("…前") and text.endswith("后…"), text)
        self.assertEqual((text.count("前"), text.count("后")), (14, 56))
        self.chat("e", "words", ("In build_everything.py somebody throws a KeyError " + "and so on " * 6 + "until the end", "ok"))
        text = self.find("keyerror")[0]["hits"][0]["text"]
        self.assertEqual(text, "…somebody throws a KeyError " + "and so on " * 5 + "and…")

    def test_the_days_and_the_turn_that_asks(self):
        self.assertEqual(self.names("工资", days=7), ["周报"])
        self.assertEqual(self.names("工资", but="b-0"), ["三月工资"])
        self.assertEqual(self.names("工资", skip=("b",)), ["三月工资"])
        self.assertEqual(self.names("脚本"), ["Python 脚本"])  # by its name alone
        self.chat("q", "工资在哪", ("工资在哪", ""))
        self.assertEqual(self.names("工资", but="q-0"), ["周报", "三月工资"])  # not by the name it has from this question

    def test_the_place_with_the_most_of_them(self):
        self.chat("e", "两处", ("苹果", "好"), ("香蕉", "好"), ("苹果和香蕉", "好"))
        e = self.find("苹果 香蕉")[0]
        self.assertEqual(([h["turn"] for h in e["hits"]], e["more"]), (["e-2"], 0))
        self.chat("f", "分开说的", ("西瓜", "好"), ("葡萄", "好"))
        self.assertEqual([h["turn"] for h in self.find("西瓜 葡萄")[0]["hits"]], ["f-1", "f-0"])

    def test_as_many_as_fit(self):
        self.chat("g", "很多", *[(f"第 {i} 次说柠檬", "好") for i in range(8)])
        g = self.find("柠檬")[0]
        self.assertEqual(([h["turn"] for h in g["hits"]], g["more"]), (["g-7", "g-6", "g-5"], 5))
        for i in range(4):
            self.chat(f"m{i}", f"芒果{i}", ("芒果", "好"), days=i / 10)
        self.assertEqual(self.names("芒果", chats=2), ["芒果0", "芒果1"])

    def test_words_as_they_stand_in_the_file(self):
        self.chat("h", "路径", ('放到 D:\\汇报\\"最终版"', "放好了。"))
        self.assertEqual(self.names("d:\\汇报"), ["路径"])
        self.assertEqual(self.names('"最终版"'), ["路径"])
        self.chat("i", "É", ("Étude", "ok"))  # capitals that the bytes do not show
        self.assertEqual(self.names("étude"), ["É"])

    def test_the_oldest_turns_and_a_line_separator_in_one(self):
        with mock.patch.object(session_store, "MAX_STORED_TURNS", 2):
            s = self.chat("k", "长对话", ("很早说的榴莲\u2028第二行", "好"), ("二", "好"), ("三", "好"), ("四", "好"))
        self.assertEqual((len(s.turns), [t["id"] for t in s.earlier()]), (2, ["k-0", "k-1"]))
        hit = self.find("榴莲")[0]["hits"][0]
        self.assertEqual((hit["turn"], hit["old"]), ("k-0", True))

    def test_files_that_were_put_back_do_not_count(self):
        s = self.chat("n", "改回去的", ("写", "好", "废稿.txt"))
        (self.work / "废稿.txt").write_text("x", "utf-8")
        self.assertEqual(self.names("废稿"), ["改回去的"])
        s.rollback_turn("n-0")
        self.assertEqual(self.names("废稿"), [])

    def test_a_damaged_conversation_is_passed_over(self):
        session_store.session_file("bad").write_text('{"turns": [{"id": "x", "user": "工资', "utf-8")
        self.assertEqual(self.names("工资"), ["周报", "三月工资"])


class MinutesTests(Case):
    """What stands in the 会议纪要 of a turn is a part of its answer."""

    def setUp(self):
        super().setUp()
        s = self.chat("a", "周会", ("写会议纪要", "定了一件事。"), days=3)
        f = str(self.work / "周会.txt")
        talk = minutes.Talk([(f, "周会.m4a（04:48）\n\n[00:55] 那开业时间就定在下个月18号。\n[01:01] 小林你今天下午就去约消防检查。\n")])
        state = minutes.go_on(talk, None, {"title": "新店开业周会", "about": "开业在赶。", "decided": [{"what": "开业定在 18 号", "said": "开业时间就定在下个月18号"}],
                                           "todo": [{"what": "预约消防检查", "who": "小林", "said": "就去约消防检查"}]})[0]
        s.note_down("a-0", "minutes", **state)
        s.save()

    def test_found_by_its_words(self):
        self.assertEqual((self.names("消防检查"), self.names("消防检查 小林 定了"), self.names("消防检查 没说过")), (["周会"], ["周会"], []))
        [hit] = self.find("消防检查")[0]["hits"]
        self.assertEqual((hit["who"], "预约消防检查" in hit["text"]), ("answer", True))
        self.assertEqual([self.names(w) for w in ("要做的 小林", "01:01", "还没定的", "02:02")], [["周会"], ["周会"], ["周会"], []])  # as they are read, not as they are kept

    def test_long_ones_are_read_whole(self):
        s, talk = self.chat("b", "长会", ("写会议纪要", "写好了。" + "好" * 4000)), minutes.Talk([("D:\\长会.txt", "".join(f"[{m:02}:00] 第{m}件事定下来了。\n" for m in range(60)))])
        s.note_down("b-0", "minutes", **minutes.go_on(talk, None, {"title": "长会", "about": "很多。", "decided": [{"what": f"第 {m} 件事定了，照上次说好的那样去做，不再改来改去，下个月之前全部做完，做完了再说别的", "said": f"第{m}件事定下来了"} for m in range(60)]})[0])
        s.save()
        text = past.read("b", now=lambda: NOW)[1]
        self.assertEqual([m for m in range(60) if f"第 {m} 件事定了，" not in text], [])
        self.assertIn("中间省略", text)  # of the answer beside them

    def test_read_again_and_as_a_document(self):
        self.assertIn("回答：新店开业周会\n录音：周会.m4a，04:48。\n开业在赶。\n\n定下来的\n1. 开业定在 18 号（00:55）\n\n要做的\n2. 预约消防检查（小林）（01:01）\n\n还没定的\n没有\n定了一件事。", past.read("a", now=lambda: NOW)[1])
        text = past.document("a", "周会", str, lambda: NOW)
        self.assertIn("## 新店开业周会\n\n录音：周会.m4a，04:48。\n\n开业在赶。\n\n### 定下来的\n\n1. 开业定在 18 号。（00:55）", text)
        self.assertIn("### 还没定的\n\n没有。\n\n定了一件事。", text)


class ToldTests(Case):
    def test_for_the_model(self):
        self.chat("a", "三月工资", ("把三月的工资表发我一份", "做好了：工资表在财务文件夹里。", "三月工资表.xlsx"), days=9)
        said = past.listing(self.find("工资表", around=(40, 160)), "工资表", lambda: NOW)
        self.assertIn("不是用户现在的要求", said)
        self.assertIn("1. 「三月工资」12月15日，文件夹 " + str(self.work) + "，chat=a", said)
        self.assertIn("12月15日 10:00，turn=a-0，用户：把三月的工资表发我一份", said)
        self.assertIn("回答：做好了：工资表在财务文件夹里。", said)
        self.assertIn("文件：" + str(self.work / "三月工资表.xlsx"), said)
        self.assertIn("换个说法", past.listing([], "工资表"))

    def test_read_again_from_a_turn_on(self):
        self.chat("a", "长", *[(f"问题{i}", "答" * 3000) for i in range(5)])
        ok, said = past.read("a", now=lambda: NOW)
        self.assertTrue(ok)
        self.assertEqual([f"问题{i}" in said for i in range(5)], [True, True, False, False, False])
        self.assertIn("后面还有 3 轮，接着看：turn=a-2", said)
        ok, said = past.read("a", "a-4", now=lambda: NOW)
        self.assertEqual(("问题4" in said, "问题3" in said, "后面还有" in said), (True, False, False))
        self.assertNotIn("问题4", past.read("a", "a-3", but="a-4")[1])
        self.assertEqual((past.read("a", "没有")[0], past.read("没有")[0], past.read("")[0]), (False, False, False))

    def test_keys_do_not_come_back(self):
        self.chat("a", "接入", ("我的 key 是 sk-proj-abcdef0123456789abcdef", "记下了。"))
        for said in (past.listing(self.find("key"), "key"), past.read("a")[1], past.document("a", "接入", str)):
            self.assertNotIn("abcdef0123456789", said)


class DocumentTests(Case):
    def test_the_whole_conversation(self):
        given = attachments.with_attachments("看看这个\n第二行", [r"D:\表.xlsx"])
        self.chat("a", "三月工资", (given, "# 结果\n\n| 名 | 数 |\n|---|---|\n| 甲 | 1 |\n\n```bash\n# 不是标题\n```\n## 小节", "三月工资表.xlsx"), days=9)
        s = session_store.SessionStore("a")
        s.begin_turn("导出这个对话", turn_id="now")  # still running: the sentence that asks for it
        text = past.document("a", "三月工资", lambda p: {"deepseek": "DeepSeek"}[p], lambda: NOW)
        self.assertTrue(text.startswith("# 三月工资\n\n12月15日\n\n---\n\n**我** 12月15日 10:00\n\n> 看看这个  \n> 第二行  \n\n附件：D:\\表.xlsx\n\n**DeepSeek**\n\n## 结果"), text)
        self.assertIn("\n# 不是标题\n```\n### 小节\n\n改了的文件：" + str(self.work / "三月工资表.xlsx") + "\n", text)
        self.assertNotIn("导出这个对话", text)
        raw = past.made(Path("x.docx"), text)
        read = documents.as_text(raw)
        for words in ("三月工资", "看看这个", "DeepSeek", "甲", "# 不是标题", "小节"):
            self.assertIn(words, read)
        self.assertEqual(past.made(Path("x.md"), text), text.encode("utf-8"))

    def test_with_its_note(self):
        s = self.chat("a", "工资", ("做一份", "好了。", "工资.docx"))
        row = {"name": "工资.docx", "path": "D:\\工资.docx", "says": "新建", "there": True, "code": False, "list": False, "call": ""}
        s.keep_note("a-0", {"files": [row], "undone": [{"text": "命令没跑成：make", "call": ""}], "check": [{"text": "工资.docx 里还有 “待补充”", "call": ""}], "more": 0})
        s.save()
        text = past.document("a", "工资", str)
        self.assertTrue(text.endswith("好了。\n\n**交付单**\n\n文件：\n- D:\\工资.docx（新建）\n\n没做成：\n- 命令没跑成：make\n\n要核对：\n- 工资.docx 里还有 “待补充”\n"), text)
        self.assertNotIn("改了的文件", text)
        self.assertIn("没做成：\n", documents.as_text(past.made(Path("x.docx"), text)))

    def test_one_that_was_cut_off_and_one_without_words(self):
        s = self.chat("a", "停了", ("写", ""))
        s.finish_turn("a-0", "写到一半 ```py\nprint(1)", "interrupted")
        self.assertIn("（没有答完）", past.document("a", "停了", str))
        self.assertEqual((past.document("没有", "没有", str), past._deeper("```py\n# x")), ("", "```py\n# x\n```"))

    def test_its_name_and_place(self):
        self.assertEqual(past.file_name('D:\\a/b:c*?"<>|\n三月…'), "D a b c 三月")
        self.assertEqual((past.file_name("…"), len(past.file_name("长" * 90))), ("对话", 40))
        first = past.place(str(self.work), "工资")
        self.assertEqual(first, self.work / "工资.docx")
        first.write_bytes(b"")
        self.assertEqual(past.place(str(self.work), "工资"), self.work / "工资 (2).docx")
        for folder in ("", "~", str(paths.HOME_DIR / "scratch"), r"Z:\没有"):  # none of the user's own
            self.assertEqual(past.place(folder, "工资").parent, self.home.parent)


if __name__ == "__main__":
    unittest.main()
