"""What your words do while it works, speaks or listens (voice_loop.py). No window, no sound, no service."""
import threading
import time
import unittest
from unittest import mock

import numpy as np

from tests import word_lists
from tests.test_voice_asks import SAMPLES, Case, Window
from voiceclaude import attachments, config, shortcuts, ui_theme, voice_loop, words
from voiceclaude.app_attachments import AttachmentsMixin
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
        pieces = ["帮我写封邮件给小王", "做完了吗", "花了多少钱", "停一下", "用量怎么样", "工具用完", "放回原处", "等下载跑完", "让电脑照常睡眠"]
        for at_work in (False, True):
            w.turn_open = at_work
            self.assertEqual([w._collect(p) for p in pieces], [None] * 9)
            self.assertEqual(w._collect("就这些，说完了"), "\n".join([*pieces, "就这些"]))
        w.turn_open = False
        self.assertIsNone(w._collect("做完了吗"))  # nothing is being done: the beginning of something
        w.held.clear()
        self.assertEqual([w._collect(t) for t in ("花了多少钱", "放回原处", "让电脑照常睡眠")], ["花了多少钱", "放回原处", "让电脑照常睡眠"])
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


class RememberedWordTests(WordsCase):
    """认错的词 (words.py): what you say is put right, and what you have put right yourself is learned."""

    def setUp(self):
        super().setUp()
        word_lists.use(self)
        p = mock.patch.object(words, "load", lambda: [{"heard": "裴听兰", "means": "裴听澜", "at": 1}])
        p.start()
        self.addCleanup(p.stop)

    def speaks(self, raw):
        """You say this, with the microphone."""
        self.w.recognizer.transcribe.return_value = raw
        self.w.state = BUSY
        self.w._utterance(SAMPLES)

    def sent(self):
        return [(c.args[1], c.kwargs.get("heard", "")) for c in self.w.client.say.call_args_list]

    def test_spoken_and_typed(self):
        self.speaks("找裴婷兰")
        self.assertEqual(self.sent(), [("找裴听澜", "找裴婷兰")])
        self.w = Window()
        with self.w.lock:
            out = self.w._route("找裴婷兰", typed=True)
        self.assertEqual((out.text, out.heard), ("找裴婷兰", ""))  # typed: left as it is

    def test_what_waited_and_what_was_said_piece_by_piece(self):
        w = self.w
        self.at_work()
        for raw in ("找裴婷兰", "谢谢"):
            self.speaks(raw)
        self.assertEqual(w.queued, ["找裴听澜", "谢谢"])
        w.queued.append("打字的")
        w._on_daemon("done", {"line": "a", "turn": "t1", "status": "ok"})
        self.assertTrue(until(lambda: self.sent()))
        self.assertEqual(self.sent(), [("找裴听澜\n谢谢\n打字的", "找裴婷兰\n谢谢\n打字的")])
        self.w = Window()
        self.w.cfg.end_by = "phrase"
        for raw in ("找裴婷兰", "还有裴听蓝，说完了"):
            self.speaks(raw)
        self.assertEqual(self.sent(), [("找裴听澜\n还有裴听澜", "找裴婷兰\n还有裴听蓝")])

    def test_what_you_have_put_right_goes_to_the_service(self):
        w = self.w
        self.speaks("找陈功和飞叔")
        w.client.learn_words.assert_not_called()
        w._came_back(w._as_heard(["找陈功和飞叔"]), "找陈功和飞叔")
        self.assertFalse(w._in_box == [])
        with w.lock:
            w._route("找陈工和飞书", typed=True)
        self.assertTrue(until(lambda: w.client.learn_words.called))
        self.assertEqual(w.client.learn_words.call_args.args, ("找陈功和飞叔", "找陈工和飞书", "找陈功和飞叔"))
        with w.lock:
            w._route("别的事", typed=True)
        self.assertEqual((w.client.learn_words.call_count, w._in_box), (1, []))
        w._came_back(w._as_heard(["别的事"]), "别的事")  # typed
        self.assertEqual(w._in_box, [])

    def test_corrected_in_the_box_it_is_still_what_you_said(self):
        w, routed = self.w, []
        for raw, back, now in (("找陈功和飞叔", "找陈功和飞叔", "找陈工和飞叔"), ("找陈功\n谢谢", "找陈功\n谢谢", "找陈工\n谢谢"), ("找陈功和飞叔", "找陈功和飞叔", "今天天气怎么样"),
                               ("叫陈功和飞叔", "叫陈功和飞叔", "叫陈工和飞叔\n还有")):
            w._came_back(raw, back)
            with w.lock:
                w._route(now, typed=True)
            routed.append(w._as_heard([now]))
        self.assertEqual(routed, ["找陈功和飞叔", "找陈功\n谢谢", "", ""])  # so the next word can be put right in it

    def test_you_say_it_again_instead(self):
        w = self.w
        w.client.rewind.return_value = {"ok": True, "heard": "叫陈功来", "text": "叫陈功来"}
        self.speaks("找陈功")
        w._came_back("找陈功", "找陈功")
        self.says("撤回上一句")
        self.assertTrue(until(lambda: len(w._in_box) == 2))  # one more comes back, on a thread of its own
        self.at_work()
        self.says("找陈工")
        self.assertEqual(w._in_box, [])
        with w.lock:
            w._route("找陈红", typed=True)
        w.client.learn_words.assert_not_called()

    def test_the_name_of_a_shortcut_is_left_as_it_is(self):
        with mock.patch.object(shortcuts, "load", lambda: [{"name": "裴婷兰周报", "text": "整理裴婷兰这周的邮件"}]):
            self.speaks("裴婷兰周报")
            self.assertEqual(self.sent(), [("整理裴婷兰这周的邮件", "")])

    def test_the_last_hundred_sentences(self):
        w = self.w
        for n in [0, *range(100), 0, 100]:
            w._was_said(f"第{n}句", f"地{n}句")
        self.assertEqual((len(w._spoken), w._as_heard(["第1句"]), w._as_heard(["第0句"]), w._as_heard(["第100句"])), (100, "", "地0句", "地100句"))

    def test_the_words_cannot_be_used(self):
        with mock.patch.object(words, "load", side_effect=OSError("locked")), self.assertLogs("voiceclaude.app", "ERROR"):
            self.speaks("找裴婷兰")
        self.assertEqual(self.sent(), [("找裴婷兰", "找裴婷兰")])

    def test_the_small_window_says_what_was_learned(self):
        notes = []
        self.w._note = notes.append
        for kept in (True, False):
            self.w._on_daemon("word", {"heard": "飞叔", "means": "飞书", "kept": kept, "message": "以后「飞叔」都写成「飞书」"})
        self.w._on_daemon("words", {"list": []})
        self.assertEqual(notes, ["（以后「飞叔」都写成「飞书」）"])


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

    def test_a_recording_and_other_words_that_wait(self):
        """The program does the one, the model the others: each goes out by itself, and in order."""
        w, a, b = self.w, "D:\\录\\甲方.m4a", "D:\\录\\乙方.m4a"
        self.at_work()
        for said, files in (("还有封面", []), ("标题用红色", []), ("转成文字", [a]), ("把乙方转成文字", [b]), ("写周报", [])):
            w.attachments = files
            self.assertIsNone(self.says(said))
        out = [("还有封面\n标题用红色", []), ("转成文字\n把乙方转成文字", [a, b]), ("写周报", [])]
        for n, want in enumerate(out, 1):
            w._on_daemon("done", {"line": "a", "turn": w._turn_id, "status": "ok"})
            self.assertTrue(until(lambda: w.client.say.call_count == n))
            self.assertEqual(attachments.split(w.client.say.call_args.args[1]), want)
            self.assertEqual(len(w.queued), [3, 1, 0][n - 1])

    def test_the_first_of_them_does_not_go_out(self):
        w = self.w
        w.client.say.side_effect = [{"ok": False, "message": "没有余额"}, {"ok": True}]
        self.at_work()
        for said, files in (("写周报", []), ("转成文字", ["D:\\录\\甲方.m4a"])):
            w.attachments = files
            self.says(said)
        w._on_daemon("done", {"line": "a", "turn": "t1", "status": "ok"})
        self.assertTrue(until(lambda: w.client.say.call_count == 2))
        self.assertEqual((attachments.split(w.client.say.call_args.args[1]), w.queued), (("转成文字", ["D:\\录\\甲方.m4a"]), []))

    def test_a_recording_that_is_made_into_text(self):
        notes, states = [], []
        self.w._note, self.w._status = notes.append, states.append
        self.at_work()
        self.w._on_daemon("progress", {"line": "a", "turn": "t1", "text": ""})
        self.w._on_daemon("progress", {"line": "a", "turn": "t1", "text": "23:10 / 58:12"})
        self.assertEqual((states, {ui_theme.classify_status(s) for s in states}), (["正在转文字…", "正在转文字 23:10 / 58:12"], {"tool"}))
        self.says("停")
        said = "转到 23 分 10 秒。\n说「继续」接着转。"
        self.w._on_daemon("done", {"line": "a", "turn": "t1", "status": "interrupted", "said": said})  # its turn is closed here already
        self.assertEqual(notes[-1], said)
        self.w._on_daemon("done", {"line": "a", "turn": "t0", "status": "interrupted"})  # of a model
        self.assertEqual(notes[-1], said)

    def test_the_services_own_work_has_no_line_of_costs(self):
        notes = []
        self.w._note, self.w._usage_changed = notes.append, lambda: None
        used = {"line": "a", "tokens": {"input": 5, "output": 1}}
        self.w._on_daemon("usage", {**used, "turn": None})
        self.w._on_daemon("usage", {**used, "turn": "t1"})
        self.assertEqual(notes, ["· 本轮用量：输入 5 · 输出 1"])


