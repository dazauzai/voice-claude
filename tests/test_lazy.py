"""The two big speech models are loaded when they are first needed (lazy.py): nothing of them while the window is only typed into, beside you when you
begin to speak or an answer begins, and nothing you say gets lost meanwhile. No model, no microphone, no loudspeaker."""
import collections
import threading
import types
import unittest
from unittest import mock

import numpy as np

from tests.test_voice_asks import SAMPLES, Case
from tests.test_voice_loop import until
from voiceclaude import asr, audio, config, lazy, live_text, tts, voice_loop, wake, workbench
from voiceclaude.app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING
from voiceclaude.voice_loop import LOADING

CHUNK = np.full(audio.BLOCK, 0.05, np.float32)


class Slow:
    """What loads a model: it takes until the test lets it go, and fails as often as the test wants."""

    def __init__(self, model="model"):
        self.model, self.began, self.fails, self.go, self.threads = model, 0, 0, threading.Event(), []
        self.go.set()

    def __call__(self, *args, **kw):
        self.began += 1
        th = threading.current_thread()
        self.threads.append((th.name, th.daemon))
        assert self.go.wait(15)
        if self.fails:
            self.fails -= 1
            raise RuntimeError("bad allocation")
        return self.model


class ModelTests(unittest.TestCase):
    def test_once_for_everybody(self):
        load = Slow(["model"])
        m = lazy.Model("m", load)
        self.assertEqual((m.loaded, load.began), (False, 0))
        load.go.clear()
        got = []
        threads = [threading.Thread(target=lambda: got.append(m.get())) for _ in range(5)]
        for th in threads:
            th.start()
        self.assertTrue(until(lambda: load.began))
        self.assertFalse(m.loaded)
        load.go.set()
        for th in threads:
            th.join(10)
        self.assertEqual((load.began, len(got), all(x is load.model for x in got), m.loaded), (1, 5, True, True))

    def test_beside_what_is_going_on(self):
        load = Slow()
        load.go.clear()
        m = lazy.Model("m", load)
        m.warm()
        self.assertTrue(until(lambda: load.began))
        m.warm()  # it is on its way
        late = []
        th = threading.Thread(target=lambda: late.append(m.get()))
        th.start()
        self.assertEqual((m.loaded, late, sum(x.name == "load-m" for x in threading.enumerate())), (False, [], 1))
        load.go.set()
        th.join(10)
        with mock.patch.object(lazy.threading, "Thread") as another:
            m.warm()
        self.assertEqual((late, load.began, load.threads, another.called), (["model"], 1, [("load-m", True)], False))

    def test_it_is_tried_again(self):
        load = Slow()
        load.fails = 2
        m = lazy.Model("m", load)
        with self.assertLogs("voiceclaude.lazy", "ERROR"):  # nobody was waiting for it
            m.warm()
            self.assertTrue(until(lambda: not load.fails or load.fails == 1 and not m._lock.locked()))
        with self.assertRaisesRegex(RuntimeError, "bad allocation"):
            m.get()
        self.assertFalse(m.loaded)
        self.assertEqual(m.get(), "model")


class Player:
    """Takes everything at once; what it has played."""
    device, name, missing, ducked, progress_at = 0, "none", "", False, 0.0

    def __init__(self, *args, **kw):
        self.played = []

    def play(self, samples, gen, done, start=None, unless=None):
        def run():
            if start:
                start()
            self.played.append(len(samples))
            done(True)
        threading.Thread(target=run).start()

    def duck(self, on):
        self.ducked = on

    def stop(self, gen=0):
        pass

    start = abandon = stop


class Blocks:
    """What comes from the microphone, and when all of it has been dealt with."""

    def __init__(self):
        self.there, self.turn, self.waits = collections.deque(), threading.Condition(), False

    def put(self, chunk):
        with self.turn:
            self.there.append(chunk)
            self.waits = False
            self.turn.notify_all()

    def get(self):
        with self.turn:
            if not self.there:
                self.waits = True
                self.turn.notify_all()
            self.turn.wait_for(lambda: self.there)
            return self.there.popleft()

    def dealt_with(self) -> bool:
        with self.turn:
            return self.turn.wait_for(lambda: self.waits, 15)


