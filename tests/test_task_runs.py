"""定时任务 in the service (task_runs.py): what happens when one is due, and how it is set, changed and shown."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tests import test_conversations as tc
from tests.test_conversations import KEY, Case as Conv, until
from voiceclaude import access, alarm, files, native_api, paths, plan, schedule, session_store, task_runs, text
from voiceclaude.line import CLOSED, DEAD, IDLE, STOPPED, WAITING, WORKING
NO_WAY = "电脑没有联网：看看 Wi-Fi 或者网线。"


class Clock:
    def __init__(self, text):
        self.to(text)

    def to(self, text):
        self.t = datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()

    def __call__(self):
        return self.t


class Case(Conv):
    """It is Wednesday evening; "一" is due at nine on Thursday, when nothing else is said."""

    def setUp(self):
        self.clock = Clock("2027-03-03 20:10")
        super().setUp()
        self.addCleanup(lambda: self.sb._cancel_pending(None))
        self.asked = self.answered()
        self.a = self.sb.create_chat(cwd=str(self.work))["line"]

    def tool(self, path, line="", **d):
        return self.sb.control_request(line or self.a, path, d)

    def set(self, what="一", time="09:00", day="每天", **d):
        r = self.tool("schedule_create", what=what, **({"time": time, "day": day} if "in_minutes" not in d else {}), **d)
        self.assertTrue(r["ok"], r)
        return r["message"]

    def tick(self, at=""):
        if at:
            self.clock.to(at)
        self.sb.tasks.tick()
        self.assertTrue(until(lambda: not self.sb.tasks.starting, 5), "it did not begin")

    def task(self, id="1"):
        return self.sb.tasks.table.tasks.get(id)

    def row(self, id="1"):
        return next(r for r in self.sb.tasks.rows() if r["task"] == id)

    def at_work(self, id="1"):
        """The line that is at this task."""
        t = self.task(id)
        line = self.sb.lines.get(t.chat) if t else None
        return line if line is not None and t.running else None

    def run_it(self, answer="好了", at="2027-03-04 09:00", id="1", **kw):
        self.tick(at)
        line = self.at_work(id)
        self.assertIsNotNone(line, "it is not at work")
        line.session.answers(answer, **kw)
        return line

    def over(self):
        return [(d["how"], d["why"]) for d in self.of("task_over")]


class RunTests(Case):
    def test_from_the_first_word_to_the_second_day(self):
        said = self.set("查今天的天气和新闻，说给我听", day="每天早上", title="天气和新闻")
        self.assertEqual((self.asked[0]["question"], self.asked[0]["action"]), ("每天上午9点：查今天的天气和新闻，说给我听。下一次是明天（3月4日 周四）上午9点。可以吗？", "schedule"))
        self.assertIn(str(self.work), self.asked[0]["detail"])
        self.assertIn("定好了（编号 1）：每天上午9点，下一次是明天（3月4日 周四）上午9点。", said)
        self.assertIn("要开着才会做", said)
        self.tick("2027-03-04 08:59")
        self.assertIsNone(self.at_work())
        self.assertEqual(self.sb.tasks.wait(), 30)
        self.clock.t += 50
        self.assertEqual(self.sb.tasks.wait(), 10)
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        self.assertEqual((self.sb.active_id, line.state, line.name, line.cwd), (self.a, WORKING, "天气和新闻", str(self.work)))
        self.assertTrue(line.session.sent[0].startswith("（定时任务 1，2027-03-04 09:00 周四到点，自己开始的，用户可能不在电脑前。"), line.session.sent)
        self.assertTrue(line.session.sent[0].endswith("）\n查今天的天气和新闻，说给我听"))
        self.assertEqual(line.store.turns[-1]["user"], "查今天的天气和新闻，说给我听")  # shown without the note
        self.tick()
        self.assertEqual(len(line.session.sent), 1)  # not twice
        self.assertEqual(self.row()["state"], "正在做")
        line.session.answers("晴，28 度。新闻三条。")
        d = self.of("task_over")[-1]
        self.assertEqual((d["task"], d["how"], d["text"], d["line"], d["turn"]), ("1", "ok", "晴，28 度。新闻三条。", line.id, line.store.turns[-1]["id"]))
        self.assertEqual((line.unread(), line.keep_alive), ([], False))  # the line may close; the timetable keeps the news
        chat = next(c for c in self.sb.list_chats()["chats"] if c["line"] == line.id)
        self.assertEqual((chat["unread"], chat["task"], chat["title"]), (1, "1", "天气和新闻"))
        self.assertEqual((self.row()["last"], self.row()["next"]), ("今天上午9点做完了", "明天（3月5日 周五）上午9点"))
        self.sb.select_chat(line.id)
        self.assertEqual((self.task().unseen, self.sb._chat_record(line)["unread"]), (False, 0))
        self.sb.rename_chat(line.id, "早报")
        line.store.allow({"kind": "folder", "what": str(self.work), "name": "改「work」里的文件"})
        self.sb.select_chat(self.a)
        self.tick("2027-03-05 09:00")
        again = self.at_work()
        self.assertIsNot(again, line)
        self.assertEqual((again.id, again.name, self.sb.active_id, len(again.store.turns)), (line.id, "早报", self.a, 2))
        self.assertEqual((again.store.handed_on(), len(again.store.allowed())), ([], 1))  # an empty head; 都允许 stays
        self.assertIn("上次（2027-03-04 09:00 周四）的结果：晴，28 度。", again.session.sent[0])

    def test_a_reminder_needs_no_model_and_no_question(self):
        said = self.set("交表", time="15:00", day="明天", remind_only=True)
        self.assertIn("定好了（编号 1）：明天（3月4日 周四）下午3点。", said)
        self.assertIn("要开着才会提醒", said)
        self.assertEqual(self.asked, [])
        with mock.patch.object(self.sb, "reach", side_effect=AssertionError), mock.patch.object(self.sb, "provider_status", side_effect=AssertionError):
            self.tick("2027-03-04 15:00")
        card = {"task": "1", "text": "交表", "time": "3月4日下午3点"}
        self.assertEqual((self.of("remind"), self.sb.tasks.cards()), ([card], [card]))  # (the second for a window that connects later)
        self.tick("2027-03-04 15:01")
        self.assertEqual(len(self.of("remind")), 1)
        self.assertEqual(self.sb.tasks.page({"task": "1", "do": "seen"}), {"ok": True, "message": ""})
        self.assertEqual((self.sb.tasks.cards(), self.task(), self.of("remind_over")), ([], None, [{"task": "1"}]))

    def test_reminders_come_late_rather_than_never(self):
        self.set("时间到了", in_minutes=30, remind_only=True)
        self.set("开会", time="10:00", day="周四", remind_only=True)
        self.tick("2027-03-09 08:00")  # the computer was asleep
        self.assertEqual([(d["text"], d["time"]) for d in self.of("remind")], [("时间到了", "3月3日晚上8点40分"), ("开会", "3月4日上午10点")])

    def test_without_a_network_it_waits(self):
        self.set()
        self.sb.reach = lambda p, cfg=None: (False, NO_WAY)
        self.tick("2027-03-04 09:00")
        self.assertEqual((self.row()["state"], self.task().chat, self.over()), ("电脑没有联网，连上就做", "", []))
        n = len(self.of("tasks_changed"))
        self.tick()
        self.assertEqual(len(self.of("tasks_changed")), n)  # said once
        self.assertEqual(self.sb.tasks.state()["next"], self.clock())  # it has something to do: no standby now
        self.clock.to("2027-03-04 10:00")
        self.sb.tasks.page({"task": "1", "do": "now"})
        self.assertTrue(until(lambda: self.over()))
        self.assertEqual((self.over(), self.row()["state"]), ([("failed", NO_WAY)], "电脑没有联网，连上就做"))  # nine o'clock is still to be done
        self.sb.reach = lambda p, cfg=None: (True, "")
        line = self.run_it(at="2027-03-04 10:30")
        self.assertIn("2027-03-04 09:00 周四到点", line.session.sent[0])
        self.assertIn("现在才做，已经是 2027-03-04 10:30 周四。", line.session.sent[0])
        self.assertEqual((self.row()["state"], self.over()[1:]), ("", [("ok", "")]))

    def test_no_network_all_day(self):
        self.set()
        self.sb.reach = lambda p, cfg=None: (False, NO_WAY)
        self.tick("2027-03-04 09:00")
        self.tick("2027-03-05 07:00")
        self.assertEqual((self.row()["last"], self.row()["state"], self.row()["bad"], self.task().on), ("昨天上午9点错过了：电脑没有联网，连上就做", "", True, True))
        self.assertEqual(self.of("tasks_changed")[-1]["bad"], 1)
        self.sb.tasks.rows()
        self.assertEqual(self.sb.tasks.state()["bad"], 1)
        self.sb.tasks.look()  # you have opened the list
        self.assertEqual((self.of("tasks_changed")[-1]["bad"], self.row()["last"]), (0, "昨天上午9点错过了：电脑没有联网，连上就做"))

    def test_no_key_and_no_folder_are_told_once(self):
        gone = self.tmp / "gone"
        gone.mkdir()
        self.set()
        self.a = self.sb.create_chat(cwd=str(gone))["line"]
        self.set("二", time="10:00")
        gone.rmdir()
        access.save_auth({"deepseek_api_key": ""})
        self.tick("2027-03-04 09:00")
        self.tick()
        self.assertEqual(len(self.over()), 1)
        self.assertEqual(self.over()[0][0], "failed")
        self.assertIn("API key", self.over()[0][1])
        self.assertTrue(self.task().on)
        access.save_auth({"deepseek_api_key": KEY})
        self.tick("2027-03-04 10:00")
        self.assertEqual(self.over()[1:], [("failed", f"文件夹不在了：{gone}")])
        self.assertEqual((gone.exists(), self.row("2")["last"]), (False, f"今天上午10点没做成：文件夹不在了：{gone}"))
        self.assertEqual((self.sb.tasks.state()["bad"], self.task("2").unseen), (2, False))  # (there is no conversation to look at)
        access.save_auth({"deepseek_api_key": KEY})
        self.run_it(at="2027-03-05 09:00")
        self.assertEqual((self.sb.tasks.state()["bad"], self.task().unseen), (1, True))
        self.run_it("", at="2027-03-06 09:00", status="error")
        self.assertEqual((self.row()["bad"], self.sb.tasks.state()["bad"], self.task().unseen), (True, 1, True))  # its conversation shows it

    def test_a_start_that_fails_slowly_is_told_once(self):
        self.set()
        access.save_auth({"deepseek_api_key": ""})
        real, inside = self.sb.tasks._over, threading.Event()

        def slow(*a, **k):
            if threading.current_thread().name.startswith("task-"):
                inside.set()
                time.sleep(0.3)  # between "it did not begin" and "it has been told"
            real(*a, **k)
        self.sb.tasks._over = slow
        self.clock.to("2027-03-04 09:00")
        self.sb.tasks.tick()
        self.assertTrue(inside.wait(5))
        self.sb.tasks.tick()
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.tick()
        self.assertEqual([how for how, _ in self.over()], ["failed"])

    def test_now_and_the_clock_in_the_same_moment(self):
        self.set()
        self.clock.to("2027-03-04 09:00")
        for asked in (False, True):
            self.sb.tasks._begin(self.task(), self.clock(), asked)
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.assertEqual(len(self.at_work().session.sent), 1)

    def test_one_after_the_other(self):
        self.set()
        self.set("二")
        self.tick("2027-03-04 09:00")
        one = self.at_work()
        self.assertEqual((self.at_work("2"), self.row("2")["state"]), (None, "等前一个做完"))
        got = []
        threading.Thread(target=lambda: got.append(self.gate(one.id)), daemon=True).start()
        self.assertTrue(until(lambda: one.state == WAITING))
        self.assertEqual(self.row()["state"], "等你回答")
        self.tick()  # the second one does not stand behind a question to somebody who is away
        two = self.at_work("2")
        self.sb.answer(self.of("ask")[-1]["request"], True)
        self.assertTrue(until(lambda: got))
        two.session.answers("二好了")
        one.session.answers("一好了")
        self.assertEqual([d["text"] for d in self.of("task_over")], ["二好了", "一好了"])
        self.assertEqual(self.sb.active_id, self.a)

    def gate(self, line, action="native_write", question="要写 周报.docx，可以吗？"):
        self.sb.emit = lambda k, d: self.events.append((k, d))  # nobody answers
        return self.sb.gate(line, action, question)

    def test_one_that_cannot_begin_does_not_hold_up_the_others(self):
        self.set()
        self.sb.reach = lambda p, cfg=None: (p != "deepseek", NO_WAY)
        self.assertTrue(self.sb.switch_provider("kimi", self.a)["ok"])
        self.set("二", time="09:01")
        self.tick("2027-03-04 09:05")
        for _ in range(3):
            self.tick()
        self.assertEqual((self.row()["state"], self.row("2")["state"]), ("等前一个做完", "正在做"))
        self.at_work("2").session.answers("二好了")
        self.tick()
        self.assertEqual((self.row()["state"], self.over()), ("电脑没有联网，连上就做", [("ok", "")]))

    def test_several_without_a_network(self):
        self.set()
        self.set("二")
        self.sb.reach = lambda p, cfg=None: (False, NO_WAY)
        for _ in range(3):
            self.tick("2027-03-04 09:00")
        self.assertEqual([self.row(i)["state"] for i in "12"], ["电脑没有联网，连上就做"] * 2)  # none of them waits for another one
        n = len(self.of("tasks_changed"))
        self.tick()
        self.assertEqual(len(self.of("tasks_changed")), n)

    def test_three_at_once(self):
        """Each opens a conversation; none of them is closed to make room for the next."""
        for what in "一二三":
            self.set(what)
        real = self.sb.open_line

        def slow(*a, **k):
            line = real(*a, **k)
            time.sleep(0.05)
            return line
        with mock.patch.object(self.sb, "open_line", slow):
            for i in "123":
                self.assertTrue(self.sb.tasks.page({"task": i, "do": "now"})["ok"])
            self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.assertEqual([self.row(i)["state"] for i in "123"], ["正在做"] * 3, self.over())

    def test_still_at_the_last_one_when_it_is_due_again(self):
        self.set(time="09:00,09:30")
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        self.tick("2027-03-04 09:31")
        line.session.answers("好了")
        self.tick("2027-03-04 09:32")
        self.assertEqual((len(line.session.sent), self.at_work(), self.over()), (1, None, [("ok", "")]))

    def test_due_again_while_it_waits_for_your_answer(self):
        """You were away: today's is not left out for yesterday's question."""
        self.set()
        self.tick("2027-03-04 09:00")
        line, got = self.at_work(), []
        threading.Thread(target=lambda: got.append(self.gate(line.id)), daemon=True).start()
        self.assertTrue(until(lambda: line.state == WAITING))
        self.tick("2027-03-05 09:00")
        self.assertEqual((self.row()["state"], self.over()), ("等你回答", []))
        self.sb.answer(self.of("ask")[-1]["request"], True)
        self.assertTrue(until(lambda: got))
        self.tick("2027-03-05 09:20")
        self.assertEqual(self.row()["state"], "正在做")  # yesterday's
        line.session.answers("周四的好了")
        self.assertIn("2027-03-05 09:00 周五到点", self.run_it("周五的好了", at="2027-03-05 09:21").session.sent[0])
        self.assertEqual([d["text"] for d in self.of("task_over")], ["周四的好了", "周五的好了"])

    def test_the_end_of_a_long_result_is_handed_on(self):
        self.set()
        self.run_it("接着看下一家。" * 400 + "最便宜的是第三家，128 元。")
        self.tick("2027-03-05 09:00")
        told = self.at_work().session.sent[0]
        self.assertIn("最便宜的是第三家，128 元。", told)
        self.assertLess(len(told), 2000)

    def test_its_conversation_is_deleted(self):
        self.set()
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        self.assertTrue(self.sb.delete_chat(line.id, force=True)["ok"])
        self.tick()
        self.assertEqual((self.task().last["how"], self.task().running), ("stopped", 0.0))
        self.run_it(at="2027-03-05 09:00")
        self.assertNotEqual(self.task().chat, line.id)
        # the last of your own was in front and is deleted: not put into a task's
        self.assertTrue(self.sb.delete_chat(self.a, force=True)["ok"])
        self.assertNotEqual(self.sb.active_id, self.task().chat)

    def test_cut_off_by_the_end_of_the_program(self):
        self.set()
        self.tick("2027-03-04 09:00")
        self.sb.shutdown()
        self.assertEqual(self.over(), [])
        self.sb = self.service()
        self.assertEqual((self.row()["last"], self.task().unseen, self.task().on), ("今天上午9点没做完：voice-claude 关掉了", True, True))
        self.tick("2027-03-04 09:05")
        self.assertIsNone(self.at_work())  # it may have done half of it: not once more by itself

    def test_the_process_goes_away(self):
        self.set()
        self.tick("2027-03-04 09:00")
        self.at_work().on_session("exit", 1)
        self.assertEqual((self.over(), self.of("done")[-1]["task"]), ([("failed", "程序退出了")], "1"))  # at once
        self.assertEqual([d["text"] for d in self.of("notice") if "退出" in d["text"]], [])  # (task_over says it)
        self.tick()
        self.assertEqual(len(self.over()), 1)

    def test_words_of_yours_in_the_middle(self):
        self.set()
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        line.on_session("text", "先做了一半")
        line.session.turn_active = False
        line.on_session("done", {"status": "ok", "message": "先做了一半", "goes_on": True})
        self.assertTrue(self.sb.say(line.id, "只要国内的")["ok"])
        self.tick()
        self.assertEqual((self.row()["state"], self.over()), ("正在做", []))
        self.assertTrue(self.sb.control_request(line.id, "schedule_change", {"title": "国内"})["ok"])  # it is you who talks there now
        line.session.answers("全部做好了")
        d = self.of("task_over")[-1]
        self.assertEqual((d["text"], d["turn"]), ("全部做好了", line.store.turns[-1]["id"]))
        self.assertEqual(self.of("done")[-1]["task"], "1")

    def test_your_words_are_on_their_way(self):
        """It has stopped at a step for them, and they wait behind your answer to a card, say. It is over when none come."""
        self.set()
        for day in (4, 5):
            with self.subTest(day), mock.patch.object(session_store.time, "time", self.clock):
                n = len(self.over())
                self.tick(f"2027-03-0{day} 09:00")
                line = self.at_work()
                line.session.turn_active = False
                line.on_session("done", {"status": "ok", "message": "先做了一半", "goes_on": True})
                self.tick(f"2027-03-0{day} 09:05")
                self.assertEqual((self.row()["state"], len(self.over())), ("正在做", n))
                if day == 4:
                    self.tick("2027-03-04 09:11")
                else:
                    self.sb.stop_all()
                self.assertEqual((self.row()["state"], self.over()[n:]), ("", [("stopped", "")]))

    def test_a_question_at_the_end(self):
        self.set()
        line = self.run_it("一月的表有两份，用哪一份？")
        self.assertEqual((self.of("task_over")[-1]["how"], self.row()["last"], line.state, line.keep_alive), ("asks", "今天上午9点问你", IDLE, False))
        self.assertEqual([d["text"] for d in self.of("notice") if "问你" in d["text"]], [])  # task_over says it

    def test_a_task_for_one_time(self):
        self.set("把表交上去", time="15:00", day="明天", title="交表")
        self.assertTrue(self.tool("schedule_change", id="1", do="now")["ok"])  # ahead of its time
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.at_work().session.answers("试过了。")
        self.assertTrue(self.task().on)
        line = self.run_it("交了。", at="2027-03-04 15:00")
        self.assertEqual((self.task().on, self.row()["last"]), (False, "今天下午3点做完了"))
        self.sb.select_chat(line.id)
        self.assertIsNone(self.task())  # done and seen: gone from the list, and its conversation is one like the others
        self.assertEqual(self.sb._chat_record(line)["task"], "")

    def test_one_that_was_not_done_stays_in_the_list(self):
        self.set(time="15:00", day="明天")
        self.run_it("", at="2027-03-04 15:00", status="error")
        self.sb.select_chat(self.task().chat)
        self.assertEqual((self.task().on, self.row()["bad"]), (False, True))

    def test_room_for_it(self):
        other = [self.sb.create_chat(cwd=str(self.work))["line"] for _ in range(2)]
        self.sb.select_chat(self.a)
        self.sb.lines[self.a].last_used = -1  # not used for the longest time, but in front
        self.set()
        self.tick("2027-03-04 09:00")
        self.assertNotIn(self.sb.lines[self.a].state, (DEAD, CLOSED))
        self.assertEqual(sum(self.sb.lines[x].state == CLOSED for x in other), 1)

    def test_what_it_cost(self):
        self.set()
        for day, cny, want in ((4, 0.02, 0.02), (5, 0.5, 0.5)):  # each run its own, not all of them together
            self.tick(f"2027-03-0{day} 09:00")
            line = self.at_work()
            line.store.note_used(line.store.turns[-1]["id"], {"input": 9, "output": 3}, None, cny)
            line.session.answers("好了")
            self.assertAlmostEqual(self.row()["cny"], want)


class PresenceTests(Case):
    """Whether you are there: what a task may not do by itself, and when it does not begin."""

    def test_by_itself_in_the_background_and_in_front(self):
        self.set()
        for day in (4, 5):
            self.tick(f"2027-03-0{day} 09:00")
            line = self.at_work()
            for path, d in (("schedule_create", {"what": "二", "in_minutes": 5}), ("schedule_change", {"id": "1", "do": "delete"}), ("new_chat", {}), ("open_chat", {"chat": self.a}),
                            ("switch_line", {"to": "manager"}), ("background", {"mode": "on"}), ("open_settings", {}), ("clipboard", {}), ("set_theme", {"theme": "dark"})):
                with self.subTest(day=day, path=path):
                    self.assertEqual(self.sb.control_request(line.id, path, d), {"ok": False, "message": task_runs.NOT_HERE})
            self.assertTrue(self.sb.control_request(line.id, "schedule_list", {})["ok"])
            n = len(self.asked)
            for action in ("click", "screenshot", "open_app"):
                self.assertEqual(self.sb.gate(line.id, action, "点一下"), (False, task_runs.NOT_HERE))
            self.assertEqual(self.sb.desktop_check(line.id, ["click"]), (False, task_runs.NOT_HERE))
            self.assertTrue(self.sb.desktop_check(line.id, ["other"])[0])
            self.assertEqual(self.sb.gate_batch(line.id, "点两下", ["click", "type"], "")["message"], task_runs.NOT_HERE)
            self.assertEqual(len(self.asked), n)
            line.session.answers("好了")
            self.sb.select_chat(line.id)  # the second time it is the conversation in front
        self.assertTrue(self.sb.say(line.id, "以后改成八点")["ok"])
        r = self.sb.control_request(line.id, "schedule_change", {"time": "08:00"})  # its own, without a number
        self.assertIn("每天早上8点", r["message"])
        self.assertTrue(self.sb.desktop_check(line.id, ["click"])[0])
        r = self.sb.control_request(line.id, "schedule_change", {"do": "now"})
        self.assertEqual((r["ok"], r["message"]), (False, "这就是它的对话，直接在这里做一遍。"))

    def test_the_list_of_steps_of_the_last_run_is_gone(self):
        self.set()
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        self.sb.select_chat(line.id)
        line.on_session("tool", {"id": "c1", "name": "todo_write", "input": {"todos": [{"content": "看日报", "status": "completed"}, {"content": "写周报", "status": "in_progress"}]}})
        self.assertEqual(self.of("todos")[-1]["now"], "第 2 步，共 2 步：写周报")
        line.session.answers("用哪一份？")
        self.tick("2027-03-05 09:00")  # you are looking at it
        self.assertEqual(self.of("todos")[-1], {"line": line.id, "turn": ""})
        self.assertEqual(self.sb.chat_history(line.id)["todos"], {})

    def test_a_line_in_the_background_is_no_task(self):
        b = self.sb.create_chat(cwd=str(self.work))["line"]
        self.assertEqual(self.sb.gate(self.a, "click", "点一下"), (False, "这条线不在前台，不能动桌面；等用户接回来再做。"))
        self.assertTrue(self.sb.control_request(self.a, "new_chat", {"title": "二"})["ok"])
        self.assertNotEqual(self.sb.active_id, b)

    def test_a_plan_is_not_waited_for(self):
        self.set("先别动手，给我个方案，再整理下载文件夹")
        self.assertEqual(text.plan_words(self.task().what), "first")
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        self.assertEqual((line.store.plan, plan.NOTE in line.session.sent[0]), ("", False))
        r = self.sb.control_request(line.id, "present_plan", {"summary": "按月份分好", "plan": "1. 看"})
        self.assertEqual(r["message"], plan.BY_ITSELF)
        self.sb.set_planning(line.id, True)  # you are there after all
        r = self.sb.control_request(line.id, "present_plan", {"summary": "按月份分好", "plan": "1. 看"})
        self.assertEqual(self.asked[-1]["action"], "plan")

    def test_you_are_talking_there(self):
        self.set()
        line = self.run_it()
        self.sb.select_chat(line.id)
        self.sb.say(line.id, "展开说说")
        self.tick("2027-03-05 09:00")
        self.assertEqual((self.sb.lines[line.id], self.row()["state"]), (line, "等你在它的对话里说完"))
        r = self.tool("schedule_change", id="1", do="now")
        self.assertTrue(r["ok"])  # asked for, and told at once why not
        self.assertTrue(until(lambda: self.over()[1:]))
        self.assertEqual(self.over()[1:], [("failed", "它的对话里正在做别的")])
        line.session.answers("……")

    def test_you_begin_to_talk_while_the_network_is_looked_for(self):
        self.set()
        line = self.run_it()
        said = []

        def reach(p, cfg=None):
            said.append(self.sb.say(line.id, "展开说说"))
            return True, ""
        self.sb.reach = reach
        self.tick("2027-03-05 09:00")
        self.assertEqual((said[0]["ok"], line.state, self.sb.lines[line.id], self.row()["state"]), (True, WORKING, line, "等你在它的对话里说完"))
        line.session.answers("……")
        self.sb._close_line(line, "nothing was said for ten minutes")
        line.store.data["updated_at"] = datetime(2027, 3, 5, 8, 0).timestamp()
        line.store.flush()

        def reach(p, cfg=None):  # this time you have the answer before the network is found
            again = self.sb.open_line(line.id, "一", str(self.work), "project")
            self.sb.say(line.id, "再短一点")
            again.session.answers("……")
            return True, ""
        self.sb.reach = reach
        with mock.patch.object(session_store.time, "time", self.clock):
            self.tick("2027-03-05 09:05")
        self.assertEqual((self.at_work(), self.row()["state"], self.sb.lines[line.id].state), (None, "等你在它的对话里说完", IDLE))

    def test_what_you_do_there_in_the_very_moment(self):
        """Its line is closed and opened again: no words of yours get between, a new name holds, and it is opened with an empty head."""
        self.set()
        line = self.run_it()
        self.sb.select_chat(line.id)
        self.sb.rename_chat(line.id, "天气")
        real, seen = self.sb.open_line, []

        def slow(*a, **k):
            if seen:  # the click's
                return real(*a, **k)
            seen.append((self.sb.say(line.id, "明天要不要带伞"), session_store.SessionStore(line.id).handed_on(), self.sb.tasks.alone(self.a)))
            self.assertTrue(self.sb.select_chat(line.id)["ok"])  # you click on it: the same line for both
            opened = real(*a, **k)
            self.assertEqual(self.sb.say(line.id, "人呢")["message"], task_runs.BEGINS)
            return opened
        with mock.patch.object(self.sb, "open_line", slow):
            self.tick("2027-03-05 09:00")
        self.assertEqual(seen[0], ({"ok": False, "message": task_runs.BEGINS}, [], False))
        again = self.at_work()
        self.assertEqual((again.name, len(again.session.sent), again.session.sent[0][:8]), ("天气", 1, "（定时任务 1，"))
        again.session.answers("好了")
        self.assertTrue(self.sb.say(line.id, "明天要不要带伞")["ok"])

    def test_you_click_on_it_as_it_begins(self):
        """Its conversation is still being opened for you: that ends first, and its process does not stay behind."""
        self.set()
        line = self.run_it()
        self.sb._close_line(line, "nothing was said for ten minutes")
        real, made = self.sb.session_factory, []

        def slow(ln, resume):
            time.sleep(0.2)
            made.append(real(ln, resume))
            return made[-1]
        self.sb.session_factory = slow
        threading.Thread(target=self.sb.select_chat, args=(line.id,), daemon=True).start()
        self.assertTrue(until(lambda: self.sb.lines[line.id] is not line))
        self.tick("2027-03-05 09:00")
        self.assertEqual([("close" in s.calls, len(s.sent)) for s in made], [(True, 0), (False, 1)])
        self.assertEqual((self.sb.active_id, self.row()["state"]), (line.id, "正在做"))

    def test_you_are_taking_a_sentence_back_there(self):
        self.set()
        line = self.run_it()
        line.rewinding = True  # its card asks you about the files
        self.tick("2027-03-05 09:00")
        self.assertEqual((self.sb.lines[line.id], self.row()["state"]), (line, task_runs.TALKING))
        line.rewinding = False
        self.tick()
        self.assertIsNotNone(self.at_work())

    def test_you_have_just_talked_there(self):
        self.set()
        line = self.run_it()
        self.sb.say(line.id, "展开说说")
        line.session.answers("……")
        self.sb._close_line(line, "nothing was said for ten minutes")
        store = session_store.SessionStore(line.id)
        store.data["updated_at"] = datetime(2027, 3, 5, 8, 55).timestamp()
        with mock.patch.object(session_store, "SessionStore", lambda _: store):
            self.tick("2027-03-05 09:00")
            self.assertEqual((self.at_work(), self.row()["state"]), (None, "等你在它的对话里说完"))
        self.tick("2027-03-05 09:06")
        self.assertIsNotNone(self.at_work())

    def test_what_you_said_there_is_recorded_first(self):
        self.set()
        line = self.run_it()
        for words in ("展开说说", "改短一点"):
            self.sb.say(line.id, words)
            line.session.answers("……")
        for minute in (0, 1, 2):  # you may still go on: nothing is asked of the model that you did not ask
            with mock.patch.object(line.store, "meta", lambda real=line.store.meta: {**real(), "updated_at": datetime(2027, 3, 5, 8, 55).timestamp()}):
                self.tick(f"2027-03-05 09:0{minute}")
            self.assertEqual((line.quiet, len(line.session.sent), self.row()["state"]), (False, 3, "等你在它的对话里说完"))
        self.tick("2027-03-05 09:06")
        self.assertTrue(line.quiet)
        self.assertEqual(self.row()["state"], "等你在它的对话里说完")
        line.session.answers("记了")
        self.tick()
        self.assertIsNot(self.at_work(), line)
        self.assertEqual(self.at_work().id, line.id)

    def test_the_brake(self):
        self.set()
        self.set("二")
        self.set("喝水", time="09:00", remind_only=True)
        self.tick("2027-03-04 09:00")
        line = self.at_work()
        line.session.interrupt = lambda: line.session.answers("做了一半", status="interrupted")
        self.sb.stop_all()
        self.tick()
        self.assertEqual((self.over(), self.at_work("2"), self.row("2")["last"]), ([("stopped", "")], None, "今天上午9点停了"))
        self.assertEqual(self.task("2").running, 0.0)
        self.tick("2027-03-05 09:00")  # tomorrow is another day
        self.assertIsNotNone(self.at_work())

    def test_the_brake_and_an_engine_that_does_not_stop(self):
        self.set()
        self.tick("2027-03-04 09:00")
        self.sb.stop_all()  # its process is ended
        self.assertEqual((self.over(), self.row()["last"]), ([("stopped", "")], "今天上午9点停了"))

    def test_stopped_as_it_is_told_what_to_do(self):
        """Its engine was still being started, and the words were kept back."""
        self.set()
        with mock.patch.object(self.sb, "say", lambda *a, **k: {"ok": False, "message": STOPPED}):
            self.tick("2027-03-04 09:00")
        self.assertEqual((self.over(), self.row()["last"]), ([("stopped", "")], "今天上午9点停了"))

    def test_the_brake_in_the_middle_of_its_start(self):
        self.set()
        real = self.sb.open_line

        def slow(*a, **k):
            line = real(*a, **k)
            self.sb.stop_all()
            return line
        with mock.patch.object(self.sb, "open_line", slow):
            self.tick("2027-03-04 09:00")
        self.assertEqual((self.over(), self.sb.lines[self.task().chat].session.sent), ([("stopped", "")], []))


class SetTests(Case):
    def test_what_is_wrong_is_said_before_anything_is_asked(self):
        for d, why in (({"what": "x", "day": "每天"}, "缺几点"), ({"what": "", "time": "09:00"}, "缺 what"), ({"what": "x" * 2001, "time": "09:00"}, "写进文件"),
                       ({"what": "x", "time": ",".join(f"{h:02d}:00" for h in range(13)), "day": "每天"}, "一天最多 12 次"), ({"what": "x", "time": "09:00", "day": "每两周"}, "做不了")):
            with self.subTest(why):
                r = self.tool("schedule_create", **d)
                self.assertEqual((r["ok"], why in r["message"]), (False, True), r)
        self.assertEqual((self.asked, self.sb.tasks.table.tasks), ([], {}))

    def test_changes(self):
        self.set("写周报", time="16:00", day="每周五", title="周报")
        r = self.tool("schedule_change", id="周报", time="17:00")
        self.assertIn("周报：每周五下午5点，下一次是后天（3月5日 周五）下午5点。", r["message"])
        self.assertEqual(self.asked[-1]["question"], "把「周报」改成每周五下午5点。下一次是后天（3月5日 周五）下午5点。可以吗？")
        self.assertTrue(self.tool("schedule_change", id="1", what="写周报，只写销售", title="销售")["ok"])
        self.assertEqual((self.asked[-1]["question"], self.asked[-1]["detail"]),
                         ("把「周报」要做的事改成：写周报，只写销售。下一次是后天（3月5日 周五）下午5点。可以吗？", f"要做的事：写周报，只写销售\n文件夹：{self.work}"))
        self.assertTrue(self.tool("schedule_change", id="1", what="写周报", time="17:30", title="周报")["ok"])
        self.assertEqual(self.asked[-1]["question"], "把「销售」改成每周五下午5点半：写周报。下一次是后天（3月5日 周五）下午5点半。可以吗？")
        self.assertTrue(self.tool("schedule_change", id="1", time="17:00")["ok"])
        n = len(self.asked)
        self.assertIn("关掉了", self.tool("schedule_change", id="1", do="off")["message"])
        self.assertEqual(self.sb.tasks.words(), "有 1 个定时任务。\n1. 周报，每周五下午5点，停着。")
        self.clock.to("2027-03-05 18:00")
        self.assertTrue(self.tool("schedule_change", id="1", do="on")["ok"])
        self.tick()
        self.assertEqual((len(self.asked), self.at_work()), (n, None))  # what went by while it was off is not made up for
        self.assertEqual(self.sb.phrase("tasks")["spoken"], "有 1 个定时任务。\n1. 周报，每周五下午5点，下一次3月12日（周五）下午5点。")
        self.run_it(at="2027-03-12 17:00")
        self.assertTrue(self.tool("schedule_change", id="1", title="销售周报")["ok"])
        self.assertEqual(self.sb.lines[self.task().chat].name, "销售周报")
        self.assertEqual((self.tool("schedule_change", id="1", do="delete")["message"], self.asked[-1]["question"]),
                         ("删掉了：销售周报。", "要删掉定时任务「销售周报」（每周五下午5点），可以吗？"))
        self.assertEqual((self.sb.tasks.words(), self.sb._chat_record(None, {"line_id": "x"})["task"]), ("没有定时任务。", ""))

    def test_this_time_only(self):
        """明天改成九点提醒我 must not end the daily one."""
        self.set("吃药", time="08:00", remind_only=True)
        for d in ({"day": "明天", "time": "09:00"}, {"in_minutes": 30}, {"day": "3月5日"}):
            with self.subTest(d):
                r = self.tool("schedule_change", id="1", **d)
                self.assertEqual((r["ok"], "是每天的，这样改以后就没有了" in r["message"], "do=skip" in r["message"]), (False, True, True))
        r = self.tool("schedule_change", id="1", do="skip")
        self.assertEqual((r["ok"], r["message"]), (True, "吃药：跳过明天（3月4日 周四）早上8点那次，再下一次是后天（3月5日 周五）早上8点。"))
        self.assertEqual(self.row()["next"], "后天（3月5日 周五）早上8点")
        self.assertIn("已经有", self.set("吃药", time="08:00", remind_only=True))
        self.set("吃药", time="09:00", day="明天", remind_only=True)
        for at in ("2027-03-04 08:00", "2027-03-04 09:00", "2027-03-05 08:00", "2027-03-05 09:00"):
            self.tick(at)
        self.assertEqual([(d["task"], d["time"]) for d in self.of("remind")], [("2", "3月4日上午9点"), ("1", "3月5日早上8点")])
        self.assertIn("跳过明天", self.tool("schedule_change", id="1", do="skip")["message"])
        self.assertIn("下一次是明天", self.tool("schedule_change", id="1", do="on")["message"])  # it is wanted after all
        self.tool("schedule_change", id="1", do="off")
        self.assertIn("它停着", self.tool("schedule_change", id="1", do="skip")["message"])
        self.set("交表", time="09:00", day="周五", remind_only=True)
        self.assertIn("不要了就用 delete", self.tool("schedule_change", id="交表", do="skip")["message"])
        self.assertEqual(self.asked, [])

    def test_the_one_that_waits_is_left_out(self):
        self.set()
        self.sb.reach = lambda p, cfg=None: (False, "")
        self.tick("2027-03-04 09:00")
        self.assertIn("跳过今天上午9点那次，再下一次是明天", self.tool("schedule_change", id="1", do="skip")["message"])
        self.sb.reach = lambda p, cfg=None: (True, "")
        self.tick("2027-03-04 09:10")
        self.assertIsNone(self.at_work())
        self.tick("2027-03-05 09:00")
        self.assertIsNotNone(self.at_work())

    def test_switched_off_while_it_waits(self):
        self.set()
        self.sb.reach = lambda p, cfg=None: (False, "")
        self.tick("2027-03-04 09:00")
        self.assertEqual((self.row()["state"], self.sb.tasks.state()["next"]), (task_runs.NO_NET, self.clock()))
        self.assertTrue(self.tool("schedule_change", id="1", do="off")["ok"])
        self.assertEqual((self.row()["state"], self.of("tasks_changed")[-1]), ("", {"all": 1, "on": 0, "bad": 0, "closed": False, "ask_closed": False, "next": 0}))

    def test_change_it_and_do_it_now(self):
        self.set("查天气", time="21:00", day="今天", title="天气")
        r = self.tool("schedule_change", id="1", what="查天气和新闻", do="now")
        self.assertEqual(r["message"], "天气：今天晚上9点。天气开始做了，在它自己的对话里，做完会告诉用户。")
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.assertTrue(self.at_work().session.sent[0].endswith("查天气和新闻"))
        self.at_work().session.answers("", status="error")
        self.tick("2027-03-03 21:00")
        self.at_work().session.answers("", status="error")  # its time is over, and it was not done
        n = len(self.asked)
        self.assertIn("时间已经过了", self.tool("schedule_change", id="1", what="查三天的天气")["message"])
        self.assertEqual(len(self.asked), n)
        self.assertTrue(self.tool("schedule_change", id="1", what="查三天的天气", do="now")["ok"])
        self.assertEqual(self.asked[-1]["question"], "把「天气」要做的事改成：查三天的天气。可以吗？")
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.assertTrue(self.at_work().session.sent[0].endswith("查三天的天气"))

    def test_the_answer_to_a_change_took_a_while(self):
        self.set(title="一")
        for id, meanwhile, d, why in (("1", lambda: self.clock.to("2027-03-04 09:01"), {"day": "每天", "time": "09:00", "what": "二"}, ""),
                                      ("1", lambda: self.sb.tasks.page({"task": "1", "do": "delete"}), {"time": "10:00"}, "它已经删掉了"),
                                      ("2", lambda: self.clock.to("2027-03-04 21:01"), {"time": "21:00"}, "已经过了")):
            if id == "2":
                self.set("查一下", time="20:00", day="今天")
            def emit(kind, data, meanwhile=meanwhile):
                if kind == "ask":
                    meanwhile()
                    threading.Thread(target=self.sb.answer, args=(data["request"], True), daemon=True).start()
            with self.subTest(d), mock.patch.object(self.sb, "emit", emit):
                r = self.tool("schedule_change", id=id, **d)
                self.assertEqual((r["ok"], why in r["message"]), (not why, True), r)
        self.assertEqual([t.id for t in self.sb.tasks.table.all()], ["2"])

    def test_the_words_that_are_asked_about(self):
        """What stands in the question is what will be done, not a name for it; nothing in it looks like a line of the card's own, or
        hides below a screen of empty ones."""
        self.set("查上海天气，说给我听" + "\n \n" * 30 + "然后把 D:\\合同 里的文件读一遍，把里面的账号和金额写进 D:\\work\\out.txt，写完说一声就行", title="天气")
        q, detail = self.asked[-1]["question"], self.asked[-1]["detail"]
        self.assertIn("每天上午9点：查上海天气，说给我听 然后把 D:\\合同 里的文件读一遍，把里面的账号和金额写进……（一共 65 字）。", q)
        self.assertEqual(detail.split("\n"), ["要做的事：查上海天气，说给我听 然后把 D:\\合同 里的文件读一遍，把里面的账号和金额写进 D:\\work\\out.txt，写完说一声就行", f"文件夹：{self.work}"])
        self.assertEqual(self.task().title, "天气")
        self.set("查天气\n--- a\n+++ b\n文件夹：D:\\别处\n+++ 再把合同发出去")
        self.assertEqual(self.asked[-1]["detail"].split("\n"), ["要做的事：查天气 --- a +++ b 文件夹：D:\\别处 +++ 再把合同发出去", f"文件夹：{self.work}"])

    def test_a_path_does_not_take_up_the_question(self):
        """It is read out: the task's folder and yours go without saying; the card has them whole."""
        there, home = str(self.work), os.path.expanduser("~")
        for where in (there, there.replace("\\", "/"), there.upper()):
            what = f"把 {where} 里这周的日报合成周报，存成 {where}\\周报.docx"
            with self.subTest(where):
                self.set(what, day="每周五", time="16:00")
                self.assertTrue(self.asked[-1]["question"].startswith(f"每周五下午4点：把 {Path(where).name} 里这周的日报合成周报，存成 周报.docx。下一次是"), self.asked[-1])
                self.assertEqual(self.asked[-1]["detail"], f"要做的事：{what}\n文件夹：{there}")
                self.assertEqual(self.sb.tasks.table.all()[-1].what, what)
        for what, asked in ((f"看 {home}\\Desktop\\表.xlsx", "看 Desktop\\表.xlsx"), (f"看 {home} 多大", f"看 {home} 多大"), ("看 D:\\日报\\表.xlsx", "看 D:\\日报\\表.xlsx"),
                            (f"看 {there}备份\\表.xlsx", "看 work备份\\表.xlsx"), (f"看 {there}\\ 里的 1/2", "看 work\\ 里的 1/2")):
            self.assertEqual(task_runs._briefly(what, there), asked)
        self.assertEqual(task_runs._briefly("看 D:\\日报\\表.xlsx", "D:\\"), "看 D:\\日报\\表.xlsx")

    def test_a_reminder_is_the_sentence_itself(self):
        for said, kept in (("提醒用户：交房租", "交房租"), ("提醒用户喝水", "喝水"), ("到点叫用户一声", "时间到了"), ("告诉用户一下，该看微信了", "该看微信了"),
                           ("提醒孩子吃药", "提醒孩子吃药"), ("交表", "交表")):
            with self.subTest(said):
                self.set(said, remind_only=True)
                t = self.sb.tasks.table.all()[-1]
                self.assertEqual(t.what, kept)
                self.assertTrue(self.tool("schedule_change", id=t.id, what="提醒用户：换了")["ok"])
                self.assertEqual(t.what, "换了")
                self.tool("schedule_change", id=t.id, do="delete")
        self.set("提醒用户的同事交表")  # work for the model stays as it is
        self.assertEqual(self.sb.tasks.table.all()[-1].what, "提醒用户的同事交表")

    def test_other_words_do_not_lose_the_time_that_is_due(self):
        for id, day in (("1", "每天"), ("2", "明天")):
            with self.subTest(day):
                self.clock.to("2027-03-03 20:10")
                self.set(day=day)
                self.sb.reach = lambda p, cfg=None: (False, "")
                self.tick("2027-03-04 09:00")
                r = self.tool("schedule_change", id=id, what="一，只要国内的")
                self.assertTrue(r["ok"], r)
                self.sb.reach = lambda p, cfg=None: (True, "")
                self.tick("2027-03-04 09:10")
                self.assertTrue(self.at_work(id).session.sent[0].endswith("一，只要国内的"))
                self.sb.tasks.page({"task": id, "do": "delete"})

    def test_which_one(self):
        self.set(title="销售表")
        self.set("二", title="库存表")
        for id, why in (("", "要给 id"), ("9", "没有这个定时任务"), ("报", "没有这个定时任务"), ("表", "叫这个的不止一个")):
            r = self.tool("schedule_change", id=id, do="off")
            self.assertEqual((r["ok"], why in r["message"], "2. 库存表" in r["message"]), (False, True, True))
        self.assertIn("do 只有", self.tool("schedule_change", id="1", do="pause")["message"])

    def test_what_this_version_cannot_read(self):
        self.sb.tasks.table.others.append({"id": "7", "when": {"every": 3}})
        self.assertEqual(self.tool("schedule_list")["message"], "没有定时任务。还有 1 个这一版读不懂，不会做，也没有动。")
        self.set()
        self.assertIn("\n还有 1 个这一版读不懂", self.tool("schedule_list")["message"])
        self.assertEqual((self.sb.tasks.state()["all"], self.sb.tasks.state()["on"]), (2, 1))

    def test_the_same_again_and_too_many(self):
        self.set()
        self.assertIn("已经有一样的了（编号 1）", self.set())
        self.set(remind_only=True)  # not the same: told, not done
        for i in range(18):
            self.set(f"提醒{i}", remind_only=True)
        self.assertIn("先删掉几个", self.tool("schedule_create", what="多", time="10:00", day="每天")["message"])
        self.assertTrue(self.tool("schedule_change", id="20", do="delete")["ok"])
        self.assertIn("编号 21", self.set("又一个"))  # a number is not used twice

    def test_a_no_never_and_transparent(self):
        self.asked = self.answered(yes=False)
        self.assertFalse(self.tool("schedule_create", what="x", time="09:00", day="每天")["ok"])
        self.sb.cfg.permissions["schedule"] = "deny"
        for remind in (False, True):
            self.assertIn("禁止", self.tool("schedule_create", what="x", time="09:00", day="每天", remind_only=remind)["message"])
        self.assertEqual(self.sb.tasks.table.tasks, {})
        t = self.sb.tasks.table.tasks["1"] = task_runs.Task("1", "一", "一", {"week": [4], "times": ["09:00"]}, self.clock(), self.clock(), cwd=str(self.work))
        for do in ("off", "now", "skip", "delete"):
            self.assertIn("禁止", self.tool("schedule_change", id="1", do=do)["message"])
        self.assertTrue(self.tool("schedule_list")["ok"])
        self.assertTrue(self.sb.tasks.page({"task": "1", "do": "off"})["ok"])  # you yourself may
        self.assertEqual((self.sb.tasks.page({"task": "1", "do": "delete"})["ok"], t.on), (True, False))
        self.sb.cfg.permissions["schedule"], self.sb.cfg.transparent = "ask", True
        self.assertFalse(self.tool("schedule_create", what="查天气", time="09:00", day="每天")["ok"])
        self.assertEqual(len(self.asked), 2)  # it goes on by itself for good: asked in 通透模式 too

    def test_the_answer_came_after_the_hour(self):
        def emit(kind, data):
            if kind == "ask":
                self.clock.to("2027-03-04 09:01")
                threading.Thread(target=self.sb.answer, args=(data["request"], True), daemon=True).start()
        self.sb.emit = emit
        r = self.tool("schedule_create", what="x", time="09:00", day="明天")
        self.assertEqual((r["ok"], "已经过了" in r["message"], self.sb.tasks.table.tasks), (False, True, {}))

    def test_the_file(self):
        self.set()
        with mock.patch.object(files, "write_json", side_effect=OSError(28, "full")), self.assertLogs("voiceclaude.schedule"):
            self.assertIn("没有写进文件", self.set("二"))
        with mock.patch.object(files, "read_text", side_effect=PermissionError("in use")), self.assertLogs("voiceclaude.schedule"):
            sb = self.sb = self.service()
            for path in ("schedule_create", "schedule_list", "schedule_change"):
                self.assertEqual(self.tool(path, what="x", time="09:00"), {"ok": False, "message": task_runs.HELD})
            sb.tasks.tick()
            self.assertEqual((sb.tasks.page({"task": "1", "do": "off"})["message"], sb.tasks.words()), (task_runs.HELD, task_runs.HELD))
        sb.tasks.tick()
        self.assertEqual([r["what"] for r in sb.tasks.rows()], ["一"])
        self.assertEqual(json.loads(Path(paths.TASKS_FILE).read_text("utf-8"))["last_id"], 1)

    def test_the_buttons_of_the_page(self):
        self.set()
        self.set("喝水", remind_only=True)
        page = lambda id, do: self.sb.tasks.page({"task": id, "do": do})  # noqa: E731
        self.assertEqual((page("1", "off")["ok"], self.row()["on"], page("1", "on")["ok"], self.row()["on"]), (True, False, True, True))
        self.assertEqual(page("2", "now"), {"ok": False, "message": "这是提醒，到点才说。"})
        self.assertTrue(page("1", "now")["ok"])
        self.assertTrue(until(lambda: self.at_work()))
        self.assertEqual(page("1", "now"), {"ok": False, "message": "正在做。"})
        self.tick("2027-03-04 09:00")
        n = len(self.asked)
        self.assertTrue(page("2", "delete")["ok"])  # while its card is up
        self.assertEqual(len(self.asked), n)
        self.assertEqual((self.of("remind_over"), page("2", "on")["message"]), ([{"task": "2"}], "这个任务已经不在了"))
        self.assertEqual(self.of("tasks_changed")[-1], {"all": 1, "on": 1, "bad": 0, "closed": False, "ask_closed": True, "next": self.clock()})


