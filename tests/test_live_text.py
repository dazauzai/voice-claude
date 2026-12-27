"""边说边出字 (live_text.py): when the sound so far is looked at, what is shown of it, and that all of it only looks on: the sentence that is sent is
the same as without it. Somebody speaks by a clock of the test's own; no model, no microphone, no window."""
import asyncio
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from tests.test_voice_asks import Case, Window
from tests.test_voice_loop import until
from voiceclaude import asr, audio, config, live_text, mcp_server, plan, prompts, switchboard, task_runs, text as textmod, voice_loop
from voiceclaude.app_requests import REQUEST_PATHS
from voiceclaude.app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING
from voiceclaude.live_text import LiveText, joined, presentable

SECOND = audio.SAMPLE_RATE / audio.BLOCK  # blocks
VOICE, ROOM = 0.05, 0.0005


def spoken(script: str) -> list[np.ndarray]:
    """What it sounds like: six blocks for a character, of which the last is less loud; - is a tenth of a second of quiet, ~ a noise as loud as a voice.
    The number of the character is in the samples: Hears reads it there."""
    out = []
    for c in script:
        if c in "-~":
            out += [np.full(audio.BLOCK, ROOM if c == "-" else VOICE, np.float32)] * 3
        else:
            out += [np.full(audio.BLOCK, level + ord(c) * 1e-7, np.float32) for level in (VOICE,) * 5 + (VOICE / 2,)]
    return out


def read(samples: np.ndarray) -> str:
    """The recognizer: the characters that are in it, and the full stop that it puts after everything. Half a character counts, too."""
    text, before = "", None
    for x in samples[::audio.BLOCK]:
        c = next((chr(n) for level in (VOICE, VOICE / 2) if 0x20 < (n := round((float(x) - level) / 1e-7)) < 0xffff), "") if x > ROOM * 2 else ""
        if c and c != before:
            text += c
        before = c
    return text + "。"


class World:
    """Somebody says something while the clock goes on; a look takes `pace` seconds for a second of sound."""

    def __init__(self, pace=0.008, silence=2.0, **more):
        self.now, self.pace, self.silence = 1000.0, pace, silence
        self.sound, self.whose, self.began = [], None, 0.0
        self.looks: list[tuple[float, float, str]] = []  # (when, the seconds of sound, what was read)
        self.shown: list[tuple[float, str]] = []
        self.live = LiveText(self.said, self.read, lambda text: self.shown.append((self.now, text)), clock=lambda: self.now, **more)

    def says(self, script):
        self.sound, self.whose, self.began = spoken(script), [], self.now

    def said(self):
        if self.whose is None:
            return None
        n = int((self.now - self.began) * SECOND)
        sound = self.sound[:n] + spoken("-")[:1] * (n - len(self.sound))
        quiet = next((i for i, b in enumerate(reversed(sound)) if b[0] > ROOM * 2), n)
        return audio.Said(self.whose, sound, 0.003, self.silence - quiet / SECOND)

    def read(self, samples):
        began, text = self.now, read(samples)
        self.now += self.pace * len(samples) / audio.SAMPLE_RATE
        self.looks.append((began, len(samples) / audio.SAMPLE_RATE, text))
        return text

    def go_on(self, seconds):
        end = self.now + seconds
        while self.now < end:
            self.live.step()
            self.now += live_text.TICK

    def hear(self, script, after=0.0):
        """All of it, and so many seconds more."""
        self.says(script)
        self.go_on(len(self.sound) / SECOND + after)
        return self.texts

    @property
    def texts(self):
        return [t for _, t in self.shown]


LONG = "帮我写一封邮件给客户-说这批货要晚三天到-原因是港口排队-我们已经在催了-语气客气一点-最后问一下他们-能不能接受分两批发-如果不能接受-就说可以先发一部分-写完先不要发-我要看一遍-"
WORDS = LONG.replace("-", "")