class SoundCase(Case):
    """A voice side whose sound is opened as in the window, the recognizer and the speaker being the real ones; the models are stand-ins."""

    def setUp(self):
        super().setUp()
        rec = mock.Mock()
        rec.create_stream.return_value.result.text = "查一下高铁"
        self.hears, self.reads = Slow(rec), Slow(types.SimpleNamespace(num_speakers=103, generate=lambda text, sid=0, speed=1.0: types.SimpleNamespace(
            samples=np.ones(len(text), np.float32))))
        self.wakes, self.notes = mock.Mock(), []
        self.wakes.feed.return_value = False
        self.word_lists = mock.Mock(__name__="warm")
        for p in (mock.patch.object(asr.sherpa_onnx.OfflineRecognizer, "from_sense_voice", self.hears), mock.patch.object(tts, "load_tts", self.reads),
                  mock.patch.object(audio, "Player", Player), mock.patch.object(audio, "Microphone", mock.Mock(return_value=mock.Mock(missing=""))),
                  mock.patch.object(audio, "microphones", list), mock.patch.object(audio.sherpa_onnx, "VoiceActivityDetector", mock.Mock()),
                  mock.patch.object(voice_loop, "missing_models", list), mock.patch.object(wake, "model_ready", return_value=True),
                  mock.patch.object(wake, "Spotter", return_value=self.wakes), mock.patch.object(voice_loop.words, "warm", self.word_lists),
                  mock.patch.object(live_text.LiveText, "start")):  # (the tests look themselves)
            started = p.start()
            self.addCleanup(p.stop)
        self.live = started
        self.addCleanup(lambda: [load.go.set() for load in (self.hears, self.reads)])
        self.open()

    def open(self, **kw):
        w = self.w = workbench.WorkbenchController(config.Config(), client_factory=lambda on: mock.Mock(connected=True, active="a"), **kw)
        w.client.say.return_value = {"ok": True}
        w._note, w.audio_q = self.notes.append, Blocks()
        w._open_sound()
        w.ready = w.voice_ready = True
        w._status("空闲")
        for ear in (w.endpointer, w.answer_endpointer):
            ear._speech = lambda chunk: float(chunk[0]) > 0.01
        return w

    def hear(self, chunk=CHUNK, n=30):
        """So many blocks come from the microphone, and are dealt with."""
        for _ in range(n):
            self.w.audio_q.put(chunk)
        self.assertTrue(self.w.audio_q.dealt_with())

    def shows(self) -> tuple[str, str]:
        v = self.w.voice()
        return v["key"], v["text"]


