"""What your words do while it works, speaks or listens (voice_loop.py). No window, no sound, no service."""
import threading
import time
import unittest

import numpy as np

from tests.test_voice_asks import Case, Window
from voiceclaude.app_quit import BUSY, IDLE, LISTENING
from voiceclaude.text import SentenceSplitter


def until(what, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not what():
        time.sleep(0.005)
    return bool(what())


class WordsCase(Case):
    def says(self, text):
        with self.w.lock:
            return self.w._route(text)

    def at_work(self, turn="t1"):
        self.w.turn_open, self.w._turn_id, self.w.state, self.w.splitter = True, turn, BUSY, SentenceSplitter()


class StopTests(WordsCase):
    def test_a_word_ends_the_work_like_the_key(self):
        for text in ("停一下", "停！", "好了，先停", "先别做了", "不用做了", "停停停", "算了，不做了", "Stop."):
            self.w = Window()
            self.at_work()
            self.w.queued = ["还有这句"]
            self.assertIsNone(self.says(text), text)
            self.assertEqual((self.w.turn_open, self.w.queued, self.w.state), (False, [], IDLE), text)
            self.assertTrue(until(lambda: self.w.client.interrupt.call_count == 1), text)
        self.w.conversation = True
        self.at_work()
        self.says("停")
        self.assertEqual(self.w.state, LISTENING)

    def test_with_nothing_to_stop_it_is_a_message(self):
        for text in ("停一下", "别念了", "停在第三步", "别做了那个表"):
            self.w = Window()
            self.assertEqual(self.says(text).text, text)
        self.w = Window()
        self.at_work()
        for text in ("停在第三步", "等一下", "停车费也算进去", "别做表了，画图", "别念了"):  # (no voice that reads)
            self.w.speaker.quiet = True
            self.assertIsNone(self.says(text))
            self.assertEqual(self.w.queued.pop(), text)
        self.w.client.interrupt.assert_not_called()

    def test_you_talk_over_an_answer_that_is_all_there(self):
        """Its voice is cut by your voice: 停 has done its work then, and is no message that it would answer aloud."""
        w = self.w
        w.conversation, w.state = True, BUSY
        w.recognizer.transcribe.return_value = "停"
        w.speaker.say("很长的一段。")
        w.endpointer.speech_seconds, w.endpointer.active = 9.0, True
        threading.Thread(target=w._audio_worker, daemon=True).start()
        w.audio_q.put(np.zeros(160, np.float32))
        self.assertTrue(until(lambda: w.state == LISTENING))  # nothing is being said any more, and you go on talking
        self.assertTrue(w.cut)
        w.endpointer.heard, w.endpointer.speech_seconds = np.zeros(1600, np.float32), 0.0
        w.audio_q.put(np.zeros(160, np.float32))
        self.assertTrue(until(lambda: w.recognizer.transcribe.called and not w.transcribing))
        self.assertEqual(w.state, LISTENING)
        w.client.say.assert_not_called()
        w.speaker.say("还在念。")  # too short to have cut it: stopped by the word
        w.state = BUSY
        self.assertIsNone(self.says("停"))
        self.assertTrue(w.speaker.idle())
        self.assertEqual(self.says("停").text, "停")

    def test_only_the_voice(self):
        w = self.w
        self.at_work()
        w._on_daemon("text", {"line": "a", "turn": "t1", "text": "第一句。"})
        self.assertIsNone(self.says("别念了"))
        self.assertTrue(w.turn_open and w.speaker.idle())
        w._on_daemon("text", {"line": "a", "turn": "t1", "text": "第二句。第三句"})
        w._on_daemon("done", {"line": "a", "turn": "t1", "status": "ok"})
        self.assertEqual((w.speaker.said, w.reply), (["第一句。"], "第一句。第二句。第三句"))
        w.client.interrupt.assert_not_called()
        self.at_work(self.says("再说一遍").turn)
        w._on_daemon("text", {"line": "a", "text": "第四句。"})
        self.assertEqual(w.speaker.said[-1], "第四句。")


class EverydayWordsTests(WordsCase):
    def test_in_the_middle_of_what_you_dictate(self):
        w = self.w
        w.cfg.end_by = "phrase"
        pieces = ["帮我写封邮件给小王", "做完了吗", "花了多少钱", "停一下", "用量怎么样"]
        for at_work in (False, True):
            w.turn_open = at_work
            self.assertEqual([w._collect(p) for p in pieces], [None] * 5)
            self.assertEqual(w._collect("就这些，说完了"), "\n".join([*pieces, "就这些"]))
        w.turn_open = False
        self.assertIsNone(w._collect("做完了吗"))  # nothing is being done: the beginning of something
        w.held.clear()
        self.assertEqual(w._collect("花了多少钱"), "花了多少钱")
        w.turn_open = True
        self.assertEqual([w._collect(t) for t in ("做完了吗", "停一下")], ["做完了吗", "停一下"])

    def test_beside_a_file(self):
        for text in ("花了多少钱？", "用量怎么样"):
            self.w = Window()
            self.w.attachments = ["C:/x/账单.xlsx"]
            out = self.says(text)
            self.assertEqual((out.text, out.files), (text, ["C:/x/账单.xlsx"]))
        self.w = Window()
        self.assertIsNone(self.says("花了多少钱？"))
        self.assertTrue(until(lambda: self.w.client.phrase.call_count == 1))
        self.w.client.phrase.assert_called_with("money")


class WaitingTests(WordsCase):
    def test_the_work_goes_on_while_another_conversation_asks(self):
        w = self.w
        self.at_work()
        w.queued = ["标题用红色"]
        self.assertEqual(w._words_waiting(), {"a": "t1"})
        self.ask("r1", line="b")
        self.assertEqual(w._words_waiting(), {})
        w._withdraw_ask("r1")
        self.ask("r2", line="a")
        self.assertEqual(w._words_waiting(), {"a": "t1"})

    def test_they_go_where_they_were_said(self):
        w = self.w
        self.at_work()
        w.queued = ["标题用红色"]
        w.speaker.stop = lambda: setattr(w.client, "active", "b")  # you open another conversation in this very moment
        w._on_daemon("done", {"line": "a", "turn": "t1", "status": "ok", "goes_on": True})
        self.assertTrue(until(lambda: w.client.say.call_count == 1))
        self.assertEqual(w.client.say.call_args.args[:2], ("a", "标题用红色"))

    def test_the_services_own_work_has_no_line_of_costs(self):
        notes = []
        self.w._note, self.w._usage_changed = notes.append, lambda: None
        used = {"line": "a", "tokens": {"input": 5, "output": 1}}
        self.w._on_daemon("usage", {**used, "turn": None})
        self.w._on_daemon("usage", {**used, "turn": "t1"})
        self.assertEqual(notes, ["· 本轮用量：输入 5 · 输出 1"])


if __name__ == "__main__":
    unittest.main()