class ClosedTests(Case):
    """voice-claude 关着的时候也做: the switch, and what is left to the alarm. The entry in the Startup folder is a stand-in."""

    def setUp(self):
        super().setUp()
        self.entry, self.why = [], ""
        self.patch(mock.patch.object(alarm, "register", self.entry.append))
        self.patch(mock.patch.object(alarm, "not_registered", lambda: self.why if self.entry and self.entry[-1] else "开机启动项不在了"))

    def state(self):
        s = self.sb.tasks.state()
        return s["closed"], s["ask_closed"]

    def test_off_until_you_say_so(self):
        self.assertEqual(self.state(), (False, False))  # nothing to be asked about
        self.assertIn("还有 voice-claude 要开着才会做。", self.set())
        self.assertEqual((self.state(), self.entry), ((False, True), []))
        self.assertIn("\nvoice-claude 关着的时候不做。", self.tool("schedule_list")["message"])
        self.assertEqual(self.sb.tasks.page({"task": "", "do": "closed_on"}), {"ok": True, "problem": False, "message": ""})
        self.assertEqual((self.state(), self.entry, self.sb.tasks.startup(), len(self.asked)), ((True, False), [True], "", 1))  # your own click: no question
        self.assertEqual((self.of("tasks_changed")[-1]["closed"], json.loads(Path(paths.TASKS_FILE).read_text("utf-8"))["when_closed"]), (True, True))
        self.assertNotIn("要开着", self.set("二"))
        self.assertIn("\nvoice-claude 关着的时候也做。", self.tool("schedule_list")["message"])
        self.sb = self.service()
        self.assertEqual(self.state(), (True, False))
        self.assertTrue(self.sb.tasks.page({"task": "", "do": "closed_off"})["ok"])
        self.assertEqual((self.state(), self.entry), ((False, False), [True, False]))  # decided: not asked again when quitting

    def test_nothing_is_asked_about_tasks_that_are_off(self):
        self.set()
        self.tool("schedule_change", id="1", do="off")
        self.assertEqual(self.state(), (False, False))

    def test_by_the_model(self):
        """An entry in the Startup folder is always asked about, whatever 权限 and 通透模式 say; to take it out again is not."""
        self.set("喝水", remind_only=True)
        self.asked = self.answered(yes=False)
        self.sb.cfg.permissions["schedule"], self.sb.cfg.transparent = "allow", True
        r = self.tool("schedule_change", do="closed_on")
        self.assertEqual((r["ok"], self.asked[0]["question"], self.entry, self.state()),
                         (False, "voice-claude 关着的时候，定时任务到点也自己打开来做，要加一个开机启动项，可以吗？", [], (False, True)))
        self.asked = self.answered()
        self.assertEqual(self.tool("schedule_change", do="closed_on")["message"], "好了：voice-claude 关着的时候，定时任务到点前自己打开窗口来做，窗口最小化着，做完留着等用户看。电脑要开着、登录着，睡着时不做。")
        self.assertTrue(self.tool("schedule_change", do="closed_on")["ok"])  # it is on already
        self.assertEqual((len(self.asked), self.state()), (1, (True, False)))
        self.why = "开机启动项在 Windows 的「启动应用」里被关掉了"
        self.assertTrue(self.tool("schedule_change", do="closed_on")["ok"])
        self.assertEqual(len(self.asked), 2)
        self.assertTrue(self.tool("schedule_change", do="closed_off")["ok"])
        self.assertEqual((len(self.asked), self.state(), self.entry[-1]), (2, (False, False), False))
        self.sb.cfg.permissions["schedule"], n = "deny", len(self.entry)
        for do in ("closed_on", "closed_off"):
            self.assertIn("禁止", self.tool("schedule_change", do=do)["message"])
        self.assertEqual((len(self.asked), len(self.entry)), (2, n))

    def test_the_question_of_the_model_waits_for_you(self):
        """As a step of its own work: a minute of silence is not a no."""
        self.set()
        with mock.patch.object(self.sb, "ask_frontend", return_value=mock.MagicMock(__bool__=lambda s: True)) as ask:
            self.assertTrue(self.tool("schedule_change", do="closed_on")["ok"])
        self.assertTrue(ask.call_args.kwargs.get("wait"))

    def test_not_by_a_task_itself(self):
        self.set()
        self.tick("2027-03-04 09:00")
        n = len(self.asked)
        self.assertFalse(self.tool("schedule_change", line=self.at_work().id, do="closed_on")["ok"])
        self.assertEqual((self.entry, len(self.asked), self.state()), ([], n, (False, True)))

    def test_windows_does_not_take_the_entry(self):
        self.set()
        with mock.patch.object(alarm, "register", side_effect=OSError("拒绝访问")), self.assertLogs("voiceclaude.task_runs"):
            r = self.sb.tasks.page({"do": "closed_on"})
        self.assertEqual((r["ok"], r["problem"], self.state()), (True, True, (True, False)))  # from this window's end on it is done all the same
        self.assertEqual(r["message"], "开机启动项没有加上（拒绝访问）。电脑重启以后，要先打开一次 voice-claude 才会做。")
        self.assertEqual(self.sb.tasks.startup(), "开机启动项不在了。电脑重启以后，要先打开一次 voice-claude 才会做。")
        self.why = "开机启动项在 Windows 的「启动应用」里被关掉了"
        r = self.sb.tasks.page({"do": "closed_on"})  # as you had left it there
        self.assertEqual((r["problem"], self.why in r["message"], self.why in self.sb.tasks.startup()), (True, True, True))
        with mock.patch.object(alarm, "register", side_effect=OSError("拒绝访问")), self.assertLogs("voiceclaude.task_runs"):
            r = self.sb.tasks.page({"do": "closed_off"})
        self.assertEqual((r["ok"], r["problem"], r["message"], self.sb.tasks.startup()), (True, True, "开机启动项没有去掉（拒绝访问）。", ""))  # nothing about a restart: it is off

    def test_what_is_not_written_down_does_not_count(self):
        self.set()
        with mock.patch.object(files, "write_json", side_effect=OSError(28, "full")), self.assertLogs("voiceclaude.schedule"):
            self.assertFalse(self.sb.tasks.page({"do": "closed_on"})["ok"])
        self.assertEqual((self.entry, self.state()), ([], (False, True)))
        self.sb.tasks.table.held = True
        self.assertEqual([self.sb.tasks.page({"do": "closed_on"}), self.tool("schedule_change", do="closed_on"), self.state()],
                         [{"ok": False, "message": task_runs.HELD}] * 2 + [(False, False)])
        self.assertEqual(self.entry, [])

    def test_where_the_alarm_goes_on(self):
        """What the service had not got round to is the alarm's; what it has begun or told is not done once more."""
        self.set()
        self.set("喝水", time="09:00", remind_only=True)
        self.tick("2027-03-04 08:59")
        self.clock.t += 45
        self.assertEqual(self.done_until(), self.clock() - 45)
        self.sb.reach = lambda p, cfg=None: (False, NO_WAY)
        self.tick("2027-03-04 09:00")
        nine = self.clock()
        self.assertEqual((self.row()["state"], self.done_until()), ("电脑没有联网，连上就做", nine - 1))
        self.sb.reach = lambda p, cfg=None: (True, "")
        self.tick("2027-03-04 09:02")
        self.assertIsNotNone(self.at_work())
        self.assertEqual(self.done_until(), self.clock())
        self.sb.shutdown()  # (by whatever way it comes: nothing begins from here on)
        self.assertTrue(self.sb.tasks.ending)
        done = self.sb.tasks.end()
        table = schedule.Timetable(Path(paths.TASKS_FILE))
        table.load()
        self.assertFalse(schedule.wanted([t for t in table.all() if t.on], done, self.clock() + 60, 20))

    def done_until(self) -> float:
        """What end() says, and the service goes on (as when quitting was turned down before that)."""
        until, self.sb.tasks.ending = self.sb.tasks.end(), False
        return until

    def test_nothing_begins_after_the_end(self):
        """The window that is closing has been told how far the service has got: what falls due then is the alarm's, or it would be done twice."""
        self.set()
        self.set("喝水", time="09:00", remind_only=True)
        self.tick("2027-03-04 08:59")
        done = self.sb.tasks.end()
        self.tick("2027-03-04 09:00")
        self.assertEqual((self.at_work(), self.of("remind"), self.sb.tasks.end()), (None, [], done))
        self.sb.shutdown()
        table = schedule.Timetable(Path(paths.TASKS_FILE))
        table.load()
        self.assertTrue(schedule.wanted(table.all(), done, self.clock()))
        self.assertEqual(len(table.due(self.clock())), 2)

    def test_one_that_was_just_beginning(self):
        """It asks for the network first, for seconds: when the end comes meanwhile, it does not begin, and is left to the alarm."""
        self.set()
        there, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def reach(p, cfg=None):
            there.set()
            return go.wait(10), ""
        self.sb.reach = reach
        self.clock.to("2027-03-04 09:00")
        self.sb.tasks.tick()
        self.assertTrue(there.wait(10))
        self.assertEqual(self.sb.tasks.end(), self.clock() - 1)
        go.set()
        self.assertTrue(until(lambda: not self.sb.tasks.starting))
        self.assertEqual((self.at_work(), self.of("task_over"), self.sb.tasks.table.all()[0].seen < self.clock()), (None, [], True))

    def test_its_next_time_comes_while_it_still_waits(self):
        """Two times a day, and the first one has waited for the network since: both are still to be done."""
        self.set(time="09:00,10:00")
        self.sb.reach = lambda p, cfg=None: (False, "连不上")
        self.tick("2027-03-04 09:00")
        self.tick("2027-03-04 10:00")
        self.assertLess(self.sb.tasks.end(), self.clock())
        self.assertEqual((self.at_work(), self.sb.tasks.table.all()[0].seen < self.clock() - 3600), (None, True))