class HearingTests(SoundCase):
    def test_nothing_is_loaded_by_opening(self):
        w = self.w
        self.assertEqual((self.hears.began, self.reads.began, w.recognizer.loaded, w.speaker.kokoro.loaded, self.word_lists.called), (0, 0, False, False, False))
        self.assertIs(w.spotter, self.wakes)  # the wake word has to be listened for all the time
        self.live.assert_called_once_with()
        self.hear(np.zeros(audio.BLOCK, np.float32))
        w._note("x")
        self.assertEqual((self.hears.began, self.shows()), (0, ("idle", "空闲")))

    def test_a_model_that_is_not_there_is_told_at_once(self):
        with mock.patch.object(voice_loop, "missing_models", return_value=["SenseVoice"]), self.assertLogs("voiceclaude", "ERROR"):
            self.w._start_sound()
        v = self.w.voice()
        self.assertEqual((v["ready"], v["problem"].startswith("缺少语音模型：SenseVoice。")), (False, True))

    def test_the_first_sentence(self):
        w = self.w
        self.hears.go.clear()
        w._on_tap()
        self.assertTrue(until(lambda: self.hears.began))  # beside your speaking
        self.assertEqual((w.state, self.shows()), (RECORDING, ("recording", "录音中…")))
        self.hear()
        self.assertEqual((w._being_said(), w.live.step(), w.live.pace), (None, False, 0.0))  # nothing could read it yet, and it is not a slow computer
        with mock.patch.object(w, "_route", return_value=None) as route:
            w._on_tap()
            self.assertEqual((w.state, self.shows()), (BUSY, ("starting", LOADING)))
            route.assert_not_called()
            self.hears.go.set()
            self.assertTrue(until(lambda: route.called))
        route.assert_called_once_with("查一下高铁")
        self.assertEqual(len(self.hears.model.create_stream.return_value.accept_waveform.call_args.args[1]), 30 * audio.BLOCK)  # all of it
        self.assertEqual(self.shows(), ("transcribing", "识别中…"))
        self.assertTrue(until(lambda: self.word_lists.called))
        w.state = IDLE
        w._on_tap()
        self.hear()
        self.assertIsNotNone(w._being_said())
        done = threading.Event()
        self.hears.model.decode_stream.side_effect = lambda stream: done.wait(10)
        w._on_tap()
        self.assertEqual(self.shows(), ("transcribing", "识别中…"))
        done.set()
        self.assertEqual((self.hears.began, self.word_lists.call_count), (1, 1))

    def test_the_words_come_as_soon_as_it_is_there(self):
        """With all that you have said by then."""
        w = self.w
        self.hears.go.clear()
        w._on_tap()
        self.hear(n=40)
        self.hears.go.set()
        self.assertTrue(until(lambda: w.recognizer.loaded))
        self.hear(n=20)
        self.assertEqual(len(w._being_said().sound), 60)

    def test_every_way_to_begin(self):
        w = self.w

        def woken():
            self.wakes.feed.return_value = True
            self.hear(n=1)
        for name, begin, state in (("the key twice", w._on_double, LISTENING), ("the wake word", woken, LISTENING)):
            with self.subTest(name), mock.patch.object(w.recognizer, "_there", None):
                w.state, w.conversation, self.hears.began, self.wakes.feed.return_value = IDLE, False, 0, False
                begin()
                self.assertTrue(until(lambda: w.recognizer.loaded))
                self.assertEqual((w.state, self.hears.began), (state, 1))

    def test_a_window_that_you_have_called(self):
        """You are about to say what you want."""
        self.open(woken=True)
        self.assertTrue(until(lambda: self.w.recognizer.loaded))
        self.assertEqual(self.hears.began, 1)

    def test_a_question(self):
        """It is listened to whether you talk or type; only a voice needs the model."""
        w = self.w
        w.speaker.quiet = True
        self.ask()
        self.assertEqual(w.state, APPROVING)
        self.hear(np.full(audio.BLOCK, 0.0005, np.float32))
        self.assertEqual(self.hears.began, 0)
        self.hears.go.clear()
        self.hears.model.create_stream.return_value.result.text = "可以"
        self.hear(n=8)
        self.assertTrue(until(lambda: self.hears.began))
        self.assertEqual(self.shows(), ("waiting", "等你回答"))
        self.hear(np.full(audio.BLOCK, 0.0005, np.float32), 40)
        self.assertEqual(self.shows(), ("starting", LOADING))
        self.hears.go.set()
        self.answers()
        self.assertEqual((self.hears.began, w.asks), (1, {}))

    def test_a_yes_before_the_question_is_heard(self):
        """The voice that is to read it out is still being loaded: what you say now may be about something else."""
        w, room = self.w, np.full(audio.BLOCK, 0.0005, np.float32)
        self.hears.model.create_stream.return_value.result.text = "可以"
        self.reads.go.clear()
        self.ask()
        self.assertTrue(until(lambda: w.speaker.loading))
        self.hear(n=8)
        self.hear(room, 40)
        self.assertTrue(until(lambda: self.hears.model.decode_stream.call_count == 1 and not w.pending))
        self.hear(n=4)
        self.reads.go.set()  # it begins to be heard in the middle of your word
        self.assertTrue(until(lambda: w.approval.begun))
        self.hear(n=4)
        self.hear(room, 40)
        self.assertTrue(until(lambda: len(w.player.played) == 2 and w.speaker.idle()))  # read out once more
        w.client.answer.assert_not_called()
        self.hear(n=8)
        self.hear(room, 40)
        self.assertEqual(self.answers()[0][:2], ("r1", True))

    def test_it_cannot_be_loaded(self):
        w = self.w
        self.hears.fails = 99
        with self.assertLogs("voiceclaude", "ERROR"):
            w._on_tap()
            self.hear()
            w._on_tap()
            self.assertTrue(until(lambda: w.state == IDLE))
        self.assertEqual([n for n in self.notes if not n.startswith("·")], ["（语音没有加载：bad allocation）"])  # and not that you were not understood
        self.assertEqual(self.shows(), ("idle", "空闲"))
        self.hears.fails = 0
        with mock.patch.object(w, "_route", return_value=None) as route:
            w._on_tap()
            self.hear()
            w._on_tap()
            self.assertTrue(until(lambda: route.called))

    def test_no_conversation_without_it(self):
        """The next sentence would not be understood either."""
        w = self.w
        w.queued.append("排着的一句")
        self.hears.fails = 99
        with self.assertLogs("voiceclaude", "ERROR"):
            w._on_double()
            with w.lock:
                w.state = BUSY
                w._start_utterance(SAMPLES)
            self.assertTrue(until(lambda: not w.conversation))
        self.assertTrue(until(lambda: w.client.say.called))  # what waited goes out all the same
        self.assertEqual([n for n in self.notes if not n.startswith("·")][-2:], ["（语音没有加载：bad allocation）", "—— 连续对话结束 ——"])

    def test_an_answer_goes_on_without_it(self):
        w = self.w
        w._on_double()
        self.assertTrue(until(lambda: w.recognizer.loaded))
        w.recognizer._there, self.hears.fails = None, 99
        with w.lock:
            w._begin_turn(["x"])
        with self.assertLogs("voiceclaude", "ERROR"):
            w._utterance(SAMPLES)
        self.assertEqual((w.conversation, w.state, w.turn_open), (False, BUSY, True))

    def test_a_question_waits_on_without_it(self):
        w = self.w
        w.speaker.quiet, self.hears.fails = True, 99
        self.ask()
        with self.assertLogs("voiceclaude", "ERROR"):
            for _ in range(20):  # you are talking: one try, not one for every block
                self.hear(n=1)
                self.assertTrue(until(lambda: self.hears.fails < 99 and not w.recognizer._lock.locked()))
        self.assertEqual(self.hears.began, 1)
        with self.assertLogs("voiceclaude", "ERROR"):
            with w.lock:
                w._ended(SAMPLES)
            self.assertEqual(self.shows(), ("starting", LOADING))
            w._answer(w.approval, SAMPLES)
        self.assertEqual((self.notes[-1], list(w.asks), self.shows()), ("（语音没有加载：bad allocation）", ["r1"], ("waiting", "等你回答")))
        w.client.answer.assert_not_called()

    def test_a_sentence_that_goes_wrong_is_not_a_model_that_is_missing(self):
        w = self.w
        w._on_tap()
        self.assertTrue(until(lambda: w.recognizer.loaded))
        self.hears.model.decode_stream.side_effect = RuntimeError("no memory")
        with self.assertLogs("voiceclaude.app", "ERROR"):
            self.hear()
            w._on_tap()
            self.assertTrue(until(lambda: w.state == IDLE))
        self.assertEqual(self.notes[-1], "（没听清）")


