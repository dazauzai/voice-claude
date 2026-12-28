"""The questions that wait for you, on the voice side (voice_asks.py): which one has the voice, how long it is listened to,
and what your keys, your words and a click do to it. No window, no sound, no service: the clock is moved by hand."""
import time
import unittest
from unittest import mock

import numpy as np

from tests import word_lists
from voiceclaude import config, voice_loop, words
from voiceclaude.app_attachments import AttachmentsMixin
from voiceclaude.app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING
from voiceclaude.voice_asks import Ask, Given

SAMPLES = np.zeros(1600, np.float32)


class Ear:
    """An endpointer that hears what the test says."""

    def __init__(self):
        self.active, self.heard, self.resets, self.speech_seconds = False, None, 0, 0.0

    def reset(self):
        self.active, self.resets = False, self.resets + 1

    def finish(self):
        heard, self.heard = self.heard, None
        return heard

    feed = lambda self, chunk: self.finish()  # noqa: E731
    observe = lambda self, chunk: None  # noqa: E731


class Mouth:
    """A speaker: what it was given to say, and what of that would still be heard. It begins to say something at once, and is
    done with it when the test says so."""

    def __init__(self, on_idle=lambda: None, on_play=lambda text: None):
        self.said, self.waiting, self.quiet, self.on_idle, self.on_play = [], [], False, on_idle, on_play

    def say(self, text, unless=None, how=None):
        how = how or (lambda it_goes: None)
        if self.quiet:
            how("cut")
            return
        self.said.append(text)
        self.waiting.append((text, unless, how))
        if len(self.waiting) == 1:
            self._begin()

    def _begin(self):
        """The first of those that are still wanted."""
        while self.waiting and self.waiting[0][1] and self.waiting[0][1]():
            self.waiting.pop(0)[2]("cut")
        if self.waiting:
            self.on_play(self.waiting[0][0])
            self.waiting[0][2]("begins")

    def heard(self) -> list[str]:
        """The sentence that is being said, and what would come after it."""
        return [t for t, unless, _ in self.waiting if not (unless and unless())]

    def idle(self):
        return not self.heard()

    def stuck(self, after=60.0):
        return False

    def read(self, n=99):
        """So many sentences are heard to their end."""
        for _ in range(min(n, len(self.waiting))):
            if self.waiting:
                _, unless, how = self.waiting.pop(0)
                how("cut" if unless and unless() else "over")
                self._begin()
                if not self.waiting:
                    self.on_idle()

    def stop(self):
        dropped, self.waiting = self.waiting, []
        for _, _, how in dropped:
            how("cut")
        if dropped:
            self.on_idle()


class Window(voice_loop.VoiceLoop, AttachmentsMixin):
    """A window that writes down what it is told to show."""

    def __init__(self):
        super().__init__(config.Config())
        self.shown = []
        self.client = mock.Mock(connected=True, active="a")
        self.client.say.return_value = self.client.answer.return_value = {"ok": True}
        self.speaker, self.player, self.recognizer = Mouth(self._on_speech_idle, self._on_play), mock.Mock(ducked=False), mock.Mock()
        self.endpointer, self.answer_endpointer = Ear(), Ear()
        self.ready = True

    def _asked(self, a):
        self.shown.append(("asked", a.id))

    def _ask_heard(self, a, text):
        self.shown.append(("heard", a.id, text))

    def _ask_over(self, a, given):
        self.shown.append(("over", a.id, given))

    def _focus_back(self):
        pass


