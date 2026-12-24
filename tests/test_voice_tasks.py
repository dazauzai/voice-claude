"""What 定时任务 have to say in the window (voice_tasks.py): when it is read out, and 知道了. No window, no sound, no service."""
import time
import unittest
import unittest.mock

from tests.test_voice_asks import SAMPLES, Case, Window as Quiet
from tests.test_voice_loop import until
from voiceclaude.app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING


class Window(Quiet):
    def __init__(self):
        super().__init__()
        self.cards, self.loading = [], False

    def _show_reminders(self):
        self.cards.append([r["text"] for r in self.reminders.values()])

    def _voice_coming(self):
        return self.loading


class TaskCase(Case):
    def setUp(self):
        super().setUp()
        self.w = Window()

    def remind(self, task="1", text="交表"):
        self.w._on_daemon("remind", {"task": task, "text": text, "time": "3月4日下午3点"})

    def over(self, text="晴，28 度。", how="ok", why="", turn="t9"):
        self.w._on_daemon("task_over", {"task": "5", "line": "b", "line_name": "天气", "turn": turn, "how": how, "why": why, "text": text})

    def tick(self, seconds=0.1) -> list[str]:
        """The clock goes on, and the window looks what there is to say; that is being read now."""
        n = len(self.w.speaker.said)
        self.now += seconds
        self.w._tick_asks(self.now)
        self.w._tick_tasks(self.now)
        return self.w.speaker.said[n:]

    def said(self, seconds=30) -> list[str]:
        """What is read out in this time, each sentence to its end."""
        n = len(self.w.speaker.said)
        for _ in range(seconds * 2):
            self.tick(0.5)
            self.w.speaker.read(1)
        return self.w.speaker.said[n:]

    def seen(self, n=1) -> list[str]:
        """The reminders the service was told of."""
        self.assertTrue(until(lambda: self.w.client.task.call_count >= n), "the service was not told")
        self.assertTrue(all(c.args[1] == "seen" for c in self.w.client.task.call_args_list))
        return sorted(c.args[0] for c in self.w.client.task.call_args_list)

    def says(self, text):
        with self.w.lock:
            return self.w._route(text)

    def says_to_it(self, text, early=False):
        """Into the microphone that listens for your answer. early: you began before the question was heard."""
        self.w.recognizer.transcribe.return_value = text
        self.w._answer(self.w.approval, SAMPLES, early)


RESULT = "天气：晴，28 度。"