class ReadingTests(SoundCase):
    def begin(self):
        with self.w.lock:
            self.w._begin_turn(["x"])

    def test_an_answer_that_is_read_out(self):
        w = self.w
        self.reads.go.clear()
        self.begin()  # typed, or said
        self.assertTrue(until(lambda: self.reads.began))
        self.assertEqual((w.speaker.loading, self.shows()), (False, ("thinking", "思考中…")))  # nothing waits for it yet
        w._on_daemon("text", {"line": "a", "text": "查到了三趟。"})
        self.assertTrue(until(lambda: w.speaker.loading))
        self.assertEqual(self.shows(), ("starting", LOADING))
        w._status("正在干活…")
        self.assertEqual(self.shows(), ("tool", "正在干活…"))  # what it does is more than that
        w._status("在说…")
        self.reads.go.set()
        self.assertTrue(until(lambda: w.player.played))
        self.assertEqual((w.speaker.loading, self.shows(), self.reads.began), (False, ("speaking", "在说…"), 1))
        self.begin()
        self.assertEqual(self.reads.began, 1)

    def test_who_reads_without_it(self):
        """朗读 is off, or an online voice reads: it is loaded when that one fails."""
        w = self.w
        w.speaker.quiet = True
        self.begin()
        w._on_daemon("text", {"line": "a", "text": "查到了三趟。"})
        w.speaker.quiet = False
        w.speaker.online = types.SimpleNamespace(name="MiniMax", provider="minimax", synth=lambda text, speed: np.ones(7, np.float32))
        self.begin()
        w.speaker.say("一趟。")
        self.assertTrue(until(lambda: w.player.played))
        self.assertEqual((self.reads.began, w.player.played), (0, [7]))
        w.speaker.online.synth = mock.Mock(side_effect=ConnectionError("连不上"))
        with self.assertLogs("voiceclaude.tts", "WARNING"):
            w.speaker.say("两趟。")
            self.assertTrue(until(w.speaker.idle))
        self.assertEqual((self.reads.began, w.player.played[1]), (1, 3))

    def test_it_cannot_be_loaded(self):
        """You are told once; the rest of the answer does not try again, the next one does."""
        w = self.w
        self.reads.fails = 99
        why = "朗读的声音没有加载：bad allocation"
        for told in (1, 1):  # an answer, and the next one
            began = self.reads.began
            with self.assertLogs("voiceclaude.tts", "ERROR"), w.speaker.lock:  # (all of it is there before the first is tried)
                w.speaker.pending += 3
                for s in ("一。", "二。", "三。"):
                    w.speaker.q.put((w.speaker.gen, s, None, None))
                w.speaker.lock.release()
                self.assertTrue(until(w.speaker.idle))
                w.speaker.lock.acquire()
            self.assertEqual((self.notes.count(why), self.reads.began - began, w.speaker.loading, w.player.played), (told, 1, False, []))
        self.reads.fails = 0
        w.speaker.say("四。")
        self.assertTrue(until(lambda: w.player.played))
        w.speaker.kokoro._there, self.reads.fails = None, 1
        with self.assertLogs("voiceclaude.tts", "ERROR"):
            w.speaker.say("五。")
            self.assertTrue(until(w.speaker.idle))
        self.assertEqual(self.notes.count(why), 2)  # it had worked meanwhile

    def test_a_long_wait_is_not_a_stuck_sound_card(self):
        w, now = self.w, [1000.0]
        with mock.patch.object(tts, "awake_clock", lambda: now[0]):
            self.reads.go.clear()
            w.speaker.say("要删掉它吗？")
            self.assertTrue(until(lambda: w.speaker.loading))
            now[0] += 100
            self.assertFalse(w.speaker.stuck(10))
            with mock.patch.object(w.player, "play") as play:  # the sound card does not take it
                self.reads.go.set()
                self.assertTrue(until(lambda: play.called))
            now[0] += 9
            self.assertFalse(w.speaker.stuck(10))  # counted from then on
            now[0] += 2
            self.assertTrue(w.speaker.stuck(10))


if __name__ == "__main__":
    unittest.main()
