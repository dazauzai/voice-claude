"""The text box under the transcript: typed text goes where spoken text goes (a new turn, the queue, fixed phrases,
answers to a request card), Enter sends, Shift+Enter is a new line. The window is built hidden; no daemon,
microphone or model is used."""
import time
import tkinter as tk
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

from voiceclaude import app as appmod, config


class TypeBoxTests(unittest.TestCase):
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
        a.client.phrase.return_value = {"ok": True, "spoken": ""}
        a.speaker, a.player = mock.Mock(quiet=False), mock.Mock()
        a.endpointer, a.answer_endpointer = mock.Mock(active=False), mock.Mock(active=False)
        a.ANSWER_GRACE = 0.0  # the tests type at machine speed; test_an_answer_begun_at_once_is_not_one sets it back

    def tearDown(self):
        for p in self.patches:
            p.stop()
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def pump(self):
        self.app._drain_ui()  # what the window does every 50 ms
        self.app.root.update()

    def wait_for(self, cond, secs=15.0):
        t = time.time()
        while time.time() - t < secs:
            if cond():
                return True
            time.sleep(0.01)
        return False

    def type_and_enter(self, text, typed=True):
        box = self.app.typebox
        box._hint(False)
        box.text.insert("1.0", text)
        if typed:  # as the keys you press would
            box.typed_at = box.began_at = time.monotonic()
        return box._enter(SimpleNamespace(state=0))

    def transcript(self):
        return self.app.textbox.get("1.0", "end")

    def test_typed_text_starts_a_turn(self):
        self.assertEqual(self.type_and_enter("帮我看一下 README"), "break")
        self.assertTrue(self.wait_for(lambda: self.app.client.say.called))
        self.app.client.say.assert_called_with("p-1", "帮我看一下 README", mock.ANY)
        self.assertEqual(self.app.typebox.value(), "")  # taken: the box is empty again
        self.assertTrue(self.app.turn_open)
        self.pump()
        self.assertIn("帮我看一下 README", self.transcript())

    def test_typed_text_waits_in_the_queue_while_it_answers(self):
        self.app.turn_open = True
        self.app.state = appmod.BUSY
        self.type_and_enter("还有一件事")
        self.assertEqual(self.app.queued, ["还有一件事"])
        self.assertFalse(self.app.client.say.called)

    def test_fixed_phrases_work_typed_too(self):
        self.type_and_enter("回到总机")
        self.assertTrue(self.wait_for(lambda: self.app.client.phrase.called))
        self.app.client.phrase.assert_called_with("back_to_manager")
        self.assertFalse(self.app.client.say.called)

    def test_reading_out_new_conversations_and_files_put_back(self):
        a = self.app
        self.type_and_enter("关掉朗读")
        self.assertEqual((a.cfg.read_aloud, a.speaker.quiet), (False, True))
        self.type_and_enter("打开朗读")
        self.assertEqual((a.cfg.read_aloud, a.speaker.quiet), (True, False))
        a.speaker.say.assert_called_with("朗读打开了。")
        a.client.create_chat.return_value = {"ok": True, "line": "chat-1"}
        a.client.rollback_diffs.return_value = {"ok": True, "message": "恢复 1 个文件。"}
        self.type_and_enter("新对话")
        self.assertTrue(self.wait_for(lambda: a.client.create_chat.called))
        self.type_and_enter("把文件改回去")
        self.assertTrue(self.wait_for(lambda: a.client.rollback_diffs.called))
        a.client.rollback_diffs.assert_called_with("p-1", what="edits")
        self.assertTrue(self.wait_for(lambda: mock.call("恢复 1 个文件。") in a.speaker.say.call_args_list))
        self.assertFalse(a.client.say.called)

    def test_which_cells_became_other_ones(self):
        a = self.app
        a.turn_open, a._turn_id = True, "t-1"
        a._on_daemon("diff", {"line": "p-1", "turn": "t-1", "turn_id": "t-1", "id": "d-1", "path": r"C:\x\费用.xlsx", "action": "edit", "name": "", "diff": "--- a/费用.xlsx\n+++ b/费用.xlsx\n-| 2 | 1200 |\n+| 2 | 1500 |",
                              "told": {"says": "动了 1 格", "rows": [{"at": "B2", "of": "房租，金额", "was": "1200", "now": "1500"}], "more": 0}})
        self.pump()
        self.assertIn("± 修改 费用.xlsx：动了 1 格  [查看 Diff / 回滚]", a.textbox.get("1.0", "end"))
        a._show_diff_viewer("diff_1")
        win = next(w for w in a.root.winfo_children() if isinstance(w, tk.Toplevel) and "费用.xlsx" in w.title())
        text = next(w for w in win.winfo_children() if isinstance(w, tk.Text))
        self.assertTrue(text.get("1.0", "end").startswith("动了 1 格：\n- B2（房租，金额）：1200 → 1500\n\n--- a/费用.xlsx\n"))
        self.assertEqual(text.get(*text.tag_ranges("del")).strip(), "-| 2 | 1200 |")
        win.destroy()
        for n, (yours, first) in enumerate((("perhaps", "分不清是谁改的，里面可能有你自己存的\n\n动了 1 格："), ("after", "动了 1 格：")), 2):  # you had it open too
            a._on_daemon("diff", {"line": "p-1", "turn": "t-1", "turn_id": "t-1", "id": f"d-{n}", "path": rf"C:\x\{n}月.xlsx", "action": "edit", "name": "", "diff": "-| 2 | 1200 |", "yours": yours,
                                  "told": {"says": "动了 1 格", "rows": [{"at": "B2", "of": "房租，金额", "was": "1200", "now": "1500"}], "more": 0}})
            self.pump()
            a._show_diff_viewer(f"diff_{n}")
            win = next(w for w in a.root.winfo_children() if isinstance(w, tk.Toplevel) and f"{n}月.xlsx" in w.title())
            text = next(w for w in win.winfo_children() if isinstance(w, tk.Text))
            self.assertTrue(text.get("1.0", "end").startswith(first), text.get("1.0", "end"))
            win.destroy()

    def test_files_that_were_moved(self):
        a = self.app
        a.turn_open, a._turn_id = True, "t-1"
        a._on_daemon("diff", {"line": "p-1", "turn": "t-1", "turn_id": "t-1", "id": "d-1", "path": r"C:\x\下载", "action": "move", "name": "移动 37 个文件", "diff": "C:\\x\\下载\n→ 图片（新建，37 个）\n  - a.jpg"})
        self.pump()
        self.assertIn("± 移动 37 个文件  [清单 / 放回原处]", a.textbox.get("1.0", "end"))
        a.turn_open = False
        a._show_diff_viewer("diff_1")
        win = next(w for w in a.root.winfo_children() if isinstance(w, tk.Toplevel) and w.title() == "移动 37 个文件")
        parts = [w for f in win.winfo_children() for w in (f, *f.winfo_children())]
        text, button = next(w for w in parts if isinstance(w, tk.Text)), next(w for w in parts if isinstance(w, tk.Button))
        self.assertEqual((button.cget("text"), text.tag_ranges("del")), ("放回原处", ()))
        a.client.rollback_diffs.return_value = {"ok": True, "message": "37 个文件放回了原处。"}
        button.invoke()
        self.assertTrue(self.wait_for(lambda: (self.pump(), button.cget("text") == "已放回")[1]))
        a.client.rollback_diffs.assert_called_with(line="p-1", turn_id="t-1")
        win.destroy()
        a.client.rollback_diffs.reset_mock()
        self.type_and_enter("放回原处")
        self.assertTrue(self.wait_for(lambda: a.client.rollback_diffs.called))
        a.client.rollback_diffs.assert_called_with("p-1", what="moves")
        self.assertTrue(self.wait_for(lambda: mock.call("37 个文件放回了原处。") in a.speaker.say.call_args_list))
        self.assertFalse(a.client.say.called)

    def ask(self, kind="approve", **more):
        """A request as the service sends it; its answer lands in what this returns."""
        out = {}
        self.app.client.answer.side_effect = lambda request, yes, text="", **how: out.update(answer=(yes, text)) or {"ok": True}
        self.app._on_daemon("ask", {"request": uuid.uuid4().hex, "line": "p-1", "question": "打开记事本，可以吗？", "kind": kind, **more})
        self.pump()
        self.assertIsNotNone(self.app.card)
        time.sleep(0.05)  # what is typed next comes strictly after the card, even on a 15.6 ms Windows clock
        return out

    def test_a_typed_yes_or_no_answers_the_request(self):
        out = self.ask()
        self.type_and_enter("可以")
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, ""))
        self.pump()
        self.assertEqual(self.app.answered[-1].footnote, "你输入：可以")
        out = self.ask()
        self.type_and_enter("嗯，不行")
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (False, ""))
        self.pump()
        self.assertEqual(self.app.answered[-1].footnote, "你输入：嗯，不行")

    def test_a_typed_no_takes_its_words_along_and_a_typed_always_covers_more(self):
        out = self.ask()
        self.type_and_enter("不行，改成打开画图")
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (False, "不行，改成打开画图"))
        out = self.ask(always="打开程序都允许")
        self.type_and_enter("以后都允许")
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual((out["answer"], self.app.client.answer.call_args.kwargs["always"]), ((True, ""), True))

    def test_an_unclear_typed_answer_asks_again_and_stays_in_the_box(self):
        out = self.ask()
        self.type_and_enter("顺便把 README 也更新一下")
        self.assertFalse(out)  # still waiting
        self.assertIn("可以」或「不行", self.app.card_info["override"])
        self.assertEqual(self.app.typebox.value(), "顺便把 README 也更新一下")  # not lost
        self.pump()
        self.assertNotIn("顺便把 README", self.transcript())
        self.app._on_tap()

    def edit_box(self, text):
        """Change the box's text the way typing does, and let <<Modified>> arrive."""
        box = self.app.typebox
        box._hint(False)
        box.text.delete("1.0", "end")
        self.pump()
        if text:
            box.text.insert("1.0", text)
            self.pump()

    def test_text_typed_before_the_card_is_not_an_answer(self):
        box = self.app.typebox
        self.edit_box("好的")
        time.sleep(0.05)
        out = self.ask()
        box._enter(SimpleNamespace(state=0))
        self.assertFalse(out)
        self.assertEqual(box.value(), "好的")
        self.assertIn("先回答申请", self.app.card_info["override"])
        self.edit_box("可以")  # cleared and typed after the card came up: now it is the answer
        box._enter(SimpleNamespace(state=0))
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, ""))

    def test_a_message_begun_before_the_card_and_finished_after_is_not_an_answer(self):
        box = self.app.typebox
        self.edit_box("等它跑完再")
        time.sleep(0.05)
        out = self.ask()
        box.text.insert("end", "提交")
        self.pump()
        box._enter(SimpleNamespace(state=0))
        self.assertFalse(out)  # not taken as 不行
        self.assertEqual(box.value(), "等它跑完再提交")
        self.app._on_tap()

    def test_an_answer_begun_at_once_is_not_one(self):
        self.app.ANSWER_GRACE = 60.0  # a busy machine takes seconds to put the card up
        out = self.ask()
        self.type_and_enter("可以")  # too soon after the card: it was on its way for something else
        self.assertFalse(out)
        self.assertEqual(self.app.typebox.value(), "可以")
        self.app._on_tap()

    def test_text_still_in_the_input_method_must_be_cleared_first(self):
        box = self.app.typebox
        self.assertIs(box.composing(), False)  # nothing is being composed in a hidden test window
        self.edit_box("")  # you are in the box; the input method has not put anything in yet
        with mock.patch.object(box, "composing", return_value=True):
            out = self.ask()
        box.text.insert("1.0", "可以")  # ... now it commits what was being composed when the card came up
        self.pump()
        box._enter(SimpleNamespace(state=0))
        self.assertFalse(out)
        self.edit_box("")
        self.edit_box("可以")  # cleared, then typed: an answer
        box._enter(SimpleNamespace(state=0))
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, ""))

    def test_the_grace_counts_from_when_the_input_method_began(self):
        self.app.ANSWER_GRACE = 60.0  # a busy machine takes seconds to put the card up
        box = self.app.typebox
        self.edit_box("")
        out = self.ask()
        t0 = self.app.card_info["started"]
        with mock.patch("time.monotonic", return_value=t0 + 0.1), mock.patch.object(box, "composing", return_value=True):
            box.poll()  # what the card's tick does: composing began right after the card came up
        with mock.patch("time.monotonic", return_value=t0 + 1.5):  # ... and is committed well after the grace
            box.text.insert("1.0", "可以")
            self.pump()
        box._enter(SimpleNamespace(state=0))
        self.assertFalse(out)  # begun within the grace: refused
        self.app._on_tap()

    def test_a_composition_given_up_does_not_count_later(self):
        box = self.app.typebox
        self.edit_box("")
        with mock.patch("time.monotonic", return_value=100.0), mock.patch.object(box, "composing", return_value=True):
            box.poll()  # pinyin begun ...
        with mock.patch.object(box, "composing", return_value=False):
            box.poll()  # ... and given up with Esc: nothing reached the box
        with mock.patch("time.monotonic", return_value=200.0):
            box.text.insert("1.0", "可以")
            self.pump()
        self.assertEqual(box.began_at, 200.0)

    def test_a_late_failure_leaves_a_newer_turn_open(self):
        a = self.app
        with a.lock:
            old = a._begin_turn(["继续"])
            a._begin_turn(["继续"])  # you said it again while the first send was still waiting
        a._say_failed(old, "没发出去：timed out", "这句没有发出去")
        self.assertTrue(a.turn_open)
        self.assertNotIn(mock.call("这句没有发出去"), a.speaker.say.call_args_list)  # what you said since did go out
        self.pump()
        self.assertIn("（前面那句没有发出去：timed out）", self.transcript())

    def test_a_composition_given_up_while_the_card_is_up_counts_as_clearing(self):
        box = self.app.typebox
        self.edit_box("")
        with mock.patch.object(box, "composing", return_value=True):
            out = self.ask()  # composing when the card came up
            box.poll()
        with mock.patch.object(box, "composing", return_value=False):
            box.poll()  # Esc: nothing reached the box
        self.edit_box("可以")
        box._enter(SimpleNamespace(state=0))
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, ""))

    def test_a_quit_the_service_turns_down_lets_the_window_go_on(self):
        a = self.app
        a._quit_requested = True
        a._quit_turned_down()
        self.assertFalse(a._quit_requested)
        self.pump()
        self.assertIn("没有退出", self.transcript())

    def test_a_line_switch_drops_what_was_queued_for_the_old_line(self):
        a = self.app
        a.turn_open, a.state, a.turn_line = True, appmod.BUSY, "p-1"
        self.type_and_enter("顺便把 README 也更新一下")
        self.assertEqual(a.queued, ["顺便把 README 也更新一下"])
        a._on_line({"line": "manager", "active": True})
        self.assertEqual(a.queued, [])
        self.pump()
        self.assertIn("撤销了排队的 1 句", self.transcript())

    def test_a_reply_meant_for_the_line_does_not_answer_the_card(self):
        out = self.ask()
        self.type_and_enter("好的")  # e.g. composed for Claude's question just as a background card came up
        self.assertFalse(out)
        self.assertEqual(self.app.typebox.value(), "好的")
        self.app._on_tap()

    def test_writing_over_old_text_after_the_card_answers_it(self):
        box = self.app.typebox
        self.edit_box("好的")
        time.sleep(0.05)
        out = self.ask()
        box.text.delete("1.0", "end")
        box.text.insert("1.0", "可以")  # select all, type over: never empty in between
        self.pump()
        box._enter(SimpleNamespace(state=0))
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, ""))

    def test_what_waited_for_a_rewind_goes_out_after_a_card(self):
        a = self.app
        a._rewinding = True
        self.type_and_enter("改成用迭代")
        self.assertEqual(a.queued, ["改成用迭代"])
        out = self.ask()
        a._rewound_here({"ok": True, "message": "", "text": "三"}, "三")  # the rewind ends while the card is up
        self.assertFalse(a.client.say.called)
        a._toggle_mute()
        self.assertTrue(self.wait_for(lambda: a.client.say.called))
        a.client.say.assert_called_with("p-1", "改成用迭代", mock.ANY)

    def test_a_new_sentence_goes_after_what_still_waits(self):
        a = self.app
        a.queued = ["改成用迭代"]  # left over from a rewind
        self.type_and_enter("再加个测试")
        self.assertTrue(self.wait_for(lambda: a.client.say.called))
        a.client.say.assert_called_with("p-1", "改成用迭代\n再加个测试", mock.ANY)

    def test_send_now_waits_for_a_rewind(self):
        a = self.app
        a._rewinding = True
        a.queued = ["改成用迭代"]
        a._on_send_now()
        self.assertEqual(a.queued, ["改成用迭代"])
        a.speaker.say.assert_called_with("撤回完成后马上发。")

    def test_typing_while_a_rewind_runs_waits_for_it(self):
        a = self.app
        a._rewinding = True
        self.type_and_enter("打开画图")
        self.assertEqual(a.queued, ["打开画图"])
        self.assertEqual(a.typebox.value(), "")  # taken: shown as queued
        self.assertFalse(a.client.say.called)
        a._rewound_here({"ok": True, "message": "", "text": "打开记事本"}, "打开记事本")
        self.assertTrue(self.wait_for(lambda: a.client.say.called))
        a.client.say.assert_called_with("p-1", "打开画图", mock.ANY)
        self.assertEqual(a.typebox.value(), "")  # the old sentence does not come back over what you said meanwhile

    def test_a_typed_answer_to_a_question_is_the_whole_sentence(self):
        out = self.ask(kind="question")
        self.type_and_enter("叫它 测试二")
        self.assertTrue(self.wait_for(lambda: out))
        self.assertEqual(out["answer"], (True, "叫它 测试二"))
        self.pump()
        self.assertEqual(self.app.answered[-1].footnote, "你输入：叫它 测试二")

    def test_a_refused_send_ends_the_turn(self):
        self.app.client.say.return_value = {"ok": False, "message": "Claude 正在重启，请稍后再说一遍"}
        self.type_and_enter("继续")
        self.assertTrue(self.wait_for(lambda: not self.app.turn_open))
        self.app.speaker.say.assert_called_with("Claude 正在重启，请稍后再说一遍")

    def test_not_taken_while_not_connected(self):
        self.app.ready = False
        self.type_and_enter("你好")
        self.assertEqual(self.app.typebox.value(), "你好")  # kept for later
        self.assertFalse(self.app.client.say.called)

    def test_shift_enter_is_a_new_line_and_the_hint_shows_when_empty(self):
        box = self.app.typebox
        self.assertTrue(box.hinting)
        self.assertEqual(box.value(), "")
        self.assertEqual(box.text.get("1.0", "end-1c"), box.HINT)
        box._hint(False)
        self.assertIsNone(box._enter(SimpleNamespace(state=0x0001)))  # Shift held: Tk inserts the new line
        self.assertEqual(self.app.client.say.call_count, 0)

    def test_undo_does_not_bring_the_hint_back(self):
        box = self.app.typebox
        box._hint(False)
        try:
            box.text.edit_undo()
        except tk.TclError:
            pass  # nothing to undo
        self.assertEqual(box.text.get("1.0", "end-1c"), "")


if __name__ == "__main__":
    unittest.main()