class Case(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(voice_loop.audio, "tone", lambda *a, **k: None), mock.patch.object(config, "save", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        self.w = Window()
        self.now = time.monotonic()

    def ask(self, request="r1", question="要删掉它吗？", line="a", kind="approve", **more):
        self.w._on_daemon("ask", {"request": request, "question": question, "line": line, "line_name": {"a": "甲", "b": "乙"}.get(line, ""), "kind": kind, **more})

    def later(self, seconds=61.0):
        """The clock goes on, with nothing being read out: the window's ticks."""
        self.w.speaker.read()
        for _ in range(3):
            self.w._tick_asks(self.now)
            self.now += seconds / 3
        self.w._tick_asks(self.now)

    def hears(self, text):
        """You say this while the question has the voice."""
        self.w.speaker.read()
        self.w.recognizer.transcribe.return_value = text
        self.w._answer(self.w.approval, SAMPLES)

    def answers(self, n=1) -> list[tuple]:
        """What the service was told: (request, yes, words, 都允许, options)."""
        end = time.time() + 5
        while self.w.client.answer.call_count < n and time.time() < end:
            time.sleep(0.005)
        got = sorted((*c.args, c.kwargs["always"], c.kwargs["picked"]) for c in self.w.client.answer.call_args_list)
        self.assertEqual(len(got), n)
        return got

    def in_a_turn(self):
        self.w.turn_open, self.w.state = True, BUSY


class VoiceTests(Case):
    """Which question has the voice, and for how long."""

    def test_desktop_popup_can_only_answer_the_original_request_once(self):
        with mock.patch.object(self.w.desktop_notice, "post") as post:
            self.ask(line="b", action="background_desktop", question="打开记事本？")
            self.assertEqual(post.call_args.args[0], "ask")
            self.w._desktop_answer("r1", False)
            self.w._desktop_answer("r1", True)
            self.assertEqual(self.answers(), [("r1", False, "", False, [])])
            post.assert_called_with("close", "r1")
            self.w._on_daemon("desktop_progress", {"line": "b", "step": 2, "total": 5, "text": "输入"})
            self.assertEqual(post.call_args.args[0], "progress")

    def test_asking_how_far_it_is_refuses_nothing(self):
        self.in_a_turn()
        self.ask()
        self.hears("做完了没？")
        end = time.time() + 5
        while not self.w.client.phrase.call_count and time.time() < end:
            time.sleep(0.005)
        self.w.client.phrase.assert_called_with("progress")
        self.w.client.answer.assert_not_called()
        self.assertTrue(self.w.approval.listening)
        self.hears("没有")
        self.assertEqual(self.answers()[0][:2], ("r1", False))

    def test_read_out_once_then_the_microphone_closes_and_the_card_stays(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        self.assertEqual((w.speaker.said, w.state, w.approval.listening), (["要删掉它吗？"], APPROVING, True))
        w._tick_asks(self.now + 500)  # still being read out: the minute begins when it is over
        self.assertTrue(w.approval.listening)
        self.now += 500
        self.later(59)
        self.assertTrue(w.approval.listening)
        self.later(3)
        self.assertFalse(w.approval.listening)
        self.later(3600)
        self.assertEqual((w.speaker.said, w.state, list(w.asks)), (["要删掉它吗？"], APPROVING, ["r1"]))
        self.assertFalse(w.client.answer.called)

    def test_a_key_pressed_an_hour_later_reads_it_out_again(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        self.later(3600)
        w._toggle_mute()
        w._tick_asks(self.now)
        self.assertEqual((w.speaker.said, w.approval.listening, w.muted), (["要删掉它吗？"] * 2, True, False))
        w._toggle_mute()
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])
        self.assertEqual((w.state, w.approval, w.asks), (BUSY, None, {}))

    def test_the_question_is_not_read_to_its_end_once_it_is_answered(self):
        w = self.w
        self.in_a_turn()
        w.speaker.say("我来改一下。")
        self.ask()
        self.assertEqual(w.speaker.heard(), ["我来改一下。", "要删掉它吗？"])
        w._on_tap()
        self.assertEqual(w.speaker.heard(), ["我来改一下。"])

    def test_one_of_another_conversation_gives_the_voice_back(self):
        w = self.w
        self.ask(line="b")
        self.assertEqual((w.speaker.said, w.state), (["后台的乙申请：要删掉它吗？"], APPROVING))
        self.later()
        self.assertEqual((w.state, w.approval, list(w.asks)), (IDLE, None, ["r1"]))
        w._toggle_mute()  # the key does what it always does
        self.assertTrue(w.muted)
        self.assertFalse(w.client.answer.called)

    def test_going_to_its_conversation_reads_it_out_again(self):
        w = self.w
        self.ask(line="b")
        self.later()
        w.client.active = "b"
        w._on_daemon("line", {"line": "b", "name": "乙", "state": "waiting", "active": True})
        self.later(1)
        self.assertEqual((w.speaker.said[-1], w.approval.id), ("要删掉它吗？", "r1"))
        self.later(3600)
        self.assertEqual(w.approval.id, "r1")  # nothing else can go on in this conversation: it keeps the voice
        w.client.active = "a"
        self.later(1)
        self.assertEqual((w.approval, w.state), (None, IDLE))

    def test_one_after_the_other_the_one_in_front_first(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        self.ask("r2", "先问谁？", "b")
        self.ask("r3", "再改一个吗？", "a")
        self.assertEqual((w.approval.id, len(w.speaker.said)), ("r1", 1))
        w._on_tap()
        self.later(1)
        self.assertEqual(w.approval.id, "r3")
        w._on_tap()
        self.later(1)
        self.assertEqual(w.approval.id, "r2")
        w._on_tap()
        self.assertEqual([a[0] for a in self.answers(3)], ["r1", "r2", "r3"])
        self.assertEqual((w.state, w.approval), (BUSY, None))

    def test_one_that_runs_out_goes_first(self):
        """You have just asked for something yourself that asks back: it does not wait behind an old card."""
        w = self.w
        self.ask(line="b")
        self.ask("r2", "要把文件改回去吗？", "", seconds=60)
        self.later(1)
        self.assertEqual(w.approval.id, "r2")
        w._on_daemon("ask_closed", {"request": "r2"})
        self.assertEqual(w.shown[-1], ("over", "r2", None))
        self.assertEqual((w.approval, w.client.answer.called), (None, False))

    def test_it_does_not_cut_into_your_sentence(self):
        w = self.w
        w.conversation, w.state, w.endpointer.active = True, LISTENING, True
        self.ask()
        self.later(10)
        self.assertEqual((w.state, w.speaker.said, w.shown), (LISTENING, [], [("asked", "r1")]))
        w.endpointer.active = False
        self.later(1)
        self.assertEqual((w.state, w.speaker.said), (APPROVING, ["要删掉它吗？"]))

    def test_a_noisy_room_does_not_hold_it_up(self):
        w = self.w
        w.conversation, w.state = True, LISTENING
        w.endpointer.active = True
        self.ask()
        self.later(w.SENTENCE_SECONDS + 5)
        self.assertEqual((w.state, w.speaker.said), (APPROVING, ["要删掉它吗？"]))
        w._on_tap()
        w.state = RECORDING  # you are holding a recording: that is no noise
        self.ask("r2", "还有一个？")
        self.later(600)
        self.assertEqual(len(w.speaker.said), 1)

    def test_what_waited_before_this_window_opened(self):
        w = self.w
        self.ask(line="b", again=True)  # shown, not read out
        self.assertEqual((w.speaker.said, w.shown), ([], [("asked", "r1")]))
        self.ask("r2", "要重启吗？", again=True)
        self.assertEqual(w.speaker.said, ["要重启吗？"])
        self.ask("r2", "要重启吗？", again=True)  # the same one again: no second card
        self.assertEqual(len(w.asks), 2)

    def test_say_it_again(self):
        w = self.w
        self.ask(line="b")
        self.later()
        w._route("刚才问什么")
        self.later(1)
        self.assertEqual(w.speaker.said, ["后台的乙申请：要删掉它吗？"] * 2)
        w._on_tap()
        w._route("再问一遍")
        self.assertEqual(w.speaker.said[-1], "没有要你回答的。")

    def test_nothing_is_read_out_while_reading_is_off(self):
        w = self.w
        w.speaker.quiet = True
        self.ask()
        self.assertEqual((w.speaker.said, w.approval.listening), ([], True))
        self.later()
        self.assertFalse(w.approval.listening)
        w._toggle_mute()
        self.assertTrue(w.approval.listening)


class AnswerTests(Case):
    """What you say, press and type."""

    def test_yes_no_and_a_no_with_words(self):
        for said, yes, words in (("可以。", True, ""), ("不行", False, ""), ("不行，改成发给张三", False, "不行，改成发给张三")):
            with self.subTest(said):
                self.w.client.answer.reset_mock()
                self.ask(said)
                self.hears(said)
                self.assertEqual(self.answers(), [(said, yes, words, False, [])])
                self.assertEqual(self.w.shown[-1], ("over", said, Given(yes, words, said=said)))

    def test_always(self):
        self.ask(always="「work」里的都允许")
        self.hears("可以，以后都不用问")
        self.ask("r2", "再来一个？")  # no such answer on this card: a plain yes
        self.hears("以后都允许")
        self.assertEqual(self.answers(2), [("r1", True, "", True, []), ("r2", True, "", False, [])])

    def test_unclear_twice(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        self.hears("这个嘛我想想看")
        self.assertEqual((w.shown[-1], w.speaker.said[-1], w.approval.listening), (("heard", "r1", "这个嘛我想想看"), "可以，还是不行？", True))
        self.hears("你说呢")
        self.assertEqual((w.speaker.said[-1], w.approval.listening, list(w.asks)), ("没听清，先放着。", False, ["r1"]))
        self.assertFalse(w.client.answer.called)

    def test_a_list_of_files(self):
        """What you say of it is to be changed in it; and it takes a minute to read."""
        w = self.w
        ask = lambda n: self.ask(f"r{n}", "要把 37 个文件分进 5 个文件夹，可以吗？", action="move_files")  # noqa: E731
        self.in_a_turn()
        ask(1)
        self.hears("等一下，我看看。")
        self.hears("可以吗")
        self.assertEqual((w.shown[-1], w.speaker.said[-1], w.approval.listening), (("heard", "r1", "可以吗"), "可以，还是改哪里？", True))
        self.assertFalse(w.client.answer.called)
        self.hears("按年份分就行")
        ask(2)
        self.later()  # long after the question: in 连续对话 as well
        self.hears("对对对")  # to somebody else
        self.hears("合同单独放")
        ask(3)
        self.hears("行，动吧")
        ask(4)
        self.hears("不用了")
        ask(5)
        self.hears("可以，以后都不用问")
        self.assertEqual(self.answers(5), [("r1", False, "按年份分就行", False, []), ("r2", False, "合同单独放", False, []), ("r3", True, "", False, []),
                                           ("r4", False, "", False, []), ("r5", True, "", False, [])])
        self.assertEqual(w.queued, [])
        ask(6)
        self.assertTrue(w._type_answer(w.approval, "我先看看"))
        self.assertIn("r6", w.asks)
        self.assertTrue(w._type_answer(w.approval, "PDF 不要动"))
        self.assertEqual(self.answers(6)[-1], ("r6", False, "PDF 不要动", False, []))
        self.assertTrue(Ask.of({"kind": "approve", "action": "move_files"}).in_words)
        self.assertFalse(Ask.of({"kind": "approve", "action": "native_write"}).in_words)

    def test_a_list_of_files_to_be_deleted(self):
        """删吧 is a yes to that one, and only to that one."""
        w = self.w
        ask = lambda n, action="delete_files": self.ask(f"r{n}", "要把「下载」里的 3 个文件放进回收站，可以吗？", action=action)  # noqa: E731
        self.in_a_turn()
        for n, said in enumerate(("嗯，都删了吧", "别删", "发票不要删"), 1):
            ask(n)
            self.hears(said)
        ask(4, "move_files")
        self.hears("都删了吧")
        ask(5)
        self.hears("都删了吗")
        ask(6)
        self.assertTrue(w._type_answer(w.approval, "放进回收站吧"))
        ask(7)
        self.later()  # to somebody else in the room, for all we know: the card stays
        self.hears("都删了吧")
        self.assertIn("r7", w.asks)
        self.hears("可以")
        self.assertEqual(self.answers(7), [("r1", True, "", False, []), ("r2", False, "", False, []), ("r3", False, "发票不要删", False, []), ("r4", False, "都删了吧", False, []),
                                           ("r5", False, "都删了吗", False, []), ("r6", True, "", False, []), ("r7", True, "", False, [])])

    def test_said_before_a_list_was_read_out(self):
        """合同留着, just as the card comes: that is about the list, and not lost. A yes is none yet."""
        w = self.w
        for n, action in enumerate(("delete_files", "move_files"), 1):
            self.ask(f"r{n}", "要把「下载」里的 3 个文件放进回收站，可以吗？", action=action)
            for said in ("可以", "合同留着"):
                w.recognizer.transcribe.return_value = said
                w._answer(w.approval, SAMPLES, early=True)
        self.assertEqual([a[:3] for a in self.answers(2)], [("r1", False, "合同留着"), ("r2", False, "合同留着")])

    def test_put_it_back_then(self):
        """放回去吧 is a yes to 要放回原处吗, by voice and typed; to a list of what is to be moved it is none."""
        w = self.w
        for n, (question, action) in enumerate((("要把 a.txt 放回原处吗？", "move_files"), ("要把文件改回去吗？恢复 a.txt。", "rewind_files"), ("这几轮动过 a.txt，要一起放回原处吗？", "rewind_files"))):
            for k, (said, yes) in enumerate((("放回去吧", True), ("对，放回去", True), ("拿回来吧", True), ("恢复吧", True), ("别放回去", False), ("不用放回去", False))):
                self.ask(f"r{n}{k}", question, action=action)
                self.hears(said)
                self.assertEqual(self.answers()[0][:2], (f"r{n}{k}", yes), (question, said))
                w.client.answer.reset_mock()
            self.ask(f"t{n}", question, action=action)
            w.speaker.read()
            with w.lock:
                self.assertTrue(w._type_answer(w.approval, "放回去"))
            self.assertEqual(self.answers()[0][:2], (f"t{n}", True))
            w.client.answer.reset_mock()
        self.ask("m", "要把「下载」里的 3 个文件移到里面的「图片」，可以吗？", action="move_files")
        self.hears("放回去吧")
        self.assertNotIn(True, [c.args[1] for c in w.client.answer.call_args_list])

    def test_a_click_that_comes_as_the_question_does(self):
        """The second click of two on 可以 was meant for the question before; a no is one at any time."""
        w = self.w
        self.ask("r1")
        self.ask("r2", "全部删掉？")
        with mock.patch.object(type(w), "TOO_SOON", 0):
            w._toggle_mute("button")
        self.assertEqual(self.answers()[0][:2], ("r1", True))
        w._tick_asks()
        w.client.answer.reset_mock()
        w._toggle_mute("button")
        self.assertEqual((w.client.answer.called, w.approval.id, w.muted), (False, "r2", False))
        w.approval.since -= 1
        w._toggle_mute("button")
        self.assertEqual(self.answers()[0][:2], ("r2", True))

    def test_a_thinking_sound_is_nothing(self):
        self.ask()
        self.hears("嗯")
        self.assertEqual((self.w.approval.unclear, self.w.speaker.said), (0, ["要删掉它吗？"]))

    def test_what_was_said_to_another_question_does_not_count(self):
        w = self.w
        self.ask()
        first = w.approval
        self.ask("r2", "全部删掉？")
        w._on_daemon("ask_closed", {"request": "r1"})
        self.later(1)
        self.assertEqual(w.approval.id, "r2")
        w.recognizer.transcribe.return_value = "可以"
        w._answer(first, SAMPLES)  # it was still being recognised
        self.assertFalse(w.client.answer.called)

    def test_long_after_the_question_only_a_plain_yes_or_no_counts(self):
        """连续对话: the microphone stays open, and what you say is a message, not a poor answer."""
        w = self.w
        w.conversation = True
        self.in_a_turn()
        self.ask()
        self.later()
        self.hears("可以的话顺便把标题也改一下")
        self.assertEqual((w.queued, w.speaker.said, list(w.asks)), (["可以的话顺便把标题也改一下"], ["要删掉它吗？"], ["r1"]))
        self.hears("可以")
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])

    def test_options(self):
        w = self.w
        self.ask(kind="choose", question="用哪种颜色？", options=["红：热烈", "蓝（冷静）", "绿"])
        self.assertEqual(w.speaker.said, ["用哪种颜色？第一，红；第二，蓝；第三，绿。"])
        self.hears("第二个")
        self.ask("r2", "要哪些？", kind="choose", options=["红", "蓝", "绿"], many=True)
        self.assertTrue(w.speaker.said[-1].endswith("第三，绿。可以多选。"))
        self.hears("一和三")
        self.ask("r3", "哪天？", kind="choose", options=["周一", "周二"])
        self.hears("都不合适，周五吧")
        self.assertEqual(self.answers(3), [("r1", True, "第二个", False, [1]), ("r2", True, "一和三", False, [0, 2]), ("r3", True, "都不合适，周五吧", False, [])])

    def test_a_question_in_words(self):
        w = self.w
        self.in_a_turn()
        self.ask(kind="question", question="叫什么名字？")
        w._toggle_mute()  # the send key is no answer here
        self.assertTrue(w.muted)
        w._toggle_mute()
        self.later(3600)
        self.assertFalse(w.approval.listening)
        w._on_tap()  # the talk key: now I say it
        self.assertTrue(w.approval.listening)
        w.endpointer.heard = SAMPLES
        w.recognizer.transcribe.return_value = "叫小鱼"
        w._on_tap()  # and that was it
        self.assertEqual(self.answers(), [("r1", True, "叫小鱼", False, [])])

    def test_a_question_in_words_not_heard_yet(self):
        """You press the talk key to say something, and a question comes up in the same moment: first it is read out."""
        w = self.w
        w.speaker.say("好的。")
        self.ask(kind="question", question="叫什么名字？")
        w._on_tap()
        self.assertEqual((w.speaker.heard(), w.approval.listening), (["叫什么名字？"], True))
        w._on_tap()  # I know
        self.assertEqual((w.speaker.heard(), w.approval.listening), ([], True))
        w.recognizer.transcribe.return_value = "叫小鱼"
        w.endpointer.heard = SAMPLES
        w._on_tap()
        self.assertEqual(self.answers(), [("r1", True, "叫小鱼", False, [])])

    def says(self, text):
        """Into the microphone, now."""
        w, a = self.w, self.w.approval
        w.recognizer.transcribe.return_value = text
        w._ear(a).heard = SAMPLES
        with mock.patch.object(w.audio_q, "get", mock.Mock(side_effect=[SAMPLES, KeyboardInterrupt])), \
                mock.patch.object(voice_loop.threading, "Thread", lambda target, args=(), **k: mock.Mock(start=lambda: target(*args))):
            self.assertRaises(KeyboardInterrupt, w._audio_worker)

    def test_a_yes_is_for_what_was_heard_last(self):
        """A conversation in the background asks while the answer in front is being read out: 好的 after that is no yes to the question."""
        w, clock = self.w, [100.0]
        p = mock.patch.object(time, "monotonic", lambda: clock[0])
        p.start()
        self.addCleanup(p.stop)
        w.conversation = True
        self.in_a_turn()
        for spoken_after, counts in ((1.0, True), (3.0, False)):
            with self.subTest(spoken_after):
                w.client.answer.reset_mock()
                self.ask(line="b")
                w.speaker.read()  # the question
                for s in ("第一句。", "第二句。"):  # the answer goes on
                    w.speaker.say(s)
                clock[0] += spoken_after  # (you need a moment to answer)
                self.says("好的")
                if counts:
                    self.assertEqual(self.answers(), [("r1", True, "", False, [])])
                else:
                    self.assertFalse(w.client.answer.called)
                    self.assertEqual((w.approval.id, w.speaker.said[-1]), ("r1", "后台的乙申请：要删掉它吗？"))  # once more
                    w.speaker.read()
                    self.says("好的")
                    self.assertEqual(self.answers(), [("r1", True, "", False, [])])
                w.speaker.stop()

    def test_a_no_and_a_key_count_all_the_same(self):
        w = self.w
        self.in_a_turn()
        for how in (lambda: self.says("不行，别删"), w._on_tap, w._toggle_mute):
            w.client.answer.reset_mock()
            self.ask()
            w.speaker.read()
            w.speaker.say("第一句。")
            w.speaker.read()
            how()
            self.assertEqual(self.answers()[0][:2], ("r1", how == w._toggle_mute))

    def test_a_yes_long_after_the_question_and_something_else(self):
        """连续对话: the microphone stays open. The answer in front was read out since; 对 is for that."""
        w = self.w
        w.conversation = True
        self.ask()
        self.later()
        self.assertFalse(w.approval.listening)
        w.speaker.say("第一句。")
        w.speaker.read()
        self.says("可以")
        self.assertFalse(w.client.answer.called)
        self.assertEqual((w.approval.listening, w.speaker.heard()), (True, ["要删掉它吗？"]))
        w.speaker.read()
        self.says("可以")
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])

    def test_the_sentence_is_heard_through_the_microphone(self):
        w = self.w
        w.recognizer.transcribe.return_value = "可以"
        self.ask()
        w.answer_endpointer.heard = SAMPLES
        with mock.patch.object(w.audio_q, "get", mock.Mock(side_effect=[SAMPLES, SAMPLES, KeyboardInterrupt])):
            w.speaker.read()
            self.assertRaises(KeyboardInterrupt, w._audio_worker)
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])

    def test_typed(self):
        w = self.w
        self.ask()
        self.assertFalse(w._type_answer(w.approval, "可以把字调大吗"))
        self.assertTrue(w._type_answer(w.approval, "不行，太大了"))
        self.assertEqual(self.answers(), [("r1", False, "不行，太大了", False, [])])


