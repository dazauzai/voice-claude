"""While there is work the computer does not go to sleep by itself (awake.py). Windows is really asked in RealRequestTests alone, for a
moment each time; nothing here puts a computer to sleep or changes a setting of its."""
import asyncio
import ctypes
import itertools
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import test_switchboard
from tests.test_jobs import wait_for
from voiceclaude import awake, config, jobs, mcp_server, plan, switchboard, task_runs, testing, text
from voiceclaude.line import IDLE, WAITING, WORKING
from voiceclaude.switchboard import MANAGER

ROOT = Path(__file__).resolve().parent.parent


class Paper:
    """Stands in for Windows."""

    def __init__(self):
        self.asked, self.held, self.takes, self.key = 0, False, True, 0

    def touched(self):
        return self.key

    def on(self):
        self.asked += 1
        self.held = self.held or self.takes
        return self.takes

    def off(self):
        self.held = False


class HoldTests(unittest.TestCase):
    def setUp(self):
        self.now, self.work, self.wanted, self.windows = 1000.0, [], True, Paper()
        self.told = []
        self.a = awake.Awake(lambda: list(self.work), lambda: self.wanted, self.windows, lambda: self.now, lambda: self.told.append(self.a.told()))

    def look(self, later=awake.LOOK):
        self.now += later
        self.a.look()
        return self.windows.held

    def test_only_while_somebody_is_at_work(self):
        self.assertFalse(self.look())
        self.assertEqual(self.windows.asked, 0)
        self.work = ["「报表」"]
        with self.assertNoLogs(awake.log, "WARNING"):
            self.assertTrue(self.look())
        for _ in range(200):
            self.assertTrue(self.look())
        self.assertEqual(self.windows.asked, 1, "asked once, however long it takes")
        self.assertEqual(self.a.told(), "「报表」还没做完，电脑先不睡")
        self.work = []
        self.assertTrue(self.look())
        self.assertEqual(self.a.told(), "", "nothing is being done any more")
        held = [self.look() for _ in range(9)]
        self.assertEqual(held, [True] * 6 + [False] * 3)  # a little longer than the work: LINGER
        self.assertEqual(self.told, ["「报表」还没做完，电脑先不睡", ""], "said once each")
        self.assertGreater(awake.LINGER, 30 + awake.LOOK, "the next task on the timetable begins within half a minute")

    def test_what_follows_from_the_work_begins_in_time(self):
        self.work = ["「报表」"]
        self.look()
        self.work = []
        self.look(awake.LINGER - 1)
        self.work = ["「周报」"]
        self.assertTrue(self.look())
        self.assertEqual(self.windows.asked, 1)
        self.assertEqual(self.a.told(), "「周报」还没做完，电脑先不睡")

    def test_the_switch(self):
        self.wanted, self.work = False, ["「报表」"]
        self.assertFalse(self.look())
        self.assertEqual((self.windows.asked, self.a.told()), (0, ""))
        self.wanted = True
        self.assertTrue(self.look())
        self.wanted = False
        self.assertFalse(self.look(0.0), "at once, in the middle of the work")
        self.assertEqual(self.a.told(), "")

    def test_after_a_sleep_it_is_asked_for_anew(self):
        """Closing the lid ends what we had asked for."""
        self.work = ["「报表」"]
        self.look()
        self.assertTrue(self.look(3 * 3600))
        self.assertEqual(self.windows.asked, 2)
        self.assertTrue(self.look())
        self.assertEqual(self.windows.asked, 2)
        self.look(awake.LOOK + 3)  # the lid was closed for a moment only
        self.assertEqual(self.windows.asked, 3)
        self.look(-7200)  # the clock was put back: one more does no harm
        self.assertEqual((self.windows.asked, self.windows.held), (4, True))

    def test_the_lid_was_shut_and_the_programs_ran_on(self):
        """So it is on newer laptops: no gap between the looks. Somebody at the keyboard is the sign that it is open again."""
        self.work = ["「报表」"]
        self.look()
        for _ in range(100):  # nobody touches anything, also while it is shut
            self.look()
        self.assertEqual(self.windows.asked, 1)
        self.windows.key = 7
        with self.assertNoLogs(awake.log, "INFO"):
            self.look()
        self.assertEqual(self.windows.asked, 2)
        for n in range(23):  # you go on typing: a look every five seconds
            self.windows.key += 1
            self.look()
        self.assertEqual(self.windows.asked, 3, "once a minute at most")
        for _ in range(100):
            self.look()
        self.assertEqual(self.windows.asked, 4, "for the last key, and then no more")

    def test_the_clock_put_back_does_not_hold_it_for_hours(self):
        self.work = ["「报表」"]
        self.look()
        self.work = []
        self.assertFalse(self.look(-3600))

    def test_when_windows_says_no(self):
        self.windows.takes, self.work = False, ["「报表」"]
        with self.assertLogs(awake.log, "WARNING") as said:
            for _ in range(5):
                self.assertFalse(self.look())
        self.assertEqual((len(said.output), self.windows.asked, self.a.held), (1, 5, False))
        self.assertEqual(self.a.told(), "「报表」还没做完，可是 Windows 没有答应，电脑到点还是会睡")
        self.windows.takes = True
        self.assertTrue(self.look())
        self.work = []
        self.look(awake.LINGER)
        self.assertFalse(self.windows.held)

    def test_a_renewal_that_fails_leaves_the_old_one(self):
        self.work = ["「报表」"]
        self.look()
        self.windows.takes = False
        with self.assertLogs(awake.log, "WARNING"):
            self.look(3600)
        self.assertEqual((self.a.held, self.windows.asked), (True, 2))
        self.windows.takes = True
        self.look()
        self.look()
        self.assertEqual((self.a.refused, self.windows.asked), (False, 3), "tried again until Windows takes it")
        self.work = []
        self.look(awake.LINGER)
        self.assertFalse(self.windows.held)

    def test_it_ends_with_the_service_and_with_an_error(self):
        stopped, looks = threading.Event(), []

        def work():
            looks.append(self.windows.held)
            if len(looks) == 2:
                raise RuntimeError("unfit")
            if len(looks) == 4:
                stopped.set()
            return ["「报表」"]
        a = awake.Awake(work, lambda: True, self.windows)
        with mock.patch.object(awake, "LOOK", 0.01), self.assertLogs(awake.log, "ERROR"):
            a.run(stopped)
        self.assertEqual(looks, [False, True, False, True], "let go after the error, taken up again at the next look")
        self.assertEqual((self.windows.held, a.held, a.why), (False, False, []))

    def test_more_than_two(self):
        self.work = ["「甲」", "「乙」"]
        self.look()
        self.assertEqual(self.a.told(), "「甲」、「乙」还没做完，电脑先不睡")
        self.work = ["「甲」", "「乙」", "后台任务「下载」"]
        self.look()
        self.assertEqual(self.a.told(), "「甲」、「乙」等 3 件还没做完，电脑先不睡")

    def test_the_computer_the_tests_run_on_is_not_asked(self):
        r = awake.Request()
        self.assertTrue(testing.under_test_runner())
        self.assertTrue(r.on())
        self.assertIsNone(r.handle)


