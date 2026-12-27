"""Rewind, window side: a sent sentence carries its turn id, right-click → 从这里重来 asks the service to rewind and
puts the sentence back into the text box, the 'rewound' event marks the transcript, and 撤回上一句 is a fixed
phrase. The window is built hidden; no daemon, microphone or model is used."""
import threading
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

from voiceclaude import app as appmod, config, opening
from voiceclaude.text import fixed_phrase


class RewindTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(config, "save", lambda *a, **k: None),
                        mock.patch.object(appmod.audio, "tone", lambda *a, **k: None)]
        for p in self.patches:
            p.start()
        try:
            self.app = appmod.App(config.Config())
            self.app._build_window()
        except tk.TclError as e:  # no display
            self.skipTest(f"no display: {e}")
        self.app.root.withdraw()
        a = self.app
        a.ready = True
        a.client = mock.Mock(connected=True, active="p-1")
        self.turns = iter(["t1", "t2", "t3"])
        a.client.say.side_effect = lambda line, text, turn: {"ok": True, "turn": next(self.turns)}
        a.client.rewind.return_value = {"ok": True, "message": "撤回到「打开记事本」之前。", "text": "打开记事本",
                                        "files_restored": 0}
        a.client.phrase.return_value = {"ok": True, "spoken": ""}
        a.speaker, a.player, a.answer_endpointer = mock.Mock(), mock.Mock(), mock.Mock()
        a.endpointer = mock.Mock(active=False)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def test_what_a_work_has_come_to(self):
        """交付单: its documents by name, the rest counted; a click opens one."""
        def row(name, **more):
            return {"path": "D:\\" + name, "name": name, "says": "新建", "there": True, "code": False, "list": False, "call": "", **more}
        files = [row(f"{n}.md") for n in "一二三四五六七"] + [row("a.py", code=True), row("b.py", code=True), row("移动 3 个文件", says="", list=True)]
        note = {"files": files, "undone": [{"text": "命令没跑成：make", "call": ""}], "check": [{"text": "一.md 里还有 “待补充”", "call": ""}], "more": 0}
        a, box = self.app, self.app.textbox
        for d in ({"note": {}}, {"note": note, "line": "p-2"}, {"note": note}):  # nothing to say; another conversation's; this one's
            a._on_daemon("delivery", {"line": "p-1", "turn": "t1", **d})
        self.pump(lambda: "交付单" in box.get("1.0", "end"))
        text = box.get("1.0", "end")
        self.assertEqual([x.strip() for x in text[text.index("交付单"):].strip().split("\n")],
                         ["交付单", *(f"{n}.md（新建）" for n in "一二三四五六"), "还有 2 个", "代码和脚本 2 个", "命令没跑成：make", "要核对：一.md 里还有 “待补充”"])
        self.assertEqual(text.count("交付单"), 1)
        opened = []
        a.client.delivered.side_effect = lambda line, turn, n: {"ok": True, "message": "", "path": files[n]["path"]} if n else {"ok": False, "message": "一.md 不在了。"}
        with mock.patch.object(opening, "open_file", lambda path: opened.append(path) or ""):
            for n in (1, 0):
                a._open_delivered("p-1", "t1", n)
        self.assertEqual(opened, ["D:\\二.md"])
        self.assertIn("delivered:p-1:t1:1", box.tag_names())
        self.pump(lambda: "不在了" in box.get("1.0", "end"))
        self.assertIn("（一.md 不在了。）", box.get("1.0", "end"))

    def test_the_minutes_of_a_meeting(self):
        """As plain words, between the step and what is said of them; not read aloud."""
        a, box = self.app, self.app.textbox
        self.send("写会议纪要")
        self.pump(until=lambda: a._turns)
        a._on_daemon("minutes", {"line": "p-1", "turn": "t1", "title": "周会", "text": "# 周会", "plain": "周会\n录音：周会.m4a，04:48。\n\n定下来的\n1. 开业定在 18 号（00:55）", "key": "k", "call": "c1"})
        a._on_daemon("text", {"line": "p-1", "turn": "t1", "text": "定了一件事。"})
        a._on_daemon("minutes", {"line": "p-2", "turn": "t1", "title": "别的", "text": "# 别的", "plain": "别处的会", "key": "k", "call": "c1"})  # another conversation's
        self.pump(until=lambda: "定了一件事" in box.get("1.0", "end"))
        text = box.get("1.0", "end").strip()
        self.assertTrue(text.endswith("会议纪要 周会\n录音：周会.m4a，04:48。\n\n定下来的\n1. 开业定在 18 号（00:55）\n定了一件事。"), text)
        self.assertEqual([c.args[0] for c in a.speaker.say.call_args_list if "开业" in str(c)], [])

    def test_which_cells(self):
        """Few of them stand under their file; many only as a count."""
        def row(name, n):
            return {"path": "D:\\" + name, "name": name, "says": f"改过：动了 {n} 格", "there": True, "code": False, "list": False, "call": "",
                    "told": {"says": f"动了 {n} 格", "rows": [{"at": f"B{i + 2}", "of": "房租，金额", "was": "1200", "now": "1500"} for i in range(n)], "more": 0}}
        a, box = self.app, self.app.textbox
        for turn, files in (("t1", [row("费用.xlsx", 1), row("工资.xlsx", 2)]), ("t2", [row("大.xlsx", 4)])):
            a._on_daemon("delivery", {"line": "p-1", "turn": turn, "note": {"files": files, "undone": [], "check": [], "more": 0}})
        self.pump(lambda: "大.xlsx" in box.get("1.0", "end"))
        self.assertEqual([x.strip() for x in box.get("1.0", "end").strip().split("\n") if x.strip()],
                         ["交付单", "费用.xlsx（改过：动了 1 格）", "B2（房租，金额）：1200 → 1500", "工资.xlsx（改过：动了 2 格）", "B2（房租，金额）：1200 → 1500", "B3（房租，金额）：1200 → 1500", "交付单", "大.xlsx（改过：动了 4 格）"])
        self.assertEqual(box.get(*box.tag_ranges("delivered:p-1:t1:1")), "工资.xlsx（改过：动了 2 格）")  # only its own line opens it

    def test_a_note_stands_under_its_own_answer(self):
        """A job that ends later gives the work before another note, which takes the place of the first."""
        def note(*names, undone=0, check=0):
            return {"files": [{"path": "D:\\" + n, "name": n, "says": "新建", "there": True, "code": False, "list": False, "call": ""} for n in names], "more": 0,
                    "undone": [{"text": f"没成 {k}", "call": ""} for k in range(undone)], "check": [{"text": f"看看 {k}", "call": ""} for k in range(check)]}
        def shown():
            return [x.strip() for x in box.get("1.0", "end").strip().split("\n")]
        def comes(turn, *names, **more):
            n = len(done)
            a._on_daemon("delivery", {"line": "p-1", "turn": turn, "note": note(*names, **more)})
            a.ui_q.put(("call", lambda: done.append(1)))
            self.pump(lambda: len(done) > n)
        def answered(words):
            a.ui_q.put(("append", words))
            self.pump(lambda: words in box.get("1.0", "end"))
        a, box, done = self.app, self.app.textbox, []
        self.send("第一件")
        self.pump(until=lambda: a._turns)
        answered("好了。")
        comes("t1", "一.md")
        first = shown()
        self.assertEqual(first[-2:], ["交付单", "一.md（新建）"])
        a.turn_open, a.state, a.splitter = True, appmod.BUSY, None
        self.send("第二件")  # it waits
        self.pump(until=lambda: "第二件" in box.get("1.0", "end"))
        answered("还有一句。")  # of the first
        a._on_daemon("done", {"line": "p-1", "status": "ok"})
        self.pump(until=lambda: len(a._turns) == 2)
        answered("第二件在做")
        comes("t1", "片子.mp4", "一.md", undone=8, check=7)
        text = shown()
        at = text.index("片子.mp4（新建）")
        self.assertEqual(text[at - 1:at + 16], ["交付单", "片子.mp4（新建）", "一.md（新建）", *(f"没成 {k}" for k in range(6)), "没做成的还有 2 件",
                                                *(f"要核对：看看 {k}" for k in range(6)), "要核对的还有 1 处"])
        self.assertEqual(text.count("交付单"), 1)
        self.assertLess(at, next(k for k, x in enumerate(text) if "第二件" in x))  # where the first stood
        self.assertEqual(text[-1], text[-1].replace("第二件在做", "") + "第二件在做")
        answered("，快好了")
        self.assertTrue(shown()[-1].endswith("第二件在做，快好了"), shown())  # its answer goes on in its own line
        tag = "delivered:p-1:t1:0"
        self.assertEqual(box.get(*box.tag_ranges(tag)), "片子.mp4（新建）")
        comes("t2", "二.md")
        self.assertEqual(shown()[-2:], ["交付单", "二.md（新建）"])

    def test_a_first_note_that_comes_late(self):
        """The next sentence was sent, or had been waiting, before the note was worked out."""
        a, box = self.app, self.app.textbox
        def note(n):
            return {"files": [{"path": "D:\\" + n, "name": n, "says": "新建", "there": True, "code": False, "list": False, "call": ""}], "undone": [], "check": [], "more": 0}
        def lines():
            return [x.strip() for x in box.get("1.0", "end").strip().split("\n")]
        self.send("第一件")
        self.pump(until=lambda: a._turns)
        a.ui_q.put(("append", "好了。"))
        a.turn_open, a.state, a.splitter = True, appmod.BUSY, None
        self.send("第二件")
        self.send("第三件")
        self.pump(until=lambda: "第三件" in box.get("1.0", "end"))
        a.ui_q.put(("append", "一句后来的。"))
        self.pump(until=lambda: "后来的" in box.get("1.0", "end"))
        a._on_daemon("done", {"line": "p-1", "status": "ok"})
        self.pump(until=lambda: len(a._turns) == 2)
        a._on_daemon("delivery", {"line": "p-1", "turn": "t1", "note": note("一.md")})
        self.pump(until=lambda: "交付单" in box.get("1.0", "end"))
        self.assertEqual(lines()[-4:], ["一句后来的。", "交付单", "一.md（新建）", "Claude …"])  # what was said in between stays in between
        a.turn_open, a.state = False, appmod.IDLE
        self.send("第四件")  # nothing in between: right after it
        self.pump(until=lambda: len(a._turns) == 3)
        a._on_daemon("delivery", {"line": "p-1", "turn": "t2", "note": note("二.md")})
        self.pump(until=lambda: "二.md" in box.get("1.0", "end"))
        self.assertEqual(lines()[-4:-2], ["交付单", "二.md（新建）"])
        self.assertIn("第四件", lines()[-2])

    def pump(self, until=None, secs=3.0):
        t = time.time()
        while True:
            self.app._drain_ui()
            self.app.root.update()
            if until is None or until() or time.time() - t > secs:
                return
            time.sleep(0.01)

    def send(self, text):
        box = self.app.typebox
        box._hint(False)
        box.text.insert("1.0", text)
        box.typed_at = time.monotonic()
        box._enter(SimpleNamespace(state=0))

    def tag_of(self, text):
        tb = self.app.textbox
        start = tb.search(text, "1.0", "end")
        return next((t for t in tb.tag_names(start) if t.startswith("turn:")), None)

    def test_a_sent_sentence_carries_its_turn(self):
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        self.assertEqual(self.tag_of("打开记事本"), "turn:p-1:t1")
        self.assertEqual(self.app._turns["turn:p-1:t1"], ("p-1", "t1", "打开记事本"))

    def test_queued_sentences_sent_together_share_the_turn(self):
        a = self.app
        a.turn_open, a.state, a.splitter = True, appmod.BUSY, None
        self.send("第一件事")
        self.send("第二件事\n第二行")  # Shift+Enter inside one message
        self.pump()
        a._on_daemon("done", {"line": "p-1", "status": "ok"})  # the line finished: the queue goes out as one turn
        self.pump(until=lambda: a._turns)
        a.client.say.assert_called_with("p-1", "第一件事\n第二件事\n第二行", mock.ANY)
        self.assertEqual(self.tag_of("第一件事"), "turn:p-1:t1")
        self.assertEqual(self.tag_of("第二件事"), "turn:p-1:t1")

    def test_a_sentence_still_in_the_queue_is_not_marked(self):
        a = self.app
        self.send("继续")
        self.pump(until=lambda: a._turns)
        a.turn_open, a.state = True, appmod.BUSY
        self.send("继续")  # the same words, waiting
        self.pump()
        a._mark_turn("p-1", "t9", ["继续"])
        tb = a.textbox
        last = tb.search("继续", "end", "1.0", backwards=True)
        self.assertNotIn("turn:p-1:t9", tb.tag_names(last))

    def test_from_here_rewinds_and_puts_the_sentence_back(self):
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        self.app._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: self.app.typebox.value())
        self.app.client.rewind.assert_called_with(line="p-1", turn="t1")
        self.assertEqual(self.app.typebox.value(), "打开记事本")
        self.app.speaker.say.assert_called_with("撤回到「打开记事本」之前。")

    def test_a_refused_rewind_leaves_the_box_alone(self):
        self.app.client.rewind.return_value = {"ok": False, "message": "正在回答，先打断再撤回。"}
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        self.app._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: "先打断再撤回" in self.app.textbox.get("1.0", "end"))
        self.assertIn("先打断再撤回", self.app.textbox.get("1.0", "end"))
        self.assertEqual(self.app.typebox.value(), "")

    def test_the_rewound_event_marks_the_transcript(self):
        self.app._on_daemon("rewound", {"line": "p-1", "turn": "t1", "text": "打开记事本"})
        self.pump(until=lambda: "撤回到" in self.app.textbox.get("1.0", "end"))
        self.assertIn("撤回到「打开记事本」之前", self.app.textbox.get("1.0", "end"))

    def test_saying_or_typing_rewind_goes_back_one_and_fills_the_box(self):
        for t in ["撤回上一句", "回到上一句", "退回上一句"]:
            self.assertEqual(fixed_phrase(t), "rewind_last", t)
        self.assertEqual(fixed_phrase("撤销排队"), "cancel_queue")
        self.send("撤回上一句")
        self.pump(until=lambda: self.app.typebox.value())
        self.app.client.rewind.assert_called_with(line="p-1", steps=1)
        self.assertFalse(self.app.client.phrase.called)
        self.assertFalse(self.app.client.say.called)
        self.assertEqual(self.app.typebox.value(), "打开记事本")

    def test_a_box_you_typed_in_is_kept(self):
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        box = self.app.typebox
        box._hint(False)
        box.text.insert("1.0", "改成打开画图")
        self.app._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: "没放进去" in self.app.textbox.get("1.0", "end"))
        self.assertEqual(box.value(), "改成打开画图")

    def test_one_rewind_at_a_time(self):
        gate = threading.Event()
        self.app.client.rewind.side_effect = lambda **k: (gate.wait(5), {"ok": True, "message": "", "text": "x"})[1]
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        self.app._rewind_to("turn:p-1:t1")
        self.app._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: "还没完成" in self.app.textbox.get("1.0", "end"))
        self.assertIn("上一次撤回还没完成", self.app.textbox.get("1.0", "end"))
        self.app.speaker.say.assert_any_call("上一次撤回还没完成。")
        gate.set()
        self.pump(until=lambda: not self.app._rewinding)
        self.assertEqual(self.app.client.rewind.call_count, 1)

    def test_a_second_rewind_replaces_the_sentence_the_first_put_back(self):
        a = self.app
        a.client.rewind.side_effect = [{"ok": True, "message": "", "text": "二"}, {"ok": True, "message": "", "text": "一"}]
        a._start_rewind("p-1", "", steps=1)
        self.pump(until=lambda: a.typebox.value() == "二")
        a._start_rewind("p-1", "", steps=1)
        self.pump(until=lambda: a.typebox.value() == "一")
        self.assertEqual(a.typebox.value(), "一")

    def test_another_lines_sentence_while_this_line_works_stays_put(self):
        a = self.app
        self.send("打开记事本")
        self.pump(until=lambda: a._turns)
        a.client.active = "manager"
        a.turn_open, a.state = True, appmod.BUSY  # the manager is answering
        a._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: "另一条线上" in a.textbox.get("1.0", "end"))
        a.client.switch.assert_not_called()
        self.assertEqual(a.typebox.value(), "")

    def test_rewinding_another_line_makes_it_active(self):
        self.send("打开记事本")
        self.pump(until=lambda: self.app._turns)
        self.app.turn_open, self.app.state = False, appmod.IDLE  # that turn is over
        self.app.client.active = "manager"
        self.app._rewind_to("turn:p-1:t1")
        self.pump(until=lambda: self.app.typebox.value())
        self.app.client.switch.assert_called_with("p-1")


if __name__ == "__main__":
    unittest.main()