class LookTests(unittest.TestCase):
    def test_the_words_come_while_they_are_said(self):
        w = World()
        got = w.hear("把这份周报改短一点" + "-" * 8)
        self.assertEqual(got[-1], "把这份周报改短一点")  # without the full stop that is put after half a sentence, too
        self.assertGreaterEqual(len(got), 4)
        for before, after in zip(got, got[1:]):
            self.assertTrue(after.startswith(before), (before, after))
        self.assertLess(w.shown[0][0] - 1000.0, 0.8)  # the first words are there soon
        for (a, long, _), (b, _, _) in zip(w.looks, w.looks[1:]):
            self.assertGreaterEqual(b - a - w.pace * long, live_text.EVERY)  # and never more than that many looks

    def test_nothing_new_is_not_looked_at_again(self):
        w = World()
        w.hear("好的" + "-" * 3)
        n = len(w.looks)
        w.go_on(3)  # quiet: once to the end of it, and that is all
        self.assertEqual(len(w.looks) - n, 1)
        self.assertEqual(w.texts[-1], "好的")

    def test_a_noise_alone_is_not_looked_at(self):
        for script in ("-" * 40, "~" + "-" * 30, "-~-" * 1 + "-" * 20):
            w = World()
            w.hear(script)
            self.assertEqual((w.looks, w.texts), ([], []), script)

    def test_what_is_made_of_a_noise_is_not_shown(self):
        w = World()
        w.hear("~~~~~嗯~~~" + "-" * 10)
        self.assertTrue(w.looks)
        self.assertEqual(w.texts, [])

    def test_what_came_before_a_pause_stays(self):
        """It is not looked at again, so that a long sentence takes no longer than its last part."""
        w = World()
        got = w.hear("第一列写名字第二列写电话号码还有住址" + "-" * 9 + "然后按入职的时间排序" + "-" * 6)
        self.assertEqual(got[-1], "第一列写名字第二列写电话号码还有住址。然后按入职的时间排序")
        after = [long for _, long, text in w.looks if "然" in text]
        self.assertTrue(after)
        self.assertLess(max(after), 3.5)
        self.assertNotIn("第", "".join(text for _, _, text in w.looks if "然" in text))

    def test_a_short_word_and_a_pause_are_looked_at_together_with_the_rest(self):
        w = World()  # (嗯，……: the recognizer needs what comes after it)
        w.hear("先别发" + "-" * 7 + "把第二段删掉")
        self.assertIn("先别发把第二段删掉。", [text for _, _, text in w.looks])

    def test_a_long_silence_is_not_looked_at(self):
        """With the talk key you may think for minutes: what comes then is seen as soon as ever, and no look takes long."""
        for first in ("第一列写名字第二列写电话号码还有住址", "可以"):
            w = World(silence=float("inf"))
            w.says(first + "-" * 600 + "然后按入职的时间排序" + "-" * 6)
            again = (len(first) * 6 + 600 * 3) / SECOND  # when you go on
            w.go_on(again)
            n = len(w.looks)
            self.assertEqual(w.texts[-1], first)
            w.go_on(4)
            seen = next(at for at, text in w.shown if "然" in text) - w.began
            self.assertLess(seen - again, 0.9, first)
            self.assertLess(max(long for _, long, _ in w.looks[n:]), 3.5, first)
            self.assertEqual(w.texts[-1], first + "。然后按入职的时间排序")

    def test_a_noise_in_a_pause_adds_nothing(self):
        w = World()
        w.says("第一列写名字第二列写电话号码还有住址" + "-" * 9 + "~~~嗯~" + "-" * 30 + "好的" + "-" * 6)
        w.go_on(6.0)
        self.assertIn("嗯。", [text for _, _, text in w.looks])
        self.assertEqual(w.texts[-1], "第一列写名字第二列写电话号码还有住址")
        w.go_on(4.0)
        self.assertEqual(w.texts[-1], "第一列写名字第二列写电话号码还有住址。好的")

    def test_no_full_stop_where_it_was_cut(self):
        w = World()
        got = w.hear("第一列写名字第二列写电话号码还有住址" * 5 + "-" * 6)
        self.assertGreater(len([x for x in w.looks if x[1] < 11 and x[0] - 1000 > 12]), 1)
        self.assertEqual(got[-1], "第一列写名字第二列写电话号码还有住址" * 5)

    def test_you_finish_during_a_look(self):
        """What it has not begun to read is left to the recognition that counts."""
        w = World(0.05)
        w.says(WORDS)
        w.go_on(5)
        n, seen = len(w.looks), w.read

        def last(samples):
            w.live.ended()
            return seen(samples)
        w.live.read = last
        w.now += 8  # (it was held up: so there is more than one piece to read)
        shown = list(w.shown)
        w.live.step()
        self.assertEqual((len(w.looks), w.shown), (n + 1, shown))

    def test_a_long_sentence_without_a_pause(self):
        w = World()
        got = w.hear(LONG * 3 + "-" * 8)
        self.assertLessEqual(max(long for _, long, _ in w.looks), live_text.LONGEST)
        whole = WORDS * 3
        shown = got[-1].replace("。", "")
        self.assertEqual(len(got[-1]), live_text.SHOWN)
        self.assertTrue(whole.endswith(shown), (shown, whole[-live_text.SHOWN:]))  # cut between two characters, none lost, none twice

    def test_a_slow_computer(self):
        """However long a look takes: about a quarter of the time goes into it, and it is given less sound at once. (With 0.3 it cannot follow.)"""
        for pace, share, seen in ((0.05, 0.27, 0.85), (0.1, 0.3, 0.85), (0.3, 0.55, 0.3)):
            w = World(pace)
            w.hear(LONG + "-" * 6)
            took = sum(pace * long for _, long, _ in w.looks[:-1])
            self.assertLess(took / (w.looks[-1][0] - 1000.0), share, pace)
            self.assertLessEqual(max(long for _, long, _ in w.looks), max(live_text.SHORTEST, live_text.TOO_LONG / pace) + 0.1, pace)
            self.assertTrue(WORDS.startswith(w.texts[-1].replace("。", "")), w.texts[-1])
            self.assertGreater(len(w.texts[-1].replace("。", "")), seen * len(WORDS), pace)
        self.assertEqual(World(0.05).hear(LONG, 2.0)[-1].replace("。", ""), WORDS)

    def test_what_is_too_much_for_one_look_is_left_for_the_next(self):
        """... and not lost, although the last look had been to the end of what was said by then."""
        w = World(0.05)
        first = "第一列写名字第二列写电话号码还有住址"
        w.says(first + "-" * 14 + WORDS * 2 + "-" * 6)
        w.go_on(4.8)
        self.assertEqual(w.texts[-1], first)
        w.now += 26  # it was held up
        n = len(w.looks)
        w.go_on(9)
        self.assertLessEqual(max(long for _, long, _ in w.looks[n:]), 10.1)
        self.assertEqual(w.texts[-1], first + "。" + WORDS * 2)
        self.assertLess(w.looks[n + 1][0] - w.looks[n][0] - 0.05 * w.looks[n][1], 0.7)  # soon: there is something left

    def test_the_last_word_is_heard_to_its_end(self):
        """A slow look came right after it: before it stays as it is, there is one more."""
        w = World(0.3, silence=float("inf"))
        w.says("第一列写名字第二列写电话号码" + "-" * 80)
        w.now += 14 * 6 / SECOND + 0.05
        self.assertTrue(w.live.step())
        w.go_on(6)
        self.assertEqual(len(w.looks), 2)
        self.assertGreater(w.looks[1][1] - w.looks[0][1], live_text.PAUSE - 0.1)
        w.go_on(6)
        self.assertEqual(len(w.looks), 2)

    def test_the_whole_sentence_is_not_kept_waiting(self):
        """In the quiet at the end a look must be over before the sentence is."""
        w = World(0.3)
        w.hear(WORDS[:20] + "-" * 20)
        end = w.began + 20 * 6 / SECOND + 2.0
        self.assertTrue(w.looks)
        for at, long, _ in w.looks:
            if at > end - 2.0 + live_text.PAUSE / 2:
                self.assertLessEqual(at + 0.3 * long, end + 0.1)
        w = World(silence=float("inf"), pace=0.3)  # the talk key: only you know when it is over
        w.hear(WORDS[:20] + "-" * 60)
        self.assertEqual(w.texts[-1], WORDS[:20])

    def test_a_faint_voice_and_a_room_that_is_not_quite_silent(self):
        for gate, level, looked in ((0.0, 0.0005, False), (0.0, 0.002, True), (0.0012, 0.002, True), (0.003, 0.002, False)):
            sound, seen = [np.full(audio.BLOCK, level, np.float32)] * 40, []
            live = LiveText(lambda: audio.Said(sound, sound, gate), lambda x: seen.append(len(x)) or "你好。", lambda t: None, clock=lambda: 5.0)
            live.step()
            self.assertEqual(bool(seen), looked, (gate, level))

    def test_remembered_words(self):
        w = World(right=lambda text: text.replace("粥报", "周报"))
        self.assertEqual(w.hear("写粥报" + "-" * 6)[-1], "写周报")