@unittest.skipUnless(sys.platform == "win32", "asks Windows")
class RealRequestTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(testing, "under_test_runner", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_taken_and_given_back(self):
        self.assertEqual(awake.Request.SYSTEM, 1, "0 would keep the screen on")
        r = awake.Request()
        self.assertTrue(r.on())
        first = r.handle
        self.addCleanup(r.off)
        self.assertTrue(first)
        with mock.patch.object(r, "off", wraps=r.off) as off:
            self.assertTrue(r.on())  # anew
        off.assert_called_once_with()  # and the old one is given back
        self.assertTrue(r.handle)
        last, k = r.handle, r.k32
        r.off()
        self.assertIsNone(r.handle)
        self.assertFalse(k.PowerClearRequest(last, r.SYSTEM), "there is nothing left to clear")
        r.off()  # twice does no harm

    def test_when_the_keyboard_was_used_last(self):
        now = ctypes.WinDLL("kernel32").GetTickCount
        now.restype = ctypes.c_uint32
        self.assertLess((now() - awake.Request.touched()) % 2**32, 90 * 86400 * 1000)

    @staticmethod
    def requests() -> int:
        """How many power requests there are in all of Windows, ours and those of other programs."""
        buf, got = ctypes.create_string_buffer(1 << 18), ctypes.c_ulong()
        if ctypes.WinDLL("ntdll").NtQueryObject(None, 3, buf, len(buf), ctypes.byref(got)):  # the kinds of objects, with their numbers
            return -1
        raw, at = buf.raw, 8
        for _ in range(int.from_bytes(raw[:4], "little")):
            length, room = (int.from_bytes(raw[at + n:at + n + 2], "little") for n in (0, 2))
            name = int.from_bytes(raw[at + 8:at + 16], "little") - ctypes.addressof(buf)
            if raw[name:name + length].decode("utf-16-le") == "PowerRequest":
                return int.from_bytes(raw[at + 16:at + 20], "little")
            at = (name + room + 7) & ~7
        return -1

    def test_windows_takes_it_back_from_a_process_that_is_killed(self):
        if self.requests() < 0:
            self.skipTest("this Windows does not say how many there are")
        code = (f"import sys; sys.path[:0] = {[str(ROOT), *sys.path]!r}\nimport time\nfrom voiceclaude import awake, testing\n"
                "testing.under_test_runner = lambda: False\nr = awake.Request()\nprint(int(r.on()), flush=True)\ntime.sleep(60)")
        seen = []
        for _ in range(5):  # another program may ask or let go in the same moment
            before = self.requests()
            child = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-X", "utf8", "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True)
            try:
                took = child.stdout.readline().strip()
                held = self.requests()
            finally:
                child.kill()
                child.wait()
                child.stdout.close()
            self.assertEqual(took, "1")
            time.sleep(0.2)
            seen.append((held - before, self.requests() - before))
            if seen[-1] == (1, 0):
                return
        self.fail(f"one more, and then none: {seen}")