class AloudTests(TaskCase):
    """When it is read out."""

    def test_a_result_waits_until_nothing_goes_on(self):
        self.over("**晴**，28 度。\n\n- 第一条新闻。")
        self.w.turn_open = True
        self.assertEqual(self.said(), [])
        self.w.turn_open = False
        self.w.queued = ["还有这句"]  # it is about to go out
        self.assertEqual(self.said(), [])
        self.w.queued = []
        self.w.speaker.say("上一段还在念。")
        self.assertEqual(self.tick(5), [])
        self.w.speaker.read()
        self.assertEqual(self.tick(1), [])
        self.assertEqual("".join(self.said()).replace("\n", ""), "天气：晴，28 度。第一条新闻。")

    def test_in_a_conversation_you_may_be_about_to_answer(self):
        w = self.w
        w.conversation, w.state = True, BUSY
        w.speaker.say("还要我接着做吗？")
        self.over()
        self.tick()
        w.speaker.read()
        self.assertEqual((w.state, self.tick(7)), (LISTENING, []))
        w.endpointer.active = True  # and so you do
        self.assertEqual(self.tick(1), [])
        w.endpointer.active = False
        self.assertEqual(self.tick(7), [])
        self.assertEqual((self.tick(1), w.state), ([RESULT], BUSY))
        w.speaker.read()
        self.assertEqual(w.state, LISTENING)
        self.remind()
        self.tick()
        self.assertEqual(self.tick(2), ["提醒你：交表。"])  # is told all the same

    def test_a_reminder_waits_for_your_sentence_only(self):
        self.over()
        self.remind()
        self.w.turn_open, self.w.state, self.w.endpointer.active = True, LISTENING, True
        self.assertEqual(self.tick(), [])
        self.w.endpointer.active, self.w.state = False, RECORDING
        self.assertEqual(self.tick(500), [])
        self.w.state = BUSY
        self.w.speaker.say("这一轮的回答还在念。")
        self.assertEqual(self.tick(), ["提醒你：交表。"])  # ahead of the result, which came first
        self.w.speaker.read()
        self.assertEqual(self.said(), [])
        self.w.turn_open, self.w.state = False, IDLE
        self.assertEqual(self.said(), [RESULT])

    def test_after_a_long_dictation(self):
        """What you have said for a minute is still being recognised: nothing may come in between, or it is lost."""
        w = self.w
        w._start_recording()
        self.remind()
        self.ask(line="b")
        self.assertEqual(self.said(60), [])
        w.state, w.transcribing = BUSY, 1
        self.assertEqual((self.tick(), w.approval, w.state), ([], None, BUSY))
        w.transcribing = 0
        self.assertEqual(self.tick(), ["提醒你：交表。"])

    def test_the_order(self):
        self.over()
        self.remind("1", "交表。")
        self.remind("2", "喝水")
        self.remind("1", "交表。")  # due once more, while it is still up
        self.assertEqual(self.said(), ["提醒你：喝水。", "提醒你：交表。", RESULT])
        self.assertEqual(self.w.cards[-1], ["交表。", "喝水"])
        self.assertEqual(self.w.state, IDLE)

    def test_a_long_result(self):
        """It lets others in after a sentence or two, and goes on."""
        w = self.w
        self.over("一。二。三。四。五。")
        self.tick()
        self.assertEqual(w.speaker.heard(), ["天气：一。", "二。"])
        w.speaker.read(1)
        self.assertEqual(self.tick(), ["三。"])
        self.remind()
        self.ask(line="b")
        w.speaker.read(1)
        self.assertEqual(self.tick(), [])
        self.assertEqual(w.speaker.heard(), ["三。"])
        w.speaker.read()
        self.assertEqual(self.tick(), [])  # you may want to say something to it
        self.assertEqual(self.tick(2), ["提醒你：交表。"])
        w.speaker.read()
        self.tick()
        self.assertEqual(self.tick(2), ["后台的乙申请：要删掉它吗？"])
        w.speaker.read()
        self.assertEqual((self.tick(1), w.approval.listening), ([], True))
        self.says_to_it("可以")
        self.assertEqual(self.said(), ["四。", "五。"])

    def test_when_the_voice_comes(self):
        self.remind()
        self.w.loading = True
        self.assertEqual(self.said(), [])
        self.w.loading, self.w.ready = False, False
        self.assertEqual(self.said(), [])
        self.w.ready = True
        self.assertEqual(self.said(), ["提醒你：交表。"])

    def test_you_have_called_it(self):
        """The wake word: what you want to say comes first."""
        w = self.w
        self.remind()
        w._listen_when_quiet = True
        self.assertEqual(self.tick(), [])
        w._tick_wake(self.now)
        self.assertEqual((w.state, self.tick()), (LISTENING, []))
        w._tick_wake(time.monotonic() + 9)  # nothing, then
        self.assertEqual((w.state, self.tick()), (IDLE, ["提醒你：交表。"]))

    def test_reading_is_off(self):
        self.remind()
        self.over()
        self.w.speaker.quiet = True
        self.said()
        self.w.speaker.quiet = False  # switched on an hour later: old news
        self.assertEqual((self.said(), self.w._to_say, len(self.w.reminders)), ([], [], 1))
        self.remind("2", "喝水")  # switched off in the very moment
        with unittest.mock.patch.object(self.w, "_heard_aloud", lambda: True):
            self.w.speaker.quiet = True
            self.tick()
        self.assertEqual((self.w._saying, self.w.state), ([], IDLE))

    def test_what_was_read_as_it_came(self):
        self.over("", "failed", "还没填 API key。", turn="")  # it did not even begin; nor did a turn of yours yet
        self.assertEqual(self.said(), ["天气没做成：还没填 API key。"])
        self.w.turn_open, self.w._turn_id = True, "t9"  # its conversation is in front, and the window has taken its turn up
        self.w._on_daemon("done", {"line": "a", "turn": "t9", "status": "ok", "task": "5"})
        self.over(turn="t9")
        self.assertEqual(self.said(), [])
        self.over("", "failed", "没有网络。", turn="")
        self.assertEqual(self.said(), ["天气没做成：没有网络。"])

    def test_how_it_ended(self):
        self.over("", "stopped")
        self.assertEqual(self.said(), [])
        self.over("用哪一份？", "asks")
        self.assertEqual(self.said(), ["天气：用哪一份？"])
        self.over("")
        self.assertEqual(self.said(), ["天气做完了。"])

    def test_the_small_window_writes_it_down(self):
        shown = []
        self.w._note = shown.append
        self.remind()
        self.over("用哪一份？", "asks")
        self.over("", "failed", "文件夹不在了：D:\\日报")
        self.assertEqual(shown, ["提醒：交表（3月4日下午3点）。看到了就说「知道了」", "定时任务 · 天气：用哪一份？", "定时任务 · 天气没做成：文件夹不在了：D:\\日报"])