class OverTests(unittest.TestCase):
    def test_what_is_shown_stays_until_the_whole_is_known(self):
        w = World()
        w.hear("查一下高铁" + "-" * 5)
        w.whose = None  # the voice side has it
        w.live.ended()
        w.go_on(3)
        self.assertEqual(w.texts[-1], "查一下高铁")
        w.live.over()
        self.assertEqual(w.texts[-1], "")
        self.assertFalse(w.live.step())

    def test_it_does_not_stay_for_good(self):
        w = World()
        w.hear("查一下高铁" + "-" * 5)
        w.whose = None
        w.live.ended()
        self.assertTrue(w.live.step(), "somebody has to notice when it has taken too long")
        w.go_on(live_text.GIVEN_UP + 1)
        self.assertEqual(w.texts[-1], "")
        self.assertFalse(w.live.step())
        w.hear("还有机票" + "-" * 5)
        w.whose = None
        w.live.ended()
        w.live.over()
        self.assertEqual(w.texts[-1], "")

    def test_dropped(self):
        w = World()
        w.hear("查一下高铁")
        w.whose = None
        self.assertFalse(w.live.step())
        self.assertEqual(w.texts[-1], "")
        n = len(w.shown)
        w.live.over()
        self.assertEqual(len(w.shown), n)

    def test_you_go_on_while_the_last_sentence_is_recognized(self):
        w = World()
        w.hear("查一下高铁" + "-" * 5)
        w.live.ended()
        w.hear("还有机票")
        self.assertEqual(w.texts[-1], "还有机票"[:len(w.texts[-1])])
        self.assertTrue(w.texts[-1])
        n = len(w.shown)
        w.live.over()  # the first of the two: nothing of it is there any more
        self.assertEqual(len(w.shown), n)
        w.whose = None
        w.live.ended()
        w.live.over()
        self.assertEqual(w.texts[-1], "")

    def test_the_next_sentence_is_said_too_before_the_last_one_is_known(self):
        w = World()
        w.hear("查一下高铁" + "-" * 5)
        w.live.ended()
        w.hear("还有机票" + "-" * 5)
        w.whose = None
        w.live.ended()
        w.live.over()
        self.assertEqual(w.texts[-1], "还有机票")
        w.live.over()
        self.assertEqual(w.texts[-1], "")

    def test_a_look_that_comes_too_late(self):
        """While it was being recognized the sentence was dropped, or sent and answered, and another one has begun."""
        for then in (None, []):
            w = World()
            w.says("查一下高铁")
            w.now += 1.2
            seen = w.read

            def slow(samples):
                text = seen(samples)
                w.live.ended()
                w.live.over()
                w.whose = then
                return text
            w.live.read = slow
            w.live.step()
            self.assertEqual((len(w.looks), [t for t in w.texts if t]), (1, []))

    def test_the_next_sentence_begins_anew(self):
        w = World()
        w.hear("第一列写名字第二列写电话号码还有住址" + "-" * 9)
        got = w.hear("好的" + "-" * 5)
        self.assertEqual(got[-1], "好的")
        self.assertIn("", got)


class ThreadTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("TICK", 0.005), ("EVERY", 0.01)):
            p = mock.patch.object(live_text, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.shown, self.said = [], None
        self.live = LiveText(lambda: self.said, lambda x: read(x), self.shown.append)
        self.addCleanup(self.live.stop)

    def test_it_looks_when_there_is_sound_and_ends(self):
        asked, others = [], threading.enumerate()
        self.live.said = lambda: asked.append(1) or self.said
        mine = lambda: [t for t in threading.enumerate() if t.name == "live-text" and t not in others]  # noqa: E731
        self.live.start()
        self.assertEqual([t.daemon for t in mine()], [True])
        self.said = audio.Said([], spoken("你好"), 0.003)
        time.sleep(0.05)
        self.assertEqual((self.shown, asked), ([], []))  # nobody has said that there is sound
        self.live.listening()
        self.assertTrue(until(lambda: self.shown == ["你好"]))
        asked.clear()
        time.sleep(0.1)
        self.assertLessEqual(len(asked), 0.1 / live_text.TICK + 1)  # it rests between two glances
        self.said = None
        self.assertTrue(until(lambda: self.shown[-1] == ""))
        time.sleep(0.03)
        asked.clear()
        time.sleep(0.05)
        self.assertEqual(asked, [])
        self.live.stop()
        self.assertTrue(until(lambda: not mine()))

    def test_an_error_does_not_end_it(self):
        self.live.read = mock.Mock(side_effect=["你好。", RuntimeError("no memory"), "你好吗。"])
        self.said = audio.Said([], spoken("你好"), 0.003)
        real, slept = time.sleep, []
        with mock.patch.object(live_text.time, "sleep", lambda s: slept.append(s) or real(min(s, 0.01))), self.assertLogs("voiceclaude.live_text", "ERROR"):
            self.live.start()
            self.live.listening()
            self.assertTrue(until(lambda: self.shown == ["你好"]))
            self.said = self.said._replace(sound=spoken("你好吗"))
            self.assertTrue(until(lambda: self.shown == ["你好", ""]))  # what was there is not left standing
            self.assertTrue(until(lambda: 5 in slept))
            self.said = self.said._replace(sound=spoken("你好吗你好"))
            self.live.listening()
            self.assertTrue(until(lambda: self.shown[-1] == "你好吗"))


class WordsTests(unittest.TestCase):
    def test_presentable(self):
        for raw, want in (("你好。", "你好"), ("你好，", "你好"), ("好了吗？", "好了吗？"), ("。", ""), ("", ""), ("Hello.", "Hello"), ("3.5", "3.5"), ("一" * 300, "一" * live_text.SHOWN)):
            self.assertEqual(presentable(raw), want)

    def test_a_noise(self):
        for words in ("그.", "嗯。", "어.", ".", "", " ", "아", "ん。", "I.", "The.", "Yeah.", "Okay.", "哦。", "我."):
            self.assertTrue(live_text.a_noise(words), words)
        for words in ("好。", "对。", "3.", "안녕하세요。", "I see.", "然后。", "No.", "我们。", "嗯，好的。"):
            self.assertFalse(live_text.a_noise(words), words)

    def test_joined(self):
        for a, b, want in (("你好。", "再见。", "你好。再见。"), ("open the", "door", "open the door"), ("用 Python", "写", "用 Python写"), ("用", "Python", "用Python"), ("", "a", "a"), ("a", "", "a"), ("one.", "Two", "one.Two")):
            self.assertEqual(joined(a, b), want)


class Enough(Exception):
    """The microphone has no more to give."""


class Microphone(list):
    """The voice side's queue of sound, with these blocks in it; before each of them it looks at what is shown, as the thread of its own would."""

    def __init__(self, blocks, w):
        super().__init__(blocks)
        self.w = w

    def get(self):
        if self.w.looking:
            self.w.clock += 1 / SECOND
            self.w.live.step()
        if not self:
            raise Enough
        return self.pop(0)


class VoiceCase(Case):
    """The voice side with a detector that takes every loud block for speech."""

    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(audio.sherpa_onnx, "VoiceActivityDetector", mock.Mock()), mock.patch.object(voice_loop.threading, "Thread", self.thread)):
            p.start()
            self.addCleanup(p.stop)
        self.threads = []
        self.window()

    def window(self, looking=True):
        w = self.w = Window()
        w.clock, w.looking = 1000.0, looking
        w.live.clock = lambda: w.clock
        w.endpointer, w.answer_endpointer = audio.Endpointer(2.0), audio.Endpointer(0.8, min_speech=0.15)
        for ear in (w.endpointer, w.answer_endpointer):
            ear._speech = lambda chunk: float(chunk[0]) > ROOM * 2
        w.recognizer.transcribe.side_effect = self.read
        self.reads = []
        self.threads.clear()  # (the client's own)
        return w

    def read(self, samples, sure=True):
        self.reads.append(samples)
        self.sure = sure
        return read(samples)

    def thread(self, target=None, args=(), **more):
        """What would be recognized in a thread waits here."""
        self.threads.append((target, args))
        return mock.Mock()

    def hear(self, script, state=None):
        if state:
            self.w.state = state
        self.w.audio_q = Microphone(spoken(script), self.w)
        with self.assertRaises(Enough):
            self.w._audio_worker()

    def hearing(self):
        """What was shown of it, one after the other."""
        got = []
        while not self.w.ui_q.empty():
            item = self.w.ui_q.get()
            if item[0] == "hearing":
                got.append(item[1])
        return got