class AlarmWindowTests(unittest.TestCase):
    """The window that the alarm has opened for a 定时任务 (alarm.py), minimised: what it leaves alone until you come to it."""

    def setUp(self):
        self.mics, self.keys, self.restarted, self.notes, self.there = [], [], [], [], ["麦克风"]

        def made(into):
            return lambda *a, **k: into.append(mock.Mock()) or into[-1]
        audio, Listener = voice_loop.audio, made(self.keys)
        for p in (mock.patch.object(voice_loop, "missing_models", lambda: []), mock.patch.object(audio, "Player", made([])), mock.patch.object(audio, "OUTPUT_DEVICE", None),
                  mock.patch.object(voice_loop, "Speaker", made([])), mock.patch.object(voice_loop, "Recognizer", made([])), mock.patch.object(audio, "Microphone", made(self.mics)), mock.patch.object(audio, "Endpointer", made([])),
                  mock.patch.object(audio, "tone", lambda *a, **k: None), mock.patch.object(voice_loop.VoiceLoop, "_load_spotter", lambda self: None),
                  mock.patch.object(audio, "microphones", lambda: list(self.there)),
                  mock.patch.object(voice_loop, "HotkeyListener", Listener), mock.patch.dict("os.environ")):
            p.start()
            self.addCleanup(p.stop)
        voice_loop.os.environ.pop("VOICECLAUDE_NO_HOTKEY", None)

    def made(self, service=None, **kw):
        test = self

        class Opened(voice_loop.VoiceLoop, AttachmentsMixin):
            quit = _refresh_lines = _unfold = lambda self, *a: None

            def _note(self, text):
                test.notes.append(text)

            def _restart_audio(self, mic, speaker):
                test.restarted.append((mic, speaker))
                self.mic = mock.Mock()

            def _connect(self):
                if service is not None:
                    raise service
                return {}

        w = Opened(config.Config(), **kw)
        w.speaker = mock.Mock()
        return w

    def open(self, **kw):
        w = self.made(**kw)
        w._load()
        self.assertTrue(w.ready)
        return w

    def calls(self, w) -> list:
        return [data for kind, *data in list(w.ui_q.queue) if kind == "call"]

    def test_an_ordinary_window_listens_at_once(self):
        w = self.open()
        self.assertEqual((len(self.mics), len(self.keys) > 0, w.mic), (1, True, self.mics[0]))
        w.speaker.say.assert_called_with("准备好了。")

    def test_neither_microphone_nor_talk_key_until_you_look_at_it(self):
        w = self.open(by_alarm=True)
        time.sleep(0.05)
        self.assertEqual((self.mics, self.keys, w.by_alarm, w.mic.name, w.client.by_alarm), ([], [], True, "", True))
        w.speaker.say.assert_not_called()  # nobody has asked for it: no greeting
        w._looked_at()
        self.assertTrue(until(lambda: self.mics and self.keys))
        w._looked_at()
        time.sleep(0.05)
        self.assertEqual((len(self.mics), self.mics[0].start.call_count, w.mic, w.by_alarm, self.restarted), (1, 1, self.mics[0], False, []))

    def test_you_talk_to_it(self):
        w = self.open(by_alarm=True, from_standby=True)  # the wake word is heard while it is minimised
        with w.lock:
            w._route("今天天气怎么样")
        self.assertFalse(w.by_alarm)

    def test_another_microphone_was_chosen_meanwhile(self):
        w = self.open(by_alarm=True)
        w.mic = chosen = mock.Mock()
        w._looked_at()
        self.assertTrue(until(lambda: w.mic is not chosen))
        self.assertTrue(until(lambda: chosen.stop.called))  # never two at a time

    def test_the_microphones_are_others_by_now(self):
        """A headset has come or gone in the hours since then: the sound system's numbers would open another one."""
        w = self.open(by_alarm=True)
        self.there.append("耳机")
        w._looked_at()
        self.assertTrue(until(lambda: self.keys))  # the talk key after the microphone, or it would record silence
        self.assertEqual((self.mics, self.restarted), ([], [(w.cfg.microphone, w.cfg.speaker)]))

    def test_no_microphone_by_now(self):
        w = self.open(by_alarm=True)
        with mock.patch.object(voice_loop.audio, "Microphone", side_effect=RuntimeError("没有可用的麦克风")), self.assertLogs("voiceclaude", "ERROR"):
            w._looked_at()
            self.assertTrue(until(lambda: self.notes and "麦克风打不开" in self.notes[-1]))
        self.assertEqual((self.notes[-1], self.keys, w.ready), ("（麦克风打不开：没有可用的麦克风）", [], True))

    def test_standby_has_left_the_wake_word_to_it(self):
        w = self.open(by_alarm=True, from_standby=True)
        self.assertEqual((len(self.mics), w.by_alarm), (1, True))
        w.spotter = mock.Mock(**{"feed.return_value": True})
        with w.lock:
            w._idle_chunk(b"")
        self.assertEqual((w.by_alarm, self.calls(w).count([w._unfold])), (False, 1))  # up it comes, as the window that standby opens
        with w.lock:
            w.state = "idle"
            w._idle_chunk(b"")
        self.assertEqual(self.calls(w).count([w._unfold]), 1)

    def test_it_cannot_start(self):
        """Nobody is there to read why: it goes, and leaves an alarm for the next one behind. Yours stays and says so."""
        for by_alarm in (True, False):
            self.notes.clear()
            w = self.made(ConnectionError("后台服务起不来"), by_alarm=by_alarm)
            with self.subTest(by_alarm=by_alarm), self.assertLogs("voiceclaude", "ERROR"):
                w._load()
                self.assertEqual((w.ready, self.calls(w) == [[w.quit]], any("启动失败" in n for n in self.notes)), (False, by_alarm, not by_alarm))

    def test_without_its_service_it_goes(self):
        """Also when you have opened another window: that one has the service now."""
        for data in ({"reason": "另一个语音端连上来了"}, {"reason": "后台服务的连接断了"}):
            w = self.open(by_alarm=True)
            before = time.time()
            w._on_daemon("bye", data)
            self.assertIn(("call", w.quit), list(w.ui_q.queue))
            self.assertGreaterEqual(w.served_until, before)
        w = self.open()
        w._on_daemon("bye", {"reason": "后台服务已关闭", "done_until": 77.5})
        self.assertNotIn(("call", w.quit), list(w.ui_q.queue))
        self.assertEqual(w.served_until, 77.5)


if __name__ == "__main__":
    unittest.main()