class QuestionTests(TaskCase):
    """What you say next is for what you have heard last."""

    def test_a_reminder_comes_after_your_answer(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        w.speaker.read()
        self.remind()
        self.assertEqual((self.tick(20), self.tick(20)), ([], []))
        self.says_to_it("好的")
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])
        self.assertEqual(self.tick(), ["提醒你：交表。"])

    def test_without_an_answer_it_comes_all_the_same(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        w.speaker.read()
        self.remind("1", "交表")
        self.remind("2", "喝水")
        self.tick()
        w.answer_endpointer.active = False
        self.assertEqual(self.tick(55), [])
        self.assertEqual(self.tick(6), ["提醒你：交表。"])
        a = w.approval
        self.assertEqual((w.state, a.listening), (APPROVING, False))
        self.says_to_it("行", early=True)  # for the reminder
        self.assertEqual(self.seen(), ["1"])
        w._on_daemon("remind_over", {"task": "1"})
        w.speaker.read()
        self.assertEqual(self.tick(), ["提醒你：喝水。"])  # both, and only then the question
        w.speaker.read()
        for words in ("可以", "不行"):
            self.says_to_it(words, early=True)  # to whom?
        self.assertEqual(w.shown[-2:], [("heard", "r1", "可以"), ("heard", "r1", "不行")])
        self.says_to_it("顺便把标题改成红色", early=True)
        self.assertEqual(w.queued, ["顺便把标题改成红色"])
        w.client.answer.assert_not_called()
        self.tick()
        self.assertEqual(self.tick(2), ["要删掉它吗？"])
        self.assertTrue(a.listening and a.begun)
        self.says_to_it("好的")
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])

    def test_the_minute_is_over(self):
        """The question of the conversation in front waits on, hours later: a yes to a reminder is none to it."""
        w = self.w
        w.conversation = True
        self.in_a_turn()
        self.ask()
        w.speaker.read()
        self.later(3600)
        self.assertFalse(w.approval.listening)
        self.remind()
        self.assertEqual(self.tick(), ["提醒你：交表。"])
        self.assertFalse(w.approval.begun)
        w.speaker.read()
        self.tick()
        self.assertEqual(self.tick(2), ["要删掉它吗？"])

    def test_a_question_waits_for_the_reminder(self):
        w = self.w
        self.remind()
        self.tick()
        self.ask()
        self.assertEqual((self.tick(1), w.approval), ([], None))
        w.speaker.read()
        self.assertEqual((self.tick(1), w.approval, w.state), ([], None, IDLE))  # 好的, you say
        self.assertIsNone(self.says("好的"))
        self.assertEqual(self.seen(), ["1"])
        self.assertEqual(self.tick(2), ["要删掉它吗？"])

    def test_the_key_asks_at_once(self):
        w = self.w
        self.in_a_turn()
        self.ask()
        w.speaker.read()
        self.later(3600)
        self.remind()
        self.tick()
        w._toggle_mute()  # the yes key: for a question from an hour ago, in the middle of a reminder
        w.client.answer.assert_not_called()
        self.assertEqual((w.speaker.heard(), w.approval.listening), (["要删掉它吗？"], True))
        w._toggle_mute()
        self.assertEqual(self.answers(), [("r1", True, "", False, [])])
        self.assertEqual(self.said(5), ["提醒你：交表。"])  # it was cut