class VoiceTests(VoiceCase):
    def test_while_it_records(self):
        self.w._start_recording()
        self.hear("帮我查一下")
        self.assertEqual(self.hearing()[-1][:4], "帮我查一")
        self.assertFalse(self.sure, "the numbers are looked at when you have finished")
        self.w._on_tap()
        self.assertEqual(self.w.state, BUSY)
        self.assertEqual(self.hearing(), [])  # it stays, until the whole of it is known
        target, args = self.threads.pop()
        with mock.patch.object(self.w, "_route", return_value=None) as route:
            target(*args)
        route.assert_called_once()
        self.assertEqual(route.call_args[0][0], "帮我查一下。")  # what is sent: all of it, as the recognizer has it
        self.assertTrue(self.sure)
        self.assertEqual(self.hearing(), [""])
        np.testing.assert_array_equal(self.reads[-1], np.concatenate(spoken("帮我查一下")))

    def test_a_faint_microphone_while_it_records(self):
        """In a conversation a voice must be louder than min_level. With the key you say that you speak."""
        self.w.endpointer.floor = 0.0003
        self.w.state, self.w.record_buf = RECORDING, []
        quiet = [b / 25 for b in spoken("帮我查一下")]  # 0.002
        self.w.audio_q = Microphone(quiet, self.w)
        self.w.recognizer.transcribe.side_effect = lambda x, sure=True: "帮我。"
        with self.assertRaises(Enough):
            self.w._audio_worker()
        self.assertEqual(self.hearing(), ["帮我"])

    def test_a_room_that_was_loud_just_before(self):
        """Music, turned off as the key is pressed: the room's level is not followed while it records."""
        self.w.endpointer.floor = 0.03
        self.w._start_recording()
        self.hear("帮我查一下")
        self.assertTrue(self.hearing())

    def test_in_a_conversation(self):
        self.w.conversation = True
        self.hear("----查一下高铁" + "-" * 10, LISTENING)
        self.assertEqual(self.hearing()[-1], "查一下高铁")
        self.assertEqual(self.threads, [])
        self.hear("-" * 11)
        self.assertEqual((self.w.state, len(self.threads)), (BUSY, 1))
        self.assertEqual(self.hearing(), [])

    def test_all_that_is_sent_is_the_same_without_it(self):
        """The switch, and the looking itself, change nothing in the sound that is recognized in the end."""
        script = "--查一下" + "-" * 8 + "明天的高铁" + "-" * 21 + "---还有机票" + "-" * 21
        got = []
        for on, looking in ((True, True), (True, False), (False, True)):
            self.window(looking).cfg.live_text = on
            self.w.conversation = True
            self.hear(script, LISTENING)
            got.append([args[0] for _, args in self.threads])
            self.assertEqual(len(got[-1]), 2)
            self.assertEqual(any(self.hearing()), on and looking)
        for a, b, c in zip(*got):
            np.testing.assert_array_equal(a, b)
            np.testing.assert_array_equal(a, c)

    def test_while_it_works(self):
        for conversation, barge_in, seen in ((True, True, True), (True, False, False), (False, True, False)):
            self.window()
            self.w.conversation, self.w.cfg.barge_in, self.w.turn_open = conversation, barge_in, True
            self.hear("查一下高铁", BUSY)
            self.assertEqual(any(self.hearing()), seen, (conversation, barge_in))

    def test_where_you_are_heard_at_this_moment(self):
        """Half a sentence may still be in an ear that nobody listens with any more."""
        w = self.w
        for ear, script in ((w.endpointer, "一二三四"), (w.answer_endpointer, "五六七八")):
            for block in spoken(script):
                ear.feed(block)
        w.record_buf = spoken("九")
        long, short, key = w.endpointer.buf, w.answer_endpointer.buf, w.record_buf
        yes, words = mock.Mock(kind="approve", listening=True), mock.Mock(kind="ask", listening=True)
        with mock.patch.object(w, "_ear", lambda a: w.answer_endpointer if a.kind == "approve" else w.endpointer):
            for state, more, want in ((IDLE, {}, None), (RECORDING, {}, key), (RECORDING, {"muted": True}, key), (LISTENING, {}, long), (LISTENING, {"muted": True}, None),
                                      (BUSY, {}, None), (BUSY, {"conversation": True}, long), (BUSY, {"conversation": True, "barge_in": False}, None),
                                      (APPROVING, {}, None), (APPROVING, {"approval": yes}, short), (APPROVING, {"approval": words}, long),
                                      (APPROVING, {"approval": mock.Mock(kind="approve", listening=False)}, None),
                                      (APPROVING, {"approval": mock.Mock(kind="approve", listening=False), "conversation": True}, short)):
                w.state, w.conversation, w.muted, w.approval = state, more.get("conversation", False), more.get("muted", False), more.get("approval")
                w.cfg.barge_in = more.get("barge_in", True)
                said = w._being_said()
                self.assertIs(said and said.whose, want, (state, more))
        for name in ("recognizer", "endpointer"):  # the sound has not been loaded
            w.state, w.muted = LISTENING, False
            with mock.patch.object(w, name, None):
                self.assertIsNone(w._being_said())

    def test_only_the_wake_word_is_listened_for(self):
        self.hear("查一下高铁", IDLE)
        self.assertEqual((self.hearing(), self.reads), ([], []))

    def test_muted(self):
        self.w.conversation = True
        self.hear("查一下", LISTENING)
        self.assertTrue(self.hearing()[-1])
        with self.w.lock:
            self.w._flip_mute()
        self.hear("高铁")
        self.assertEqual(self.hearing(), [""])

    def test_switched_off_in_the_middle(self):
        self.w.conversation = True
        self.hear("查一下", LISTENING)
        self.assertTrue(self.hearing()[-1])
        self.w.cfg.live_text = False
        self.hear("高铁")
        self.assertEqual(self.hearing(), [""])

    def test_a_question(self):
        """可以 or 不行 is listened to by an ear of its own; an answer in words by the other one."""
        for kind, ear in (("approve", "answer_endpointer"), ("ask", "endpointer")):
            self.window()
            self.w.conversation = True
            self.in_a_turn()
            self.ask(kind=kind, options=[{"label": "甲"}, {"label": "乙"}])
            self.w.speaker.read()
            self.assertEqual(self.w.state, APPROVING)
            self.hearing()
            self.hear("先不要删")
            self.assertTrue(getattr(self.w, ear).active, kind)
            self.assertEqual(self.hearing()[-1][:3], "先不要", kind)
            self.hear("-" * 22)
            target, args = self.threads.pop()
            self.assertEqual(self.hearing(), [])
            target(*args)
            self.assertEqual(self.hearing()[0], "", kind)

    def test_a_question_that_nobody_listens_to(self):
        self.in_a_turn()
        self.ask()
        self.w.approval.listening = False
        self.hear("先不要删")
        self.assertEqual(self.hearing(), [])

    def test_the_whole_cannot_be_recognized(self):
        self.w._start_recording()
        self.hear("帮我查一下")
        self.w._on_tap()
        target, args = self.threads.pop()
        self.w.recognizer.transcribe.side_effect = RuntimeError("no memory")
        with self.assertLogs("voiceclaude.app", "ERROR"):
            target(*args)
        self.assertEqual(self.hearing()[-1], "")

    def test_nothing_is_acted_on_before_the_end(self):
        self.w.conversation = True
        with mock.patch.object(self.w, "_route") as route, self.assertNoLogs("voiceclaude.app", "INFO"):
            self.hear("结束对话" + "-" * 10, LISTENING)
        route.assert_not_called()
        self.assertEqual((self.w.conversation, self.w.state, self.hearing()[-1]), (True, LISTENING, "结束对话"))


