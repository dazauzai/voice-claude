"""Reading out: a new message of yours drops whatever of the old reply is still being read, so the reading starts
with the new reply instead of queueing behind the old one. The window is built hidden; no daemon, microphone or
model is used."""
import time
import tkinter as tk
import unittest
from unittest import mock

from voiceclaude import app as appmod, config


def until(pred, seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not pred():
        time.sleep(0.01)
    return bool(pred())


class FakeSpeaker:
    """Like the real one for what matters here: stop() drops what was said but not yet read out."""
    quiet = loading = False

    def __init__(self):
        self.said, self.stops = [], 0

    def say(self, text, unless=None, how=None):
        self.said.append(text)
        if how:
            how("begins")

    def stop(self):
        self.stops += 1
        self.said.clear()

    def idle(self):
        return not self.said

    def stuck(self, after=60.0):
        return False

    def replace_player(self, p):
        pass

    def warm(self):
        pass


class ReadingTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(config, "save", lambda *a, **k: None),
                        mock.patch.object(appmod.audio, "tone", lambda *a, **k: None)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        try:
            self.app = appmod.App(config.Config())
            self.app._build_window()
        except tk.TclError as e:  # no display
            self.skipTest(f"no display: {e}")
        self.app.root.withdraw()
        a = self.app
        a.ready = True
        a.client = mock.Mock(connected=True, active="p-1")
        a.client.say.return_value = {"ok": True, "turn": "t1"}
        a.speaker, a.player, a.answer_endpointer = FakeSpeaker(), mock.Mock(), mock.Mock()
        a.endpointer = mock.Mock(active=False)
        a.turn_line = "p-1"

    def tearDown(self):
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def test_what_you_said_while_it_answered_drops_the_rest_of_that_answer(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a.speaker.stops = 0
        a._on_daemon("text", {"line": "p-1", "text": "第一句。第二句。第三句还没"})
        self.assertEqual(a.speaker.said, ["第一句。", "第二句。"])
        with a.lock:
            a._route("换个问题")  # said while the line was still answering: queued
        self.assertEqual(a.queued, ["换个问题"])
        a._on_daemon("done", {"line": "p-1", "status": "ok"})
        self.assertEqual(a.speaker.said, [])  # the unfinished rest is shown, not read; the rest dropped
        self.assertEqual(a.speaker.stops, 1)
        self.assertTrue(a.turn_open)  # the new turn is open
        self.assertEqual(a.queued, [])

    def test_the_line_hears_that_words_wait(self):
        """And that they do not any more. A turn that ended for them goes on also when there are none left."""
        a = self.app
        with a.lock:
            turn = a._begin_turn().turn
        a._tick_words()
        a.client.words_wait.assert_not_called()
        with a.lock:
            a._route("对了，标题用红色")
        a._tick_words()
        a._tick_words()
        self.assertTrue(until(lambda: a.client.words_wait.call_args_list == [mock.call("p-1", turn)]))
        with a.lock:
            a._cancel_queue()
        a._tick_words()
        self.assertTrue(until(lambda: a.client.words_wait.call_args_list[1:] == [mock.call("p-1", "")]))
        a._on_daemon("done", {"line": "p-1", "status": "ok", "goes_on": True})  # it had stopped for them in that moment
        self.assertTrue(until(lambda: a.client.say.call_count == 1))
        self.assertEqual(a.client.say.call_args.args[:2], ("p-1", "（接着做）"))
        self.assertTrue(a.turn_open)

    def test_a_new_question_stops_the_old_reply_being_read(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a._on_daemon("text", {"line": "p-1", "text": "很长的回答。还在念。"})
        a._on_daemon("done", {"line": "p-1", "status": "ok"})
        self.assertEqual(a.speaker.said, ["很长的回答。", "还在念。"])  # still reading it out
        with a.lock:
            out = a._route("新的问题")
        self.assertEqual((out.line, out.parts), ("p-1", ["新的问题"]))
        self.assertEqual(a.speaker.said, [])
        self.assertTrue(a.turn_open)

    def test_the_board_phrase_is_the_windows_and_never_reaches_the_line(self):
        """打开白板 / 白板过来 are done by the window itself: nothing is sent or queued for the model, so it cannot
        call open_board a second time for the same words."""
        a = self.app
        from voiceclaude import board_window
        a.client.board_of.return_value = {"ok": True, "project": "p-1", "name": "论文"}
        with mock.patch.object(board_window, "open_board") as opened:
            with a.lock:
                self.assertIsNone(a._route("打开白板"))
                self.assertIsNone(a._route("白板过来"))
            a._drain_ui()
        self.assertEqual(opened.call_count, 2)  # idempotent inside: an open board only comes to the front
        self.assertEqual(a.queued, [])
        self.assertFalse(a.turn_open)
        a.client.say.assert_not_called()

    def test_nothing_new_is_read_out_while_you_talk_over_it(self):
        """Headphones: once your talking cut its voice (app.cut), the sentences that keep arriving this turn are
        shown but not read; otherwise it kept talking under you."""
        a = self.app
        with a.lock:
            a._begin_turn()
        a._on_daemon("text", {"line": "p-1", "text": "第一句。"})
        self.assertEqual(a.speaker.said, ["第一句。"])
        a.cut = True
        a.speaker.stop()
        a._on_daemon("text", {"line": "p-1", "text": "第二句。第三句。"})
        self.assertEqual(a.speaker.said, [], "nothing new while cut")
        a.cut = False
        a._on_daemon("text", {"line": "p-1", "text": "第四句。"})
        self.assertEqual(a.speaker.said, ["第四句。"])

    def test_a_long_tool_call_being_written_is_shown(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a._on_daemon("writing", {"line": "p-1", "tool": "mcp__desktop__type_text", "chars": 1200, "seconds": 9, "done": False})
        a._drain_ui()
        self.assertEqual(a._status_raw, "正在写…（1200 字）")
        a._on_daemon("writing", {"line": "p-1", "tool": "mcp__desktop__type_text", "chars": 2093, "seconds": 40, "done": True})
        a._drain_ui()
        self.assertEqual(a._status_raw, "思考中…")

    def test_a_sentence_waits_for_the_voice(self):
        """Kokoro is loaded when it is first needed (lazy.py). While something else goes on that is what is shown."""
        a, shown = self.app, []
        a.speaker.loading = True
        for status in ("在说…", "空闲", "思考中…", "等你回答"):
            a._status(status)
            a._drain_ui()
            a._tick_ui()
            shown.append(a.status_var.get())
        a.speaker.loading = False
        a._status("在说…")
        a._drain_ui()
        a._tick_ui()
        self.assertEqual([*shown, a.status_var.get()], ["正在加载语音模型…", "正在加载语音模型…", "思考中…", "等你回答", "在说…"])

    def test_how_long_it_has_been_thinking(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a._drain_ui()
        shown = [a.status_var.get()]
        for secs in (12, 75):
            a._status_at = time.monotonic() - secs
            a._tick_ui()
            shown.append(a.status_var.get())
        a._on_daemon("writing", {"line": "p-1", "tool": "write_file", "chars": 1200, "seconds": 9, "done": False})
        a._drain_ui()
        a._status_at -= 20
        a._tick_ui()
        self.assertEqual([*shown, a.status_var.get()], ["思考中…", "思考中… 12 秒", "思考中… 1 分 15 秒", "正在写…（1200 字）"])

    def test_an_error_is_still_said(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a.queued.append("再来")
        a._on_daemon("done", {"line": "p-1", "status": "error", "last": "boom"})
        self.assertEqual(a.speaker.said, ["这一轮出错了，看一下屏幕。"])  # not dropped by the queued turn opening
        self.assertTrue(a.turn_open)

    def test_why_nobody_answered_is_told_once(self):
        a, notes = self.app, []
        why = "电脑没有联网：看看 Wi-Fi 或者网线。"
        for text, last, said in ((why + "正在重试。\n试了几次，还是连不上。", why, []), ("做到一半", "boom", ["出错：boom"])):
            notes.clear()
            with a.lock:
                a._begin_turn()
            with mock.patch.object(a, "_note", notes.append):
                a._on_daemon("text", {"line": "p-1", "text": text})
                a._on_daemon("done", {"line": "p-1", "status": "error", "last": last})
            self.assertEqual(notes, said)

    def test_the_rewinds_result_is_heard_before_the_queued_words_go(self):
        a = self.app
        a.queued.append("再来一次")
        a.speaker.say("撤回了，这条线重新开始。")
        a._send_queued()
        self.assertEqual(a.speaker.said, ["撤回了，这条线重新开始。"])
        self.assertTrue(a.turn_open)

    def test_a_card_being_asked_is_not_cut_by_the_queued_turn(self):
        a = self.app
        with a.lock:
            a._begin_turn()
        a.queued.append("然后呢")
        a._on_daemon("ask", {"request": "r1", "line": "p-2", "line_name": "Atlas", "question": "要删文件吗？"})
        a._on_daemon("done", {"line": "p-1", "status": "ok"})
        self.assertEqual(a.speaker.said, ["后台的Atlas申请：要删文件吗？"])
        self.assertEqual((a.state, a.queued, a.turn_open), (appmod.APPROVING, ["然后呢"], False))
        a.speaker.stop()  # it has been read out
        a._toggle_mute()
        self.assertEqual((a.state, a.queued, a.turn_open), (appmod.BUSY, [], True))  # what waited goes out after the answer


if __name__ == "__main__":
    unittest.main()