class StopTests(TaskCase):
    """What ends the reading, and what comes later all the same."""

    def result(self, *texts):
        for t in texts or ("一。二。三。四。",):
            self.over(t)
        self.tick()
        self.assertEqual(self.w.state, BUSY)
        for x in self.w._saying:
            x.began -= 5  # for a while now

    def test_the_talk_key(self):
        w = self.w
        notes = []
        w._note = notes.append
        self.result("一。二。三。四。", "第二份。")
        w.held = ["说到一半的话"]
        w._on_tap()
        self.assertEqual((w.state, w.speaker.heard(), w.held, notes[-1]), (IDLE, [], ["说到一半的话"], "（打断）"))
        w.held = []
        self.assertEqual(self.said(), [])  # they are in the list
        time.sleep(0.05)
        w.client.interrupt.assert_not_called()  # a task may be at work in the conversation in front
        w.conversation, w.state = True, LISTENING
        self.tick(9)
        self.result()
        w._on_tap()
        self.assertEqual((w.state, self.said()), (LISTENING, []))

    def test_you_pressed_it_to_speak(self):
        """In that very moment a task began to talk."""
        w = self.w
        self.over()
        self.tick()
        w._on_tap()
        self.assertEqual((w.state, w.speaker.heard()), (RECORDING, []))
        self.assertEqual(self.said(5), [])
        w.state = IDLE
        self.assertEqual(self.said(), [RESULT])
        self.remind()
        self.tick()
        w._on_tap()
        self.assertEqual(w.state, RECORDING)
        w.state = IDLE
        self.assertEqual(self.said(), ["提醒你：交表。"])

    def test_words(self):
        for words in ("别念了", "停"):
            self.w = Window()
            self.result("一。二。三。", "第二份。")
            self.assertIsNone(self.says(words))
            self.assertEqual((self.w.state, self.said()), (IDLE, []), words)
        self.w = Window()
        self.over("第一份。")
        self.over("第二份。")
        self.w._on_hold()
        self.assertEqual(self.said(), [])

    def test_send_now_silences_nobody(self):
        self.over()
        self.in_a_turn()
        self.w.queued = ["换个标题"]
        self.w._on_send_now()
        self.assertTrue(until(lambda: self.w.turn_open and not self.w.queued))
        self.w.turn_open, self.w.state = False, IDLE
        self.assertEqual(self.said(), [RESULT])

    def test_a_reminder_that_was_not_heard(self):
        w = self.w
        self.in_a_turn()
        w.speaker.say("很长的一段回答。")
        self.remind()
        self.tick()
        w._on_tap()  # 打断, of the answer
        self.assertEqual((w.state, w.speaker.heard()), (IDLE, []))
        self.assertEqual(self.tick(1), [])
        self.assertEqual(self.tick(2), ["提醒你：交表。"])
        w._begin_turn(["发出去的话"])  # what you were saying as it came
        self.assertEqual(w.speaker.heard(), [])
        self.assertEqual(self.tick(), ["提醒你：交表。"])
        w.speaker.stop()  # you have heard twice that there is something
        self.assertEqual((self.said(), list(w.reminders)), ([], ["1"]))

    def test_a_reminder_you_did_not_want_to_hear(self):
        w = self.w
        self.remind()
        self.tick()
        for x in w._saying:
            x.began -= 5
        w._on_tap()
        self.assertEqual((w.state, self.said(), list(w.reminders)), (IDLE, [], ["1"]))

    def test_a_sound_card_that_plays_nothing(self):
        w = self.w
        self.remind()
        with unittest.mock.patch.object(w.speaker, "say", lambda text, unless=None, how=None: (w.speaker.said.append(text), how("cut"))):
            self.assertEqual(len(self.said()), 6)
        self.assertEqual((w.state, w._saying, w._to_say), (IDLE, [], []))

    def test_on_speakers_it_does_not_hear_itself(self):
        w = self.w
        w.conversation, w.state, w.held = False, LISTENING, ["先写到这里"]  # 说完了模式, between two sentences
        self.remind()
        self.assertEqual((self.tick(), w.state), (["提醒你：交表。"], LISTENING))
        fed = []
        w.endpointer.feed = lambda chunk: fed.append(chunk)
        for barge_in, heard in ((False, 0), (True, 2)):
            w.cfg.barge_in = barge_in
            with unittest.mock.patch.object(w.audio_q, "get", unittest.mock.Mock(side_effect=[SAMPLES, SAMPLES, KeyboardInterrupt])):
                self.assertRaises(KeyboardInterrupt, w._audio_worker)
            self.assertEqual(len(fed), heard)

    def test_what_you_say_as_it_ends(self):
        """知道了, before the last word of it: the end of the reading is not the end of your sentence."""
        w = self.w
        w.conversation = True
        self.remind()
        w.state = LISTENING
        self.tick()
        w.transcribing = 1
        w.speaker.read()
        self.assertEqual(w.state, BUSY)
        w.recognizer.transcribe.return_value = "知道了"
        w._utterance(SAMPLES)
        self.assertEqual((self.seen(), w.state), (["1"], LISTENING))