class DropTests(VoiceCase):
    def test_what_is_being_said_is_not_sent(self):
        self.w._start_recording()
        self.hear("帮我查一下")
        with mock.patch.object(self.w, "_status") as status, mock.patch.object(audio, "tone") as tone:
            self.assertTrue(self.w._drop_said())
        self.assertEqual((self.w.state, self.w.record_buf, status.call_args, tone.call_args), (IDLE, [], mock.call("空闲"), mock.call("stop")))
        self.hear("--")
        self.assertEqual(self.hearing()[-1], "")
        self.w.conversation = True
        self.hear("查一下高铁", LISTENING)
        self.assertTrue(self.w._drop_said())
        self.hear("-" * 30)
        self.assertEqual((self.w.state, self.threads), (LISTENING, []))
        self.hear("还有机票" + "-" * 21)
        self.assertEqual(len(self.threads), 1)

    def test_nor_is_the_rest_of_it(self):
        self.w.conversation = True
        self.hear("帮我把这封邮件", LISTENING)
        self.assertTrue(self.w._drop_said())
        self.hear("发给" + "-" * 8 + "客户" + "-" * 8 + "吧")  # no pause yet
        self.assertEqual((self.hearing()[-1], self.threads), ("", []))
        self.hear("-" * 9 + "还有机票" + "-" * 21)
        (_, (sound,)), = self.threads
        self.assertEqual(read(sound), "还有机票。")

    def test_dropped_in_a_pause(self):
        """You have read it, and say it once more."""
        self.w.conversation = True
        self.hear("查一下搞铁" + "-" * 9, LISTENING)
        self.assertTrue(self.w._drop_said())
        self.hear("查一下高铁" + "-" * 21)
        (_, (sound,)), = self.threads
        self.assertEqual(read(sound), "查一下高铁。")

    def test_the_rest_of_it_is_no_yes(self):
        self.w.conversation = True
        self.in_a_turn()
        self.ask()
        self.w.speaker.read()
        self.hear("先等一下现在还不")
        self.assertTrue(self.w._drop_said())
        self.hear("可以" + "-" * 12)
        self.assertEqual((self.threads, list(self.w.asks)), ([], ["r1"]))
        self.hear("不要" + "-" * 12)
        (_, (_, sound, _)), = self.threads
        self.assertEqual(read(sound), "不要。")

    def test_what_waited_behind_a_recording(self):
        """A sentence that a rewind held up goes out now; and an answer that has begun meanwhile is still being given."""
        self.w._start_recording()
        self.hear("帮我查一下")
        self.w.queued = ["第一句"]
        self.assertTrue(self.w._drop_said())
        self.assertEqual((self.w.state, self.w.queued, [t for t, _ in self.threads]), (BUSY, [], [self.w._say]))
        self.window()
        self.w._start_recording()
        self.hear("帮我查一下")
        self.w.turn_open = True
        self.assertTrue(self.w._drop_said())
        self.assertEqual(self.w.state, BUSY)
        self.w.turn_open = False
        self.w._check_turn_finished()
        self.assertEqual(self.w.state, IDLE)
        self.w._start_recording()
        self.hear("帮我查一下")
        self.w.speaker.say("十分钟到了。")  # something is being read out
        with mock.patch.object(self.w, "_status") as status:
            self.assertTrue(self.w._drop_said())
            self.assertEqual((self.w.state, status.call_args), (BUSY, mock.call("在说…")))
            self.w.speaker.read()
            self.assertEqual((self.w.state, status.call_args), (IDLE, mock.call("空闲")))

    def test_said_over_its_voice(self):
        self.w.conversation = self.w.turn_open = True
        self.hear("查一下高铁明天早上", BUSY)
        self.w.player.duck.assert_called_with(True)
        self.assertTrue(self.w.cut)
        self.assertTrue(self.w._drop_said())
        self.w.player.duck.assert_called_with(False)
        self.assertEqual((self.w.cut, self.w.state, self.threads), (False, BUSY, []))

    def test_while_it_is_being_recognized(self):
        """You have finished; the words are still there to be read, and so is the ×."""
        for conversation in (False, True):
            with self.subTest(conversation=conversation):
                self.window()
                if conversation:
                    self.w.conversation = True
                    self.hear("查一下高铁" + "-" * 21, LISTENING)
                else:
                    self.w._start_recording()
                    self.hear("查一下高铁")
                    self.w._on_tap()
                self.assertNotEqual(self.hearing()[-1], "")
                self.assertTrue(self.w._drop_said())
                self.assertEqual(self.hearing(), [""])
                self.assertFalse(self.w._drop_said(), "there is nothing left to drop")
                (target, args), = self.threads
                with mock.patch.object(self.w, "_note") as note, mock.patch.object(self.w, "_route") as route, mock.patch.object(self.w, "_status") as status:
                    target(*args)
                self.assertEqual((route.called, note.called, self.w.pending), (False, False, {}))
                self.assertEqual(status.call_args, mock.call("在听…" if conversation else "空闲"))
                self.assertEqual((self.w.state, self.w.transcribing), (LISTENING if conversation else IDLE, 0))

    def test_only_the_last_of_two(self):
        self.w.conversation, self.w.queued = True, []
        self.hear("第一句话" + "-" * 21, LISTENING)
        self.assertEqual(self.w.state, BUSY)
        self.hear("第二句话" + "-" * 21)
        self.assertTrue(self.w._drop_said())
        with mock.patch.object(self.w, "_route", return_value=None) as route:
            for target, args in list(self.threads):
                target(*args)
        self.assertEqual([c.args[0] for c in route.call_args_list], ["第一句话。"])

    def test_an_answer_that_is_being_recognized(self):
        self.w.conversation = True
        self.in_a_turn()
        self.ask()
        self.w.speaker.read()
        self.hear("可以" + "-" * 12)
        self.assertTrue(self.w._drop_said())
        (target, args), = self.threads
        target(*args)
        self.assertEqual((list(self.w.asks), self.w.state, self.w.pending), (["r1"], APPROVING, {}))
        self.hear("可以" + "-" * 12)  # it is still being listened for
        target, args = self.threads[-1]
        target(*args)
        self.assertEqual(list(self.w.asks), [])

    def test_an_answer_the_recognizer_fails_on(self):
        self.w._ended(sound := spoken("可以")[0])
        self.w.recognizer.transcribe.side_effect = RuntimeError
        with self.assertLogs(voice_loop.log.name.rsplit(".", 1)[0], "ERROR"):
            self.w._answer(mock.Mock(), sound)
        self.assertEqual((self.w.pending, self.w.live._waiting), ({}, 0))

    def test_what_waited_to_go_out_with_it(self):
        """The last answer ended while you were recording, with a sentence of yours still waiting. What you recorded says nothing, or is not sent."""
        for drop in (True, False):
            with self.subTest(drop=drop):
                self.window()
                self.w._start_recording()
                self.hear("查一下高铁" if drop else "嗯嗯嗯嗯")
                self.w.queued = ["第一句"]
                self.w._on_tap()
                if drop:
                    self.assertTrue(self.w._drop_said())
                target, args = self.threads.pop()
                with mock.patch.object(self.w, "_note") as note:
                    target(*args)
                self.assertEqual(note.mock_calls, [] if drop else [mock.call("（没听清）")])
                self.assertEqual((self.w.state, self.w.queued, [t for t, _ in self.threads]), (BUSY, [], [self.w._say]))

    def test_the_words_go_at_once(self):
        """Not only when the look that is running is over, which may take half a second on a slow computer; and it does not bring them back."""
        self.w._start_recording()
        self.hear("帮我查一下")
        self.assertNotEqual(self.hearing()[-1], "")
        self.w.clock += 5
        self.w.record_buf += spoken("明天的高铁")
        self.w.recognizer.transcribe.side_effect = lambda x, sure=True: self.assertTrue(self.w._drop_said()) or "帮我查一下明天的。"
        self.w.live.step()
        self.assertEqual(self.hearing(), [""])
        self.w.live.step()
        self.assertEqual(self.hearing(), [])

    def test_nothing_there(self):
        self.assertFalse(self.w._drop_said())
        self.w._start_recording()
        self.hear("帮我查一下")
        self.w._on_tap()
        with mock.patch.object(self.w, "_route", return_value=None):
            target, args = self.threads.pop()
            target(*args)
        self.assertFalse(self.w._drop_said(), "it has been sent")