class AtWorkTests(test_switchboard.SwitchboardTests):
    """What counts as work. (The tests of the class it is built on are not run again here.)"""

    def setUp(self):
        super().setUp()
        self.windows = self.sb.awake.request = Paper()

    def line(self):
        return self.sb.lines[MANAGER]

    def test_a_conversation_from_the_sentence_to_its_end(self):
        self.assertEqual(self.sb.at_work(), [])
        self.assertTrue(self.sb.say(MANAGER, "你好")["ok"])
        self.assertEqual(self.sb.at_work(), [f"「{self.line().name}」"])
        self.line().on_session("text", "好了。")
        self.line().on_session("done", {"status": "ok"})
        self.assertEqual(self.sb.at_work(), [])

    def test_a_question_counts_for_ten_minutes(self):
        self.sb.say(MANAGER, "你好")
        line = self.line()
        line.session.turn_active = True
        line.on_session("tool", {"name": "Bash", "input": {"command": "dir"}, "id": "t1"})
        line.state = WAITING
        self.clock[0] += awake.UNHEARD - 1
        self.assertEqual(len(self.sb.at_work()), 1)
        self.clock[0] += 2
        self.assertEqual(self.sb.at_work(), [], "it only waits for you")
        line.on_session("beat", {})  # a subagent of its goes on
        self.assertEqual(len(self.sb.at_work()), 1)
        self.clock[0] += awake.UNHEARD + 1
        self.assertEqual(self.sb.at_work(), [])
        line.state = WORKING  # answered
        self.assertEqual(len(self.sb.at_work()), 1, "a turn may be silent for as long as it likes")

    def test_an_answer_that_ends_with_a_question_is_over(self):
        self.sb.say(MANAGER, "你好")
        self.line().on_session("text", "要存成 Word 吗？")
        self.line().on_session("done", {"status": "ok"})
        self.assertIn(self.line().state, (WAITING, IDLE))
        self.assertEqual(self.sb.at_work(), [])

    def test_a_process_that_is_gone_is_not_at_work(self):
        self.sb.say(MANAGER, "你好")
        self.line().on_session("exit", 1)
        self.assertEqual(self.sb.at_work(), [])

    def test_a_task_that_is_about_to_begin(self):
        self.sb.tasks.starting.add("k1")
        self.sb.tasks.tried["k1"] = 1.0  # tried again every half minute, for the network: that may take all night
        self.assertEqual(self.sb.at_work(), [])
        self.sb.tasks.tried.clear()
        self.assertEqual(self.sb.at_work(), ["定时任务"])
        self.sb.say(MANAGER, "你好")
        self.assertEqual(self.sb.at_work(), [f"「{self.line().name}」"])

    def test_a_task_that_waits_until_you_have_done_talking(self):
        task = SimpleNamespace(waiting=task_runs.TALKING, chat=MANAGER, running=0.0, id="k1")
        with mock.patch.object(self.sb.tasks.table, "all", lambda: [task]):
            self.assertEqual(self.sb.at_work(), ["定时任务"])
            self.sb.say(MANAGER, "你好")
            self.line().state, self.line().session.turn_active = WAITING, True
            self.clock[0] += awake.UNHEARD + 1
            self.assertEqual(self.sb.at_work(), [], "it waits for your answer to a question there, as long as that takes")
            self.line().session.turn_active = False
            self.line().on_session("done", {"status": "ok"})
            self.assertEqual(self.sb.at_work(), ["定时任务"])
            for task.waiting in ("", task_runs.NEXT, task_runs.NO_NET):
                self.assertEqual(self.sb.at_work(), [], task.waiting)

    def test_what_claude_code_does_without_a_turn_of_yours(self):
        """An agent it has sent to the background goes on after the answer, and then it begins a turn by itself to report."""
        line, mine = self.line(), [f"「{self.line().name}」"]
        self.sb.say(MANAGER, "查一下")
        line.on_session("tool", {"name": "Agent", "input": {"prompt": "x", "run_in_background": True}, "id": "t1"})
        line.on_session("text", "在查了，好了告诉你。")
        line.on_session("done", {"status": "ok"})
        self.assertFalse(line.in_turn)
        self.clock[0] += 300
        self.assertEqual(self.sb.at_work(), mine, "not heard of yet")
        for _ in range(12):
            line.on_session("beat", {})
            self.clock[0] += 300
            self.assertEqual(self.sb.at_work(), mine)
        line.on_session("tool", {"name": "Read", "input": {"file_path": "a"}, "id": "t2"})  # the turn it has begun itself
        self.clock[0] += 300
        self.assertEqual(self.sb.at_work(), mine)
        line.on_session("done", {"status": "ok", "unasked": True})
        self.assertEqual(self.sb.at_work(), [])
        line.on_session("beat", {})
        self.assertEqual(self.sb.at_work(), mine, "a second one")
        self.clock[0] += awake.UNHEARD
        self.assertEqual(self.sb.at_work(), [])
        line.on_session("beat", {})
        line.on_session("exit", 1)
        self.assertEqual(self.sb.at_work(), [])

    def test_a_late_word_of_another_engine_is_no_work(self):
        line = self.line()
        line.engine = "native"
        self.sb.say(MANAGER, "你好")
        line.on_session("done", {"status": "interrupted"})
        line.on_session("tool_result", {"id": "t1", "ok": True, "output": "x"})
        self.assertEqual(self.sb.at_work(), [])

    def test_an_answered_question_with_another_one_open(self):
        """Two tools of one turn ask. You answer the first after a long while and do not see the second."""
        self.sb.say(MANAGER, "你好")
        line = self.line()
        line.session.turn_active, line.state = True, WORKING
        got = []
        asking = [threading.Thread(target=lambda q=q: got.append(self.sb.ask_frontend(MANAGER, "click", q, wait=True)), daemon=True) for q in "甲乙"]
        asking[0].start()
        self.assertTrue(wait_for(lambda: self.sb.open_questions()))
        asking[1].start()
        self.assertTrue(wait_for(lambda: len(self.sb.pending) == 2))
        self.clock[0] += awake.UNHEARD + 1
        self.assertEqual(self.sb.at_work(), [])
        self.sb.answer(self.sb.open_questions()[0]["request"], True)
        self.assertTrue(wait_for(lambda: got and self.sb.open_questions()))
        self.assertEqual(line.state, WAITING)
        self.assertEqual(len(self.sb.at_work()), 1)
        self.clock[0] += awake.UNHEARD + 1
        self.assertEqual(self.sb.at_work(), [])
        self.sb.answer(self.sb.open_questions()[0]["request"], True)
        for t in asking:
            t.join(5)
        self.assertEqual(len(self.sb.at_work()), 1)

    def test_background_jobs(self):
        def job(id, note, state="running", command="run"):
            return jobs.Job(id=id, command=command, cwd="", line="", note=note, pid=0, log="", started=float(ord(id)), state=state)
        self.jobs.jobs = {j.id: j for j in (job("a", "下载模型"), job("b", "旧的", "done"), job("c", "网页服务"), job("d", "", command="curl -H 'Authorization: Bearer sk-0123456789abcdef0123456789' x"))}
        self.sb.stands_by = mock.Mock(side_effect=lambda j: j.id == "c")
        said = self.sb.at_work()
        self.assertEqual(said[-1], "后台任务「下载模型」")
        self.assertEqual(len(said), 2)
        self.assertNotIn("0123456789", said[0])
        self.sb.stands_by.only.assert_called_once()
        self.assertEqual(sorted(self.sb.stands_by.only.call_args[0][0]), ["a", "c", "d"])

    def test_the_switch_and_its_words(self):
        saved = []
        with mock.patch.object(switchboard, "config_save", lambda *a: saved.append(a)):
            self.sb.say(MANAGER, "你好")
            self.sb.awake.look()
            self.assertTrue(self.windows.held)
            r = self.sb.control_request(MANAGER, "set_keep_awake", {"on": False})
            self.assertEqual((r["ok"], r["message"]), (True, "好，电脑照常睡眠，干活时也一样。"))
            self.assertFalse(self.windows.held, "at once")
            self.assertEqual(self.sb.phrase("keep_awake_on")["spoken"], "好，插着电的时候，活没做完电脑不会自己睡着；合上盖子还是会睡。")
            self.assertTrue(self.windows.held)
            self.sb.phrase("keep_awake_off")
            self.windows.takes = False
            with self.assertLogs(awake.log, "WARNING"):
                self.assertEqual(self.sb.set_keep_awake(True)["message"], "开了，可是 Windows 没有答应，电脑到点还是会睡。")
            self.sb.phrase("keep_awake_off")
        self.assertEqual(saved, [("daemon", "keep_awake", on) for on in (False, True, False, True, False)])
        self.assertEqual([on for on, _ in itertools.groupby(d["on"] for k, d in self.events if k == "awake")], [True, False, True, False, True, False])

    def test_the_switch_stays_as_it_was_when_the_file_cannot_be_written(self):
        with mock.patch.object(switchboard, "config_save", side_effect=PermissionError("no")), self.assertRaises(PermissionError):
            self.sb.set_keep_awake(False)
        self.assertTrue(self.sb.cfg.keep_awake)

    def test_the_windows_hear_when_the_reason_changes(self):
        def heard():
            return sum(k == "awake" for k, _ in self.events)
        self.sb.say(MANAGER, "你好")
        self.assertEqual(heard(), 0)
        for _ in range(3):
            self.sb.awake.look()
        self.assertEqual(heard(), 1)
        self.line().on_session("done", {"status": "ok"})
        for _ in range(3):
            self.sb.awake.look()
        self.assertEqual(heard(), 2)

    def test_the_model_can_tell_why(self):
        self.assertTrue(self.sb.control_request(MANAGER, "get_settings", {})["message"].endswith("；干活时电脑不自动睡眠开"))
        self.sb.say(MANAGER, "你好")
        self.sb.awake.look()
        self.assertIn("干活时电脑不自动睡眠开（这个对话还没做完，电脑先不睡）", self.sb.control_request(MANAGER, "get_settings", {})["message"])

    def test_a_model_does_not_hear_what_was_said_in_other_conversations(self):
        """One without a name is called by its first sentence; that may be private, or begin with a key."""
        key = "sk-0123456789abcdef0123456789"
        line = self.line()
        line.name = f"{key[:26]}…"
        self.sb.say(MANAGER, "你好")
        self.jobs.jobs = {"a": jobs.Job(id="a", command="x", cwd="", line="", note="下载模型", pid=0, log="", started=1.0)}
        self.sb.stands_by = mock.Mock(return_value=False)
        self.sb.awake.look()
        self.assertNotIn("0123456789", self.sb.awake.told())
        other = SimpleNamespace(name="离婚协议")
        self.assertEqual((self.sb._why_awake(line), self.sb._why_awake(other), self.sb._why_awake(None)),
                         (["这个对话", "后台任务「下载模型」"], ["后台任务「下载模型」", "另外 1 个对话"], ["后台任务「下载模型」", "另外 1 个对话"]))
        self.assertEqual(self.sb.awake.told(self.sb._why_awake(other)), "后台任务「下载模型」、另外 1 个对话还没做完，电脑先不睡")


