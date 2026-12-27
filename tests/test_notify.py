"""Windows notifications (notify.py): what is worth one, when it is shown, what a click does. The notification itself is
Windows' and is not made here."""
import unittest
from unittest import mock

from voiceclaude import notify
from voiceclaude.config import Config


class Shown:
    """In the place of notify.Notifier."""

    def __init__(self, icon=None, on_click=None):
        self.on_click, self.log = on_click, []

    def show(self, title, text, sound=True):
        self.log.append((title, text, sound))

    def clear(self):
        self.log.append("clear")

    def close(self):
        pass


class Window(notify.NotifyMixin):
    def __init__(self):
        self.cfg, self.client = Config(), mock.Mock(active="a")
        self.lines = {"a": {"name": "周报"}, "b": {"name": "改图"}}
        self.aloud, self.opened, self.by_alarm = False, [], False
        self._init_notify()

    def _heard_aloud(self):
        return self.aloud

    def _show_line(self, line):
        self.opened.append(line)


class NotifyTests(unittest.TestCase):
    def setUp(self):
        self.seen, self.now = False, 1000.0
        self.lit, self.front = [], []
        for name, what in (("Notifier", Shown), ("in_sight", lambda: self.seen), ("main_window", lambda: 7), ("flash", self.lit.append),
                           ("bring_forward", self.front.append)):
            p = mock.patch.object(notify, name, what)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(notify.time, "monotonic", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)
        self.w = Window()

    @property
    def shown(self):
        return self.w.notifier.log

    def turn(self, seconds, line="a", **done):
        self.w._tell("line", {"line": line, "busy": True})
        self.now += seconds
        self.w._tell("done", {"line": line, "turn": "t1", "status": "ok", "last": "写好了。", "kind": "", **done})
        self.w._tell("line", {"line": line, "busy": False})

    def test_an_answer_that_took_a_while(self):
        self.turn(5)
        self.assertEqual(self.shown, [])
        self.turn(20, last="**写好了**，在 `报告.md`。")
        self.assertEqual((self.shown, self.lit), ([("做完了 · 周报", "写好了，在 报告.md。", True)], [7]))
        self.turn(60, line="b", kind="needs_you", last="要不要也改封面？")
        self.assertEqual(self.shown[-1][:2], ("问你 · 改图", "要不要也改封面？"))
        self.w._tell("line", {"line": "a", "busy": True})  # still the same turn: it began when it began
        self.now += 10
        self.turn(10)
        self.assertEqual((len(self.shown), self.shown[-1][0]), (3, "做完了 · 周报"))

    def test_recordings_that_were_made_into_text(self):
        self.turn(60, news="有的没有转成", last="转好了 1 个：周会.txt。没有转成：坏.mp3。这个文件是空的。")
        self.assertEqual(self.shown, [("有的没有转成 · 周报", "转好了 1 个：周会.txt。没有转成：坏.mp3。这个文件是空的。", True)])

    def test_what_you_stopped_is_no_news_and_what_failed_always_is(self):
        self.turn(60, status="interrupted")
        self.assertEqual(self.shown, [])
        self.turn(2, status="error", why="DeepSeek 余额不足", last="DeepSeek 余额不足")
        self.assertEqual(self.shown, [("出错了 · 周报", "DeepSeek 余额不足", True)])

    def test_a_turn_begun_before_this_window_counts_as_long(self):
        self.w._tell("done", {"line": "a", "status": "ok", "last": "好了。"})
        self.assertEqual(self.shown[0][0], "做完了 · 周报")

    def test_a_question(self):
        self.w._tell("ask", {"request": "r1", "line": "b", "line_name": "改图", "kind": "choose", "question": "用哪种？", "options": ["红：热烈", "蓝"]})
        self.assertEqual(self.shown, [("等你回答 · 改图", "用哪种？第一，红；第二，蓝。", True)])
        self.w._tell("ask", {"request": "r2", "line": "", "question": "关掉后台服务吗？"})
        self.assertEqual(self.shown[-1][:2], ("等你回答", "关掉后台服务吗？"))

    def test_background_jobs_and_other_sessions(self):
        for state in ("running", "cancelled"):
            self.w._tell("job", {"job": "3", "line": "a", "state": state, "note": "下载模型"})
        self.w._tell("relay_reply", {"to": "论文", "text": "  "})
        self.assertEqual(self.shown, [])
        self.w._tell("job", {"job": "3", "line": "a", "state": "done", "note": "下载模型"})
        self.w._tell("job", {"job": "4", "line": "", "state": "failed", "note": "转码"})
        self.w._tell("relay_reply", {"to": "论文", "text": "第三段改好了。"})
        self.assertEqual([s[:2] for s in self.shown], [("后台任务做完了 · 周报", "下载模型"), ("后台任务失败了", "转码"), ("论文回复了", "第三段改好了。")])

    def test_no_sound_of_its_own_when_it_is_read_out(self):
        self.w.aloud = True
        self.turn(20)
        self.w._tell("ask", {"request": "r1", "line": "b", "question": "可以吗？"})
        self.turn(20, line="b")  # the answer of a conversation that is not in front is not read out
        self.assertEqual([s[2] for s in self.shown], [False, False, True])

    def test_only_while_you_do_not_see_the_window(self):
        self.seen = True
        self.turn(20)
        self.assertEqual(self.shown, [])
        self.seen = False
        self.w.cfg.notify = False
        self.turn(20)
        self.assertEqual((self.shown, self.lit), ([], []))

    def test_it_goes_when_you_have_looked(self):
        self.w._tick_notify()
        self.turn(20)
        self.w._tick_notify()
        self.assertEqual(len(self.shown), 1)
        self.seen = True
        for _ in range(3):
            self.w._tick_notify()
        self.assertEqual(self.shown[1:], ["clear"])

    def test_a_click_opens_the_conversation_it_is_about(self):
        self.turn(20, line="b")
        self.w.notifier.on_click()
        self.assertEqual((self.front, self.w.opened), ([7], ["b"]))
        self.turn(20)  # already the one in front
        self.w.notifier.on_click()
        self.assertEqual((self.front, self.w.opened), ([7, 7], ["b"]))
        self.w._tick_notify()
        self.assertNotIn("clear", self.shown)  # the notifier took it away itself