class RecognizerTests(unittest.TestCase):
    def test_no_more_threads_than_processors(self):
        """With more of them it is six times slower: they wait for each other."""
        for processors, asked, want in ((2, 0, 2), (4, 0, 4), (32, 0, 8), (None, 0, 4), (32, 3, 3)):
            with mock.patch.object(asr.sherpa_onnx, "OfflineRecognizer") as model, mock.patch.object(asr.os, "cpu_count", return_value=processors):
                asr.Recognizer(asked).get()
            how = model.from_sense_voice.call_args.kwargs
            self.assertEqual((how["num_threads"], how["use_itn"], how["language"]), (want, True, "auto"), (processors, asked))

    def test_what_it_hears(self):
        with mock.patch.object(asr.sherpa_onnx, "OfflineRecognizer"):
            r = asr.Recognizer()
            rec = r.get()
        stream, sound = rec.create_stream.return_value, np.ones(10, np.float32)
        stream.result.text = " 你好。 "
        self.assertEqual(r.transcribe(sound), "你好。")
        self.assertEqual(stream.accept_waveform.call_args, mock.call(audio.SAMPLE_RATE, sound))
        rec.decode_stream.assert_called_once_with(stream)

    def test_one_at_a_time(self):
        with mock.patch.object(asr.sherpa_onnx, "OfflineRecognizer"):
            r = asr.Recognizer()
            rec = r.get()
        at_once, most = [], []

        def decode(stream):
            at_once.append(1)
            time.sleep(0.02)
            most.append(len(at_once))
            at_once.pop()
        rec.decode_stream = decode
        threads = [threading.Thread(target=r.transcribe, args=(np.zeros(10, np.float32),)) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(10)
        self.assertEqual(most, [1] * 4)


class EndpointerTests(unittest.TestCase):
    def test_what_there_is_so_far(self):
        with mock.patch.object(audio.sherpa_onnx, "VoiceActivityDetector", mock.Mock()):
            ear = audio.Endpointer(2.0)
        ear._speech = lambda chunk: chunk[0] > 0.01
        voice, quiet = np.full(audio.BLOCK, 0.05, np.float32), np.full(audio.BLOCK, 0.0005, np.float32)
        for _ in range(20):
            ear.feed(quiet)
        self.assertIsNone(ear.so_far())
        for _ in range(ear.min_speech_blocks - 1):
            ear.feed(voice)
        self.assertIsNone(ear.so_far(), "a cough")
        ear.feed(voice)
        said = ear.so_far()
        self.assertEqual((len(said.sound), said.whose is ear.buf, said.sound is ear.buf), (len(ear.buf), True, False))
        self.assertAlmostEqual(said.left, 2.0, delta=0.05)
        for _ in range(31):
            ear.feed(quiet)
        self.assertAlmostEqual(ear.so_far().left, 1.0, delta=0.05)
        self.assertEqual(len(said.sound) + 31, len(ear.buf))  # what was looked at has not grown under the look
        self.assertGreater(said.gate, 0.0005)
        ear.reset()
        self.assertIsNone(ear.so_far())

    def test_dropped_up_to_a_pause(self):
        with mock.patch.object(audio.sherpa_onnx, "VoiceActivityDetector", mock.Mock()):
            ear = audio.Endpointer(2.0)
        ear._speech = lambda chunk: chunk[0] > 0.001
        voice, fan = np.full(audio.BLOCK, 0.05, np.float32), np.full(audio.BLOCK, 0.002, np.float32)  # (the detector takes the fan for speech)
        feed = lambda chunk, n: [ear.feed(chunk) for _ in range(n)]  # noqa: E731
        feed(voice, 20)
        ear.drop()
        feed(voice, 5)
        feed(fan, 24)
        feed(voice, 1)
        self.assertFalse(ear.active)
        feed(fan, 25)
        self.assertEqual(ear.pre, [])  # nothing of it in front of the next sentence
        feed(voice, 1)
        self.assertTrue(ear.active)
        ear.silence_blocks = 15  # 停顿多久: half a second
        ear.drop()
        feed(fan, 15)
        feed(voice, 1)
        self.assertTrue(ear.active)
        ear.drop()
        ear.reset()
        feed(voice, 1)
        self.assertTrue(ear.active)


class SwitchTests(unittest.TestCase):
    def test_tool_and_phrases(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["set_live_text"].parameters["properties"]), ["on"])
        with mock.patch.object(mcp_server, "call", return_value="好") as call:
            for on in (True, False):
                asyncio.run(mcp_server.server.call_tool("set_live_text", {"on": on}))
        self.assertEqual(call.mock_calls, [mock.call("set_live_text", on=True), mock.call("set_live_text", on=False)])
        for where in (switchboard.FRONTEND_PATHS, REQUEST_PATHS, plan.LOOKS):
            self.assertIn("set_live_text", where)
        self.assertNotIn("set_live_text", task_runs.ALONE)
        self.assertIn("set_live_text", prompts.MANAGER_PROMPT if hasattr(prompts, "MANAGER_PROMPT") else Path(prompts.__file__).read_text("utf-8"))
        for said, want in (("边说边出字", "on"), ("好，打开边说边出字。", "on"), ("把边说边出字打开吧", "on"), ("开边说边出字", "on"), ("恢复边说边出字", "on"), ("关掉边说边出字", "off"), ("把边说边出字关了", "off"),
                           ("不要边说边出字了", "off"), ("关边说边出字", "off"), ("边说边出字关了", "off")):
            self.assertEqual(textmod.fixed_phrase(said), f"live_text_{want}", said)
        for said in ("边说边出字？", "关掉边说边出字?", "说完再出字", "说话时别出字", "边说边出字是什么", "怎么关掉边说边出字", "边说边出字怎么这么慢", "你说话的时候出字吗", "说完再改这个字", "把这行字关掉", "边说边做"):
            self.assertIsNone(textmod.fixed_phrase(said), said)

    def test_kept_in_the_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        f = tmp / "config.toml"
        self.assertTrue(config.load(f).live_text, "on unless it is switched off")
        f.write_text("[audio]\nsilence_seconds = 1.5  # mine\n", "utf-8")
        config.save("audio", "live_text", False, f)
        self.assertEqual((config.load(f).live_text, config.load(f).silence_seconds), (False, 1.5))
        self.assertTrue(config.load(Path(config.__file__).parents[1] / "config.example.toml").live_text)