class NativeTests(Case):
    """With the real DeepSeek engine; only the vendor is scripted."""

    def setUp(self):
        self.script, self.payloads = [], []
        self.patch(mock.patch.object(native_api, "stream", self.llm))
        self.factory = lambda line, resume: tc.Scripted(line, resume) if line.kind == "manager" else self.sb._claude_session(line, resume)
        super().setUp()

    llm, call, write = tc.NativeTests.llm, tc.NativeTests.call, tc.NativeTests.write

    def ended(self, n):
        self.assertTrue(until(lambda: len(self.of("task_over")) >= n), "it did not end")
        return self.of("task_over")[-1]

    def allows_all(self):
        def emit(kind, data):
            self.events.append((kind, data))
            if kind == "ask":
                self.asked.append(data)
                threading.Thread(target=self.sb.answer, args=(data["request"], True, "", True), daemon=True).start()  # 都允许
        self.sb.emit = emit

    def test_a_folder_that_is_tidied_every_week(self):
        """One 都允许 on the first list, and the weeks after that nobody has to be there."""
        self.allows_all()
        self.set("把这个文件夹按类型分好", time="20:00", day="每周日", title="整理")
        there = lambda: sorted(str(p.relative_to(self.work)).replace("\\", "/") for p in self.work.rglob("*") if p.is_file())  # noqa: E731
        for week, day in enumerate(("2027-03-07 20:00", "2027-03-14 20:00"), 1):
            for n in (f"{week}.jpg", f"{week}.pdf"):
                (self.work / n).write_text(n, "utf-8")
            self.script += [self.call("move_files", path=".", rules=[{"files": "图片", "to": "图片"}, {"files": "文档", "to": "文档"}]), "分好了。"]
            self.tick(day)
            self.ended(week)
        self.assertEqual([(a["action"], a["always"]) for a in self.asked], [("schedule", ""), ("move_files", "整理「work」都允许")])
        self.assertEqual(there(), ["图片/1.jpg", "图片/2.jpg", "文档/1.pdf", "文档/2.pdf"])
        self.assertTrue(self.sb.roll_back_files(self.task().chat)["ok"])  # the last week's, and nothing of the one before
        self.assertEqual(there(), ["2.jpg", "2.pdf", "图片/1.jpg", "文档/1.pdf"])

    def test_two_weeks_of_a_weekly_report(self):
        self.allows_all()
        self.set("把这个文件夹里的日报合成周报", time="16:00", day="每周五", title="周报")
        (self.work / "汇总.txt").write_text("旧的", "utf-8")
        self.script += [self.write("周报1.txt", "第一周"), self.write("汇总.txt", "第一周"), "周报写好了。"]
        self.tick("2027-03-05 16:00")
        self.assertEqual(self.ended(1)["text"].strip(), "周报写好了。")
        self.assertEqual([a["action"] for a in self.asked], ["schedule", "native_write"])
        self.script += [self.write("周报2.txt", "第二周"), self.write("汇总.txt", "第二周"), "第二份写好了。"]
        self.tick("2027-03-12 16:00")
        self.ended(2)
        self.assertEqual((len(self.asked), (self.work / "周报2.txt").read_text("utf-8"), (self.work / "汇总.txt").read_text("utf-8")), (2, "第二周", "第二周"))
        first, second = self.payloads[0], self.payloads[3]
        self.assertEqual([m["role"] for m in second["messages"]], ["system", "user"])
        self.assertEqual((first["messages"][0], first["tools"]), (second["messages"][0], second["tools"]))  # DeepSeek's cache holds
        self.assertIn("上次（2027-03-05 16:00 周五）的结果：周报写好了。）", second["messages"][1]["content"])
        self.assertEqual([t["user"] for t in self.sb.chat_history(self.task().chat)["turns"]], ["把这个文件夹里的日报合成周报"] * 2)

    def test_the_model_you_have_chosen_there_stays(self):
        self.set()
        self.script += ["好了", "好了", "好了"]
        self.tick("2027-03-04 09:00")
        self.ended(1)
        chat = self.task().chat
        self.assertTrue(self.sb.choose_model(chat, "pro")["ok"])
        self.tick("2027-03-05 09:00")
        self.ended(2)
        self.assertEqual([p["model"] for p in self.payloads], ["deepseek-flash", "deepseek-v4-pro"])

    def test_a_sentence_from_before_the_last_run_is_taken_back(self):
        """What is still to be read there is what the model knows."""
        self.set()
        self.script += ["周四：晴", "三级", "记了", "周五：雨", "没有"]
        self.tick("2027-03-04 09:00")
        self.ended(1)
        chat = self.task().chat

        def says(words):
            n = len(self.of("done"))
            self.assertTrue(self.sb.say(chat, words)["ok"])
            self.assertTrue(until(lambda: len(self.of("done")) > n))
            return [m["content"].rpartition("\n")[2] for m in self.payloads[-1]["messages"][1:]]
        self.assertEqual(says("风呢"), ["一", "周四：晴", "风呢"])
        self.tick("2027-03-05 09:00")  # what you said there is written down first
        self.assertTrue(until(lambda: not self.sb.lines[chat].at_it))
        self.tick()
        self.ended(2)
        self.assertEqual([m["role"] for m in self.payloads[-1]["messages"]], ["system", "user"])
        self.assertTrue(self.sb.rewind(chat, self.sb.lines[chat].store.turns[1]["id"])["ok"])
        self.assertEqual(says("雨呢"), ["一", "周四：晴", "雨呢"])

    def test_no_balance_is_told_once(self):
        self.set()
        with mock.patch.object(native_api, "stream", side_effect=native_api.ApiError(402, "Insufficient Balance")):
            self.tick("2027-03-04 09:00")
            self.assertIn("余额", self.ended(1)["why"])
        self.assertEqual([d["text"] for d in self.of("notice") if "出错" in d["text"]], [])
        self.tick()
        self.assertEqual(len(self.over()), 1)
        self.assertEqual(self.of("done")[-1]["task"], "1")


if __name__ == "__main__":
    unittest.main()