for _name in [n for n in dir(test_switchboard.SwitchboardTests) if n.startswith("test_")]:  # only what is new above
    if _name not in vars(AtWorkTests):
        setattr(AtWorkTests, _name, None)


class WordsTests(unittest.TestCase):
    def test_tool_phrases_and_setting(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["set_keep_awake"].parameters["properties"]), ["on"])
        self.assertIn("合上盖子", tools["set_keep_awake"].description)
        self.assertIn("电池", tools["set_keep_awake"].description)
        with mock.patch.object(mcp_server, "call", return_value="好") as call:
            for on in (True, False):
                asyncio.run(mcp_server.server.call_tool("set_keep_awake", {"on": on}))
            asyncio.run(mcp_server.server.call_tool("run_in_background", {"command": "python 整理.py", "endless": True}))
            asyncio.run(mcp_server.server.call_tool("run_in_background", {"command": "python 整理.py"}))
        self.assertEqual(call.mock_calls, [mock.call("set_keep_awake", on=True), mock.call("set_keep_awake", on=False),
                                           mock.call("run_in_background", command="python 整理.py", note="", endless=True),
                                           mock.call("run_in_background", command="python 整理.py", note="", endless=False)])
        self.assertIn("set_keep_awake", plan.LOOKS)
        self.assertNotIn("set_keep_awake", task_runs.ALONE)
        self.assertLessEqual({"keep_awake_on", "keep_awake_off"}, switchboard.PHRASES)
        self.assertEqual({w: text.fixed_phrase(w) for w in ("干活时别让电脑睡着", "好，干活的时候不要让电脑睡着。", "打开防睡眠", "让电脑照常睡眠", "把防睡眠关掉")},
                         {"干活时别让电脑睡着": "keep_awake_on", "好，干活的时候不要让电脑睡着。": "keep_awake_on", "打开防睡眠": "keep_awake_on",
                          "让电脑照常睡眠": "keep_awake_off", "把防睡眠关掉": "keep_awake_off"})
        for w in ("别让电脑睡着", "电脑怎么没睡", "做完让电脑睡眠", "让电脑睡眠", "防睡眠是什么", "写一段防睡眠的代码", "下完以后让电脑照常睡", "电脑睡着了怎么办",
                  "电脑照常睡眠", "让电脑照常睡吗？", "让电脑照常睡？", "防睡眠打开?"):  # (said about it, or asked)
            self.assertIsNone(text.fixed_phrase(w), w)

    def test_kept_in_the_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        f = tmp / "config.toml"
        self.assertTrue(config.load(f).keep_awake, "on unless it is switched off")
        f.write_text("[daemon]\nmax_lines = 4  # mine\n", "utf-8")
        config.save("daemon", "keep_awake", False, f)
        self.assertEqual((config.load(f).keep_awake, config.load(f).max_lines), (False, 4))
        for header in ("[daemon]   # 后台", "[ daemon ]"):  # as somebody has written it by hand
            f.write_text(f"{header}\nmax_lines = 4\n\n[ui]\nfont_size = 14\n", "utf-8")
            config.save("daemon", "keep_awake", False, f)
            c = config.load(f)
            self.assertEqual((c.keep_awake, c.max_lines, c.font_size), (False, 4, 14), header)
        self.assertTrue(config.load(ROOT / "config.example.toml").keep_awake)


