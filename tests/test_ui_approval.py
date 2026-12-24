"""Answering a request without speaking: during a yes/no request the send key and the 静音 button mean 可以 (the
talk key and the left button mean 不行); otherwise they still mute. The card has buttons of its own. The window is built
hidden; no daemon, microphone or model is used."""
import time
import tkinter as tk
import unittest
from unittest import mock

from voiceclaude import app as appmod, config


class ApprovalKeyTests(unittest.TestCase):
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
        a.speaker, a.player = mock.Mock(quiet=False), mock.Mock()
        a.endpointer, a.answer_endpointer = mock.Mock(active=False), mock.Mock(active=False)
        a.TOO_SOON = 0  # these click at once

    def tearDown(self):
        for p in self.patches:
            p.stop()
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def pump(self):
        for _ in range(200):
            try:
                item = self.app.ui_q.get_nowait()
            except Exception:
                break
            if item[0] == "note":
                self.app._handle_note(item[1])
            elif item[0] == "line":
                self.app._handle_line(item[1], item[2])
            elif item[0] == "status":
                self.app._status_raw = item[1]
            elif item[0] == "call":
                item[1]()
        self.app._tick_ui()
        self.app.root.update()

    def ask(self, kind="approve", request="r1", line="p-1", question="打开记事本，可以吗？", **more):
        """A request as the service sends it."""
        self.app._on_daemon("ask", {"request": request, "line": line, "question": question, "kind": kind, **more})
        self.pump()
        self.assertIsNotNone(self.app.card)
        self.read_out()

    def read_out(self):
        """The question whose turn it is has been heard: a key counts from then on."""
        self.until(lambda: self.app.approval is None or self.app.approval.begun)

    def answer(self) -> tuple:
        """What the service got: (request, yes, words), and 都允许 / the options where there are any."""
        self.until(lambda: self.app.client.answer.called)
        call = self.app.client.answer.call_args
        self.app.client.answer.reset_mock()
        self.pump()
        return call.args + tuple(v for v in call.kwargs.values() if v)

    def press(self, words):
        """A button of the card."""
        next(b for b in self.app.card.buttons if b.cget("text") == words).invoke()

    def footnote(self):
        return self.app.answered[-1].footnote if self.app.answered else None

    def test_send_key_approves(self):
        self.ask()
        self.assertEqual(self.app.btn_mute.cget("text"), "可以")
        self.app._toggle_mute()  # what the send key's single tap calls
        self.assertEqual(self.answer(), ("r1", True, ""))
        self.assertIsNone(self.app.card)
        self.assertEqual(self.footnote(), "你按了右 Alt，算可以")
        self.assertFalse(self.app.muted)
        self.assertEqual(self.app.btn_mute.cget("text"), "静音")

    def test_button_approves_then_mutes_again(self):
        self.ask()
        self.app.btn_mute.invoke()
        self.assertEqual(self.answer(), ("r1", True, ""))
        self.assertEqual(self.footnote(), "你点了「可以」")
        self.app.btn_mute.invoke()
        self.assertTrue(self.app.muted)

    def test_the_second_click_of_two(self):
        """It is no yes to the question that comes when the first is answered."""
        self.app.TOO_SOON = 60  # (a window takes its time here)
        self.ask()
        self.press("可以")
        self.assertFalse(self.app.client.answer.called)
        self.app.card.buttons[-1].invoke()  # 不行 is one at any time
        self.assertEqual(self.answer(), ("r1", False, ""))

    def test_a_click_on_yes_gives_the_focus_back_before_answering(self):
        back, order = [], []
        self.app.client.answer.side_effect = lambda *a, **k: order.append("answer") or {"ok": True}
        with mock.patch.object(appmod, "foreground_outside", lambda root: 4242), \
                mock.patch.object(appmod, "bring_back", lambda h: (back.append(h), order.append("back"))):
            self.ask()
            self.app.btn_mute.invoke()
            self.answer()
            self.ask(request="r2")
            self.press("可以")  # the card's own button does the same
            self.answer()
        self.assertEqual(back, [4242, 4242])
        self.assertEqual(order, ["back", "answer"] * 2)

    def test_the_send_key_does_not_move_the_focus(self):
        back = []
        with mock.patch.object(appmod, "foreground_outside", lambda root: 4242), \
                mock.patch.object(appmod, "bring_back", back.append):
            self.ask()
            self.app._toggle_mute()
            self.answer()
        self.assertEqual(back, [])

    def test_a_request_the_service_no_longer_waits_for(self):
        """What asked was stopped or closed: its card goes, and the next request is asked, not refused by itself."""
        a = self.app
        self.ask(question="删掉它？")
        self.ask(request="r2", question="再问一次？")
        self.assertEqual(a.approval.question, "删掉它？")
        a._on_daemon("ask_closed", {"request": "r1"})
        self.pump()
        self.assertEqual((a.approval.question, a.card_info["ask"].id), ("再问一次？", "r2"))
        self.assertEqual(self.footnote(), "不用回答了")
        self.read_out()
        self.assertFalse(a.client.answer.called)
        a._toggle_mute()
        self.assertEqual(self.answer(), ("r2", True, ""))
        self.assertEqual((a.asks, a.approval, a.card), ({}, None, None))

    def until(self, what):
        for _ in range(1500):
            self.pump()
            if what():
                return
            time.sleep(0.01)
        self.fail("it did not happen")

    def test_talk_key_still_says_no(self):
        self.ask()
        self.app._on_tap()
        self.assertEqual(self.answer(), ("r1", False, ""))
        self.assertEqual(self.footnote(), "你按了右 Ctrl，算不行")

    def test_a_free_text_question_keeps_the_mute_key(self):
        self.ask(kind="question")
        self.assertNotEqual(self.app.btn_mute.cget("text"), "可以")
        self.app._toggle_mute()
        self.assertTrue(self.app.muted)
        self.assertFalse(self.app.client.answer.called)  # still waiting for your words
        self.press("跳过")
        self.assertEqual(self.answer(), ("r1", False, ""))
        self.assertEqual(self.footnote(), "你跳过了")

    def test_a_plan(self):
        for words in ("就这么做", "算了"):
            self.ask("question", request=words, question="把 214 个文件按月份分好。这样做吗？", detail="1. 看\n2. 移动", action="plan")
            self.assertEqual([b.cget("text") for b in self.app.card.buttons], ["就这么做", "算了"])
            self.press(words)
            self.assertEqual((self.answer(), self.footnote()), ((words, True, words), f"你答：{words}"))
        self.ask("question", question="这样做吗？", action="plan")
        self.assertEqual(self.app.btn_mute.cget("text"), "就这么做")  # what its key says as well
        self.app._toggle_mute("button")
        self.assertEqual((self.answer(), self.app.muted), (("r1", True, "就这么做"), False))
        self.assertNotEqual(self.app.btn_mute.cget("text"), "就这么做")

    def test_the_card_waits_without_a_countdown_unless_the_question_runs_out(self):
        self.ask(seconds=60)
        self.assertRegex(self.app.card.count.cget("text"), r"^\d+ 秒后算不行$")
        self.app._on_daemon("ask_closed", {"request": "r1"})
        self.pump()
        self.assertEqual(self.footnote(), "没有回答，算不行")
        self.ask(request="r2")
        self.assertEqual(self.app.card.count.cget("text"), "")

    def test_the_third_answer_covers_what_comes_next(self):
        self.ask(always="「work」里的都允许")
        self.press("「work」里的都允许")
        self.assertEqual(self.answer(), ("r1", True, "", True))
        self.assertEqual(self.footnote(), "你点了：「work」里的都允许")

    def test_options_have_numbers_to_click(self):
        a = self.app
        self.ask(kind="choose", question="用哪种？", options=["红：热烈", "蓝", "绿"])
        self.assertIn("1. 红：热烈\n2. 蓝\n3. 绿", a.card.text.get("1.0", "end"))
        self.press("2")
        self.assertEqual(self.answer(), ("r1", True, "", [1]))
        self.assertEqual(self.footnote(), "你选了：蓝")
        self.ask(kind="choose", request="r2", question="要哪些？", options=["红", "蓝", "绿"], many=True)
        self.press("确定")  # nothing is chosen yet
        self.press("3")
        self.press("1")
        self.press("2")
        self.press("2")
        self.press("确定")
        self.assertEqual(self.answer(), ("r2", True, "", [0, 2]))

    def test_one_of_another_conversation_keeps_its_card_and_gives_the_window_back(self):
        a = self.app
        self.ask(line="p-2", line_name="Atlas")
        self.assertIn("Atlas 在等你", a.status_var.get())
        self.assertEqual(a.card.title.cget("text"), "后台的 Atlas 申请 · 打开程序")
        a._tick_asks(time.monotonic() + a.ASK_SECONDS + 1)
        self.pump()
        self.assertEqual((a.state, a.approval, a.card is not None), (appmod.IDLE, None, True))
        self.assertEqual((a.btn_tap.cget("text"), a.btn_mute.cget("text")), ("说一段", "静音"))
        a.client.say.return_value = {"ok": True}
        self.assertTrue(a._submit_typed("另一件事"))  # typed now, it is a message for the conversation in front
        self.until(lambda: a.client.say.called)
        self.assertIsNotNone(a.card)
        self.press("不行")
        self.assertEqual(self.answer(), ("r1", False, ""))
        self.assertEqual((self.footnote(), a.card), ("你点了「不行」", None))


if __name__ == "__main__":
    unittest.main()