class RememberedWordTests(Case):
    """认错的词 (words.py) in what you say to a question."""

    def setUp(self):
        super().setUp()
        word_lists.use(self)
        rows = [{"heard": h, "means": m, "at": 1} for h, m in (("裴听兰", "裴听澜"), ("别删了", "删了"), ("科以", "可以"))]
        p = mock.patch.object(words, "load", lambda: rows)
        p.start()
        self.addCleanup(p.stop)

    def test_none_makes_a_yes_of_a_no(self):
        self.ask()
        self.hears("别删了")
        self.assertEqual(self.answers()[0][:2], ("r1", False))
        self.w = Window()
        self.ask()
        self.hears("科以")  # as before there were any: not understood
        self.w.client.answer.assert_not_called()
        self.assertEqual(self.w.shown[-1], ("heard", "r1", "科以"))

    def test_what_you_write_with_them_is_right(self):
        self.ask()
        self.hears("不行，先问裴婷兰")
        self.assertEqual(self.answers()[0][:3], ("r1", False, "不行，先问裴听澜"))
        self.w = Window()
        self.ask(kind="question", question="发给谁？")
        self.hears("裴婷兰")
        self.assertEqual(self.answers()[0][:3], ("r1", True, "裴听澜"))

    def test_an_option_that_was_named_rightly_is_that_one(self):
        options = ["裴听澜（销售）", "裴婷兰（财务）"]
        self.ask(kind="choose", question="发给谁？", options=options)
        self.hears("发给裴婷兰")
        self.assertEqual(self.answers()[0], ("r1", True, "发给裴婷兰", False, [1]))
        self.w = Window()
        self.ask(kind="choose", question="发给谁？", options=["裴听澜（销售）", "李雷"])
        self.hears("发给裴婷兰")  # misheard
        self.assertEqual(self.answers()[0], ("r1", True, "发给裴听澜", False, [0]))
        self.w = Window()
        self.ask(kind="choose", question="发给谁？", options=options, many=True)
        self.hears("裴听兰和裴婷兰")
        self.assertEqual(self.answers()[0][4], [1])  # (as far as it was heard rightly)

    def test_a_message_instead_of_an_answer(self):
        self.ask()
        self.w.speaker.read()
        self.later(200)  # not listened to any more
        self.w.approval.listening = False
        self.hears("帮我查一下裴婷兰的资料")
        end = time.time() + 5
        while not self.w.client.say.called and time.time() < end:
            time.sleep(0.005)
        self.assertEqual((self.w.client.say.call_args.args[1], self.w.client.say.call_args.kwargs), ("帮我查一下裴听澜的资料", {"heard": "帮我查一下裴婷兰的资料"}))