class GotItTests(TaskCase):
    def test_said_or_typed(self):
        for words in ("知道了", "好的，知道了。", "收到！", "哦，知道了，谢谢"):
            self.w = Window()
            self.remind()
            self.said(5)
            self.assertIsNone(self.says(words), words)
            self.assertEqual(self.seen(), ["1"])
            self.w._on_daemon("remind_over", {"task": "1"})
            self.assertEqual((self.w.reminders, self.w.cards), ({}, [["交表"], []]))
        self.assertEqual(self.says("知道了").text, "知道了")  # nothing is up: for the model
        self.remind()
        self.says("知道了，那你接着做")  # goes on
        self.assertEqual(self.w.queued, ["知道了，那你接着做"])

    def test_less_than_that(self):
        """好的, right after it was read out; not once something else was."""
        w = self.w
        self.remind()
        self.said(5)
        self.assertIsNone(self.says("好的，谢谢"))
        self.assertEqual(self.seen(), ["1"])
        w._on_play("还要我接着做吗？")
        self.assertEqual(self.says("好的").text, "好的")
        w = self.w = Window()
        self.remind()
        self.said(5)
        with w.lock:
            self.assertEqual(w._route("好的", typed=True).text, "好的")  # what you type is a message

    def test_to_a_result(self):
        w = self.w
        self.over("一。二。三。四。")
        self.over("第二份。")
        self.tick()
        self.assertIsNone(self.says("好了，知道了"))  # enough
        self.assertEqual((w.speaker.heard(), w.turn_open), ([], False))
        self.assertEqual(self.said(), ["天气：第二份。"])
        w.client.task.assert_not_called()

    def test_while_a_question_waits_as_well(self):
        self.remind()
        self.said(5)
        self.ask()
        self.tick()
        self.hears("知道了")
        self.assertEqual(self.seen(), ["1"])
        self.assertFalse(self.w._type_answer(self.w.approval, "收到"))
        self.ask("r2", "哪一份？", kind="question")
        self.assertFalse(self.w._type_answer(self.w.asks["r2"], "知道了"))
        self.w.client.answer.assert_not_called()
        self.assertEqual(set(self.w.asks), {"r1", "r2"})
        self.w._on_daemon("remind_over", {"task": "1"})
        self.assertTrue(self.w._type_answer(self.w.asks["r2"], "知道了"))  # no reminder up: an answer like any other

    def test_only_for_what_you_have_heard(self):
        w = self.w
        self.remind("1", "交表")
        self.said(5)
        self.remind("2", "喝水")  # comes as you speak
        self.says("知道了")
        time.sleep(0.05)
        self.assertEqual(self.seen(), ["1"])
        w = self.w = Window()
        w.speaker.say("都改好了。")
        self.remind()
        self.tick()  # it waits behind the answer
        self.assertEqual(self.says("知道了").text, "知道了")  # and that is what you mean
        w.client.task.assert_not_called()

    def test_typed_beside_its_card(self):
        self.remind("1", "交表")
        self.remind("2", "喝水")
        with self.w.lock:
            self.assertIsNone(self.w._route("知道了", typed=True))
        self.assertEqual(self.seen(2), ["1", "2"])

    def test_it_ends_the_reading(self):
        self.remind()
        self.tick()
        self.assertEqual(self.w.speaker.heard(), ["提醒你：交表。"])
        self.w._on_daemon("remind_over", {"task": "1"})  # 知道了 on the page
        self.assertEqual(self.w.speaker.heard(), [])
        self.w.speaker.read()
        self.remind()
        self.w._on_daemon("remind_over", {"task": "1"})  # before it was read at all
        self.assertEqual((self.said(), self.w.state), ([], IDLE))

    def test_in_the_middle_of_a_turn(self):
        self.remind()
        self.said(5)
        self.in_a_turn()
        self.assertIsNone(self.says("知道了"))
        self.assertEqual((self.seen(), self.w.turn_open, self.w.queued), (["1"], True, []))


class NextTests(TaskCase):
    def test_what_the_window_knows_of_the_timetable(self):
        self.w._on_daemon("tasks_changed", {"all": 4, "on": 3, "bad": 1, "next": 1234.5})
        self.assertEqual((self.w.tasks, self.w.next_task), ({"all": 4, "on": 3, "bad": 1, "closed": 0, "ask_closed": 0}, 1234.5))
        self.w._on_daemon("tasks_changed", {"on": 0, "bad": 0, "next": 0})
        self.assertEqual((self.w.tasks, self.w.next_task), (dict.fromkeys(("all", "on", "bad", "closed", "ask_closed"), 0), 0.0))


if __name__ == "__main__":
    unittest.main()