class TaskTests(NotifyTests):
    """What a 定时任务 came to, and a reminder."""

    def setUp(self):
        super().setUp()
        self.tones = []
        p = mock.patch.object(notify.audio, "tone", self.tones.append)
        p.start()
        self.addCleanup(p.stop)

    def over(self, **d):
        self.w._tell("task_over", {"task": "1", "line": "b", "line_name": "天气", "turn": "t1", "how": "ok", "why": "", "text": "**晴**，28 度。", **d})

    def test_a_task_is_told_once_however_short_it_was(self):
        self.turn(40, line="b", task="1")
        self.assertEqual(self.shown, [])  # its done says nothing: task_over follows
        self.over()
        self.over(how="asks", text="用哪一份？")
        self.over(how="failed", line="", text="", why="文件夹不在了")
        self.assertEqual(self.shown, [("做完了 · 改图", "晴，28 度。", True), ("问你 · 改图", "用哪一份？", True), ("没做成 · 天气", "文件夹不在了", True)])
        self.over(how="stopped")
        self.w.cfg.notify = False
        self.over()
        self.assertEqual(len(self.shown), 3)

    def test_a_reminder_comes_whatever_is_switched_off(self):
        remind = {"task": "1", "text": "交表", "time": "3月4日下午3点"}
        self.w.cfg.notify = False
        self.w._tell("remind", remind)
        self.assertEqual((self.shown, self.lit, self.tones), ([("提醒", "交表", True)], [7], []))
        self.seen = True  # you look at the window: the card is there, and it is read out or there is a tone
        self.w._tell("remind", remind)
        self.w.aloud = True
        self.w._tell("remind", remind)
        self.assertEqual((len(self.shown), self.tones), (1, ["listen"]))


@unittest.skipUnless(notify.os.name == "nt", "Windows")
class InFrontTests(unittest.TestCase):
    """Which window is in front, by a user32 of our own: 7 is this program's, 100 another one's."""

    def setUp(self):
        self.front, self.minimised = 100, False
        self.u = mock.Mock(GetForegroundWindow=lambda: self.front, IsIconic=lambda h: self.minimised, IsWindowVisible=lambda h: True, GetWindowLongW=lambda h, n: 0)
        for p in (mock.patch.object(notify.testing, "under_test_runner", return_value=False), mock.patch.object(notify, "_user32", lambda: self.u),
                  mock.patch.object(notify, "_ours", lambda u, h: h == 7), mock.patch.object(notify, "main_window", lambda: 7)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_minimised_window_is_not_seen_even_when_it_has_the_keyboard(self):
        for front, minimised, want in ((100, False, (0, False)), (7, False, (7, True)), (7, True, (0, False)), (0, False, (0, False))):
            self.front, self.minimised = front, minimised
            self.assertEqual((notify.in_front(), notify.in_sight()), want)

    def test_the_alarms_window_is_yours_when_you_come_to_it(self):
        w = Window()
        w.by_alarm, w._looked_at = True, mock.Mock()
        w._tick_notify()
        self.front, self.minimised = 7, True
        w._tick_notify()
        w._looked_at.assert_not_called()
        self.minimised = False
        w._tick_notify()
        w._looked_at.assert_called_once()

    def test_a_new_window_gets_nothing_until_it_is_there(self):
        there = notify.hands_off()
        self.assertEqual(self.u.LockSetForegroundWindow.call_args_list, [mock.call(1)])
        there()
        self.assertEqual(self.u.LockSetForegroundWindow.call_args_list, [mock.call(1), mock.call(2)])

    def test_a_question_brings_a_minimised_window_up(self):
        with mock.patch.object(notify, "bring_forward") as up:
            notify.unfold()
            up.assert_not_called()  # it is somewhere on the screen
            self.minimised = True
            notify.unfold()
            up.assert_called_once_with(7)


class FitTests(unittest.TestCase):
    def test_no_half_emoji_and_no_line_breaks(self):
        self.assertEqual(notify._fit("第一行\n  第二行", 63), "第一行 第二行")
        self.assertEqual(notify._fit("字" * 63, 63), "字" * 63)
        self.assertEqual(notify._fit("字" * 64, 63), "字" * 62 + "…")
        for n in range(1, 8):
            got = notify._fit("a" * n + "😀" * 40, 20)
            self.assertLessEqual(len(got.encode("utf-16-le")) // 2, 20)
            self.assertEqual(got, "a" * n + "😀" * ((19 - n) // 2) + "…")
        self.assertEqual(notify._fit("", 10), "")


if __name__ == "__main__":
    unittest.main()