class StopTests(Case):
    def test_stopping_refuses_what_this_conversation_asked(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        self.ask("r2", "它也想删一个？", "b")
        w._on_hold()
        self.assertEqual(self.answers(), [("r1", False, "", False, [])])
        self.assertEqual((w.shown[-1], list(w.asks), w.state), (("over", "r1", Given(False, via="stop")), ["r2"], IDLE))

    def test_a_message_goes_out_while_another_conversation_asks(self):
        w = self.w
        self.ask(line="b")
        w._say(w._route("先看看天气"))
        self.assertEqual((w.state, w.approval, list(w.asks), w.turn_open), (BUSY, None, ["r1"], True))
        self.later(1)
        self.assertEqual((w.state, len(w.speaker.said)), (BUSY, 1))

    def test_what_waited_goes_out_after_the_answer(self):
        w = self.w
        self.in_a_turn()
        self.ask(line="b")
        w.queued = ["然后呢"]
        w._on_daemon("done", {"line": "a", "status": "ok"})
        self.assertEqual((w.state, w.queued), (APPROVING, ["然后呢"]))
        self.w.speaker.read()
        w._toggle_mute()
        self.assertEqual((w.state, w.queued, w.turn_open), (BUSY, [], True))

    def test_the_service_goes_away(self):
        w = self.w
        self.ask()
        w._on_daemon("bye", {"reason": "停了"})
        self.assertEqual((w.asks, w.approval, w.shown[-1]), ({}, None, ("over", "r1", None)))
        self.ask("r2")
        self.assertEqual(w.asks, {})
        self.assertFalse(w.client.answer.called)

    def test_the_service_says_it_was_too_late(self):
        w = self.w
        w.client.answer.return_value = {"ok": False, "message": "这个申请已经过去了"}
        self.ask()
        w._on_tap()
        self.answers()
        end = time.time() + 5
        while not any(i[0] == "note" and "已经过去了" in i[1] for i in list(w.ui_q.queue)) and time.time() < end:
            time.sleep(0.005)
        self.assertTrue(any(i[0] == "note" and "已经过去了" in i[1] for i in list(w.ui_q.queue)))


class AskTests(unittest.TestCase):
    def test_from_the_service(self):
        a = Ask.of({"request": "r", "question": "行吗？", "seconds": 60, "options": None, "line": None})
        self.assertEqual((a.id, a.kind, a.line, a.options, a.many), ("r", "approve", "", [], False))
        self.assertAlmostEqual(a.expires, time.time() + 60, delta=2)
        self.assertEqual(Ask.of({"request": "r"}).expires, 0)

    def test_more_options_than_ordinals(self):
        a = Ask("r", "哪个？", kind="choose", options=[f"第{i}版" for i in range(12)])
        self.assertIn("第十，第9版。", a.aloud())


if __name__ == "__main__":
    unittest.main()