class StandsByTests(unittest.TestCase):
    def setUp(self):
        self.now, self.used, self.ports, self.fam = 0.0, {7: (0.0, 0)}, set(), [7]
        for name, fn in (("family", lambda pid: list(self.fam)), ("listening", lambda: set(self.ports)), ("spent", lambda p: self.used.get(p, (0.0, 0)))):
            p = mock.patch.object(awake, name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.s = awake.StandsBy(lambda: self.now)

    def job(self, command="python app.py", id="a"):
        return jobs.Job(id=id, command=command, cwd="", line="", note="", pid=7, log="", started=0.0)

    def minutes(self, n, cpu=0.0, moved=0, command="python app.py"):
        """n minutes go by, looked at every five seconds, with so much of a core and so many bytes a second. Does it only stand by?"""
        said = []
        for _ in range(int(n * 12)):
            self.now += 5
            a, b = self.used[7]
            self.used[7] = (a + cpu * 5, b + moved * 5)
            said.append(self.s(self.job(command)))
        return said[-1]

    def test_a_job_that_only_waits_is_at_work_until_it_ends(self):
        self.assertFalse(self.s(self.job()))
        self.assertFalse(self.minutes(600))

    def test_a_server_nobody_uses(self):
        self.ports = {7}
        with self.assertNoLogs(awake.log, "WARNING"):
            self.assertFalse(self.s(self.job()))
            self.assertFalse(self.minutes(4))
        self.assertTrue(self.minutes(2))
        self.assertFalse(self.minutes(1.1, moved=200_000), "somebody uses it again")
        self.assertFalse(self.minutes(3))
        self.assertTrue(self.minutes(3))

    def test_one_that_computes_or_downloads_is_at_work_also_when_it_listens(self):
        self.ports = {7}
        self.assertFalse(self.minutes(60, cpu=0.5))
        self.assertFalse(self.minutes(60, moved=50_000))
        self.assertTrue(self.minutes(10, cpu=0.01, moved=300), "a look at its files now and then is no work")

    def test_a_program_that_watches_files(self):
        self.assertTrue(self.minutes(7, command="npx tsc --watch"))
        self.assertTrue(self.minutes(7, command="ping -t 127.0.0.1"))

    def test_the_model_has_said_that_it_does_not_end(self):
        job = self.job("python 整理下载.py")
        job.endless = True
        said = []
        for _ in range(84):
            self.now += 5
            said.append(self.s(job))
        self.assertEqual((said[0], said[-1]), (False, True))

    def test_the_work_may_be_done_by_what_it_has_started(self):
        self.ports, self.fam = {7}, [7, 8]
        self.used[8] = (0.0, 0)
        self.minutes(6)
        for _ in range(24):
            self.now += 5
            self.used[8] = (self.used[8][0] + 4.0, 0)
            last = self.s(self.job())
        self.assertFalse(last)

    def test_what_cannot_be_measured_counts(self):
        with mock.patch.object(awake, "family", side_effect=OSError("no")), self.assertLogs(awake.log, "WARNING"):
            self.assertFalse(self.minutes(20))

    def test_the_ended_ones_are_forgotten(self):
        self.s(self.job()), self.s(self.job(id="b"))
        self.s.only(["b"])
        self.assertEqual(list(self.s.seen), ["b"])


@unittest.skipUnless(sys.platform == "win32", "asks Windows")
class MeasuredTests(unittest.TestCase):
    def child(self, code):
        """A process of its own that says when it is ready."""
        p = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-c", code + "\nprint(1, flush=True)\ntime.sleep(60)"], stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        p.stdout.readline()
        return p.pid

    def test_a_number_that_was_given_again_is_no_child(self):
        kid = self.child("import time")
        self.assertIn(kid, awake.family(os.getpid()))
        with mock.patch.object(jobs, "born", lambda pid: 1 if pid == kid else 2):
            self.assertNotIn(kid, awake.family(os.getpid()))

    def test_who_listens_on_either_kind_of_address(self):
        calm, four = self.child("import time"), self.child("import socket, time\ns = socket.create_server(('127.0.0.1', 0))")
        self.assertEqual(awake.listening() & {calm, four}, {four})
        if socket.has_ipv6:
            six = self.child("import socket, time\ntry:\n    s = socket.create_server(('::1', 0), family=socket.AF_INET6)\nexcept OSError:\n    s = socket.create_server(('127.0.0.1', 0))")
            self.assertIn(six, awake.listening())

    def test_it_can_be_asked_for_days(self):
        """Nothing is left open: the service runs for weeks."""
        k, many = ctypes.WinDLL("kernel32"), ctypes.c_uint32()
        k.GetCurrentProcess.restype = ctypes.c_void_p

        def handles():
            k.GetProcessHandleCount(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.byref(many))
            return many.value
        for f in (lambda: awake.family(os.getpid()), awake.listening, lambda: awake.spent(os.getpid())):
            f()
            before = handles()
            for _ in range(30):
                f()
            self.assertLess(handles() - before, 15)

    def test_real_programs(self):
        """A web server nobody uses, a program that computes and one that saves while they listen, a script that only waits; each started as a
        background job is."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "busy.py").write_text("import socket\ns = socket.create_server(('127.0.0.1', 0))\nwhile True:\n    sum(range(10000))\n", "utf-8")
        (tmp / "calm.py").write_text("import time\ntime.sleep(60)\n", "utf-8")
        (tmp / "saves.py").write_text("import socket, time\ns = socket.create_server(('127.0.0.1', 0))\nf = open('got.bin', 'wb', 0)\n"
                                      "while True:\n    f.write(b'x' * 20000)\n    f.seek(0)\n    time.sleep(0.1)\n", "utf-8")
        j = jobs.Jobs(tmp / "jobs", tmp / "jobs.json", lambda job: None, poll_seconds=0.2)
        self.addCleanup(j.close)
        self.addCleanup(j.cancel_all)
        py = f'"{sys.executable}"'
        at = {k: j.start(c, str(tmp), "l", k) for k, c in (("idle", f"{py} -m http.server 0 --bind 127.0.0.1"), ("busy", f"{py} busy.py"),
                                                           ("calm", f"{py} calm.py"), ("saves", f"{py} saves.py"))}
        until = time.monotonic() + 40
        while time.monotonic() < until and not all(awake.listening() & set(awake.family(at[k].pid)) for k in ("idle", "busy", "saves")):
            time.sleep(0.2)
        time.sleep(0.5)
        s = awake.StandsBy()
        s.EVERY, s.QUIET = 1.0, 2.5
        said = {}
        until = time.monotonic() + 5
        while time.monotonic() < until:
            said = {k: s(job) for k, job in at.items()}
            time.sleep(0.25)
        self.assertEqual({job.state for job in j.list()}, {"running"})
        self.assertEqual(said, {"idle": True, "busy": False, "calm": False, "saves": False})


if __name__ == "__main__":
    unittest.main()
