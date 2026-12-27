from __future__ import annotations

import json
import os
import re
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_conversations import Case as Conv, until
from tests import test_engine_native as ten
from tests.test_engine_native import call, says, tools
from tests.test_tool_gate import hook
from tests import test_tool_gate as ttg
from tests.test_engine_codex import wait_for
from tests import test_engine_codex as tcx
from tests import test_workbench as twb
from voiceclaude import native_tools, ok_use_mcp, plan, session_store, text
from voiceclaude.claude import LOOK_ID
from voiceclaude.line import Line
from voiceclaude.switchboard import MANAGER, Answer


class ServiceTests(Conv):
    def setUp(self):
        super().setUp()
        self.sb.ask_timeout, self.sb.patience = 0.3, None
        self.addCleanup(lambda: self.sb._cancel_pending(None))
        self.a = self.sb.create_chat(title="论文", cwd=str(self.work))["line"]
        self.line = self.sb.lines[self.a]

    def ask(self, fn, *args, **kw):
        had, out = len(self.of("ask")), []
        t = threading.Thread(target=lambda: out.append(fn(*args, **kw)), daemon=True)
        t.start()
        self.assertTrue(until(lambda: len(self.of("ask")) > had, 5), "nothing was asked")

        def result():
            t.join(5)
            self.assertTrue(out, "still waiting")
            return out[0]
        return self.of("ask")[had], result

    def plan_card(self, words, yes=True, **more):
        card, result = self.ask(self.sb.control_request, self.a, "present_plan", {"summary": "把 214 个文件按月份分好。", "plan": "1. 看\n2. 移动"})
        self.assertEqual((card["action"], card["kind"], card["question"], card["detail"], card["options"], card["seconds"]),
                         ("plan", "question", "把 214 个文件按月份分好。这样做吗？", "1. 看\n2. 移动", [], 0))
        self.sb.answer(card["request"], yes, words, **more)
        return result()["message"]

    def test_words_turn_it_on_and_off(self):
        say = self.sb.say
        say(self.a, "整理一下桌面，先别动手，给我个方案")
        self.assertEqual(self.line.store.plan, "on")
        self.assertTrue(self.line.session.sent[-1].startswith(plan.NOTE + "\n整理一下桌面"))
        self.line.session.answers("我看看。")
        say(self.a, "图片也算上")
        self.assertEqual(self.line.session.sent[-1], plan.NOTE + "\n图片也算上")
        self.line.session.answers("好。")
        say(self.a, "直接做吧")
        self.assertEqual((self.line.store.plan, self.line.session.sent[-1]), ("", plan.OVER + "\n直接做吧"))
        self.line.session.answers("好。")
        say(self.a, "就这么做")
        self.assertEqual(self.line.session.sent[-1], "就这么做")  # nothing was on: nothing is added

    def test_the_words_that_could_not_go_out_change_nothing(self):
        self.sb.set_planning(self.a, True)
        with mock.patch.object(self.line, "say", side_effect=RuntimeError("正在重启")):
            self.assertFalse(self.sb.say(self.a, "直接做吧")["ok"])
        self.assertEqual((self.line.store.plan, self.line.pending_note), ("on", ""))
        self.sb.set_planning(self.a, False)
        self.line.pending_note = ""
        with mock.patch.object(self.line, "say", side_effect=RuntimeError("正在重启")):
            self.sb.say(self.a, "先别动手，给我个方案")
        self.assertEqual(self.line.store.plan, "")

    def test_the_answers_to_a_plan(self):
        for words, state, note in (("就这么做", "", "照方案做"), ("方案没问题，谢谢", "", "照方案做"), ("就这么做，但是第三步不要", "", "用户说的改动算数"),
                                   ("第三步不要", "on", "还没有同意"), ("可以，第三步不要", "on", "还没有同意"), ("第三步会不会删原文件？", "on", "问的先回答"),
                                   ("不行", "on", "还没有同意"), ("算了", "dropped", "到此为止"), ("停", "dropped", "到此为止"),
                                   ("算了，帮我写个通知吧", "on", "要改东西，还是先交方案")):
            self.sb.set_planning(self.a, True)
            m = self.plan_card(words)
            self.assertEqual((self.line.store.plan, m.split("\n")[0]), (state, f"用户说：「{words}」"), words)
            self.assertIn(note, m.split("\n")[1])
        self.assertIn("没有回答", self.plan_card("", yes=False))
        self.assertEqual(self.line.store.plan, "on")

    def test_the_same_plan_once_more(self):
        self.assertFalse(self.sb.control_request(self.a, "present_plan", {"summary": "分好"})["ok"])  # there is none yet
        self.plan_card("第三步会不会删原文件？")
        card, result = self.ask(self.sb.control_request, self.a, "present_plan", {"summary": "分好" * 100})
        self.assertEqual((card["detail"], len(card["question"])), ("1. 看\n2. 移动", 120 + len("。这样做吗？")))
        self.sb.answer(card["request"], True, "就这么做")
        self.assertIn("照方案做", result()["message"])

    def test_a_plan_nobody_asked_for(self):
        self.sb.say(self.a, "把下载文件夹分好")
        self.assertIn("照用户接着说的做", self.plan_card("算了，帮我写个通知吧"))
        self.assertEqual(self.line.store.plan, "")  # it was never held back
        self.sb.cfg.transparent = True
        self.assertEqual(self.sb.control_request(self.a, "present_plan", {"summary": "s", "plan": "p"}), {"ok": True, "message": plan.UNATTENDED})
        self.sb.set_planning(self.a, True)
        self.assertIn("照方案做", self.plan_card("就这么做"))  # asked for: shown in 通透模式 too

    def test_jobs_go_on_and_can_be_stopped(self):
        job = mock.Mock(id="j1", line=self.a, state="running", note="转换视频", command="x")
        self.sb.jobs = mock.Mock(running=lambda: [job], get=lambda jid: job, list=lambda: [job])
        self.assertEqual(self.sb.set_planning(self.a, True), {"ok": True, "message": "后台还有 1 个任务在跑：转换视频。"})
        self.sb.set_planning(self.a, False)
        self.sb.say(self.a, "先别动手！")
        self.assertIn("转换视频", self.line.session.sent[-1])
        self.assertTrue(self.line.session.sent[-1].endswith(plan.NOTE + "\n先别动手！"))
        card, result = self.ask(self.sb.control_request, self.a, "job_cancel", {"id": "j1"})
        self.sb.answer(card["request"], True)
        self.assertTrue(result()["ok"])
        self.sb.jobs.cancel.assert_called_once_with("j1")

    def test_a_plan_nobody_asked_for_and_nobody_answered(self):
        self.sb.say(self.a, "把下载文件夹分好")
        card, result = self.ask(self.sb.control_request, self.a, "present_plan", {"summary": "s", "plan": "p"})
        self.assertEqual(self.line.store.plan, "on")
        self.sb.interrupt(self.a)
        self.assertIn("没有回答", result()["message"])
        self.assertEqual(self.line.store.plan, "dropped")  # not done after all behind the user's back
        self.line.session.answers("……", status="interrupted")
        self.sb.say(self.a, "帮我写个通知")
        self.assertEqual(self.line.store.plan, "")  # and what comes next needs no plan

    def test_the_button_back_and_forth(self):
        self.line.pending_note = "（改回了 a.txt。）"
        for on in (True, False, True, False, True):
            self.sb.set_planning(self.a, on)
        self.sb.say(self.a, "看看")
        self.assertEqual(self.line.session.sent[-1], "（改回了 a.txt。）\n" + plan.NOTE + "\n看看")

    def test_that_it_is_over_is_told_whatever_comes_between(self):
        self.sb.set_planning(self.a, True)
        self.sb.say(self.a, "看看")
        self.line.session.answers("好。")
        self.sb.set_planning(self.a, False)
        with mock.patch.object(self.line.session, "send", side_effect=RuntimeError("正在重启")):
            self.assertFalse(self.sb.say(self.a, "整理一下")["ok"])
        self.sb.say(self.a, "整理一下")
        self.assertEqual(self.line.session.sent[-1], plan.OVER + "\n整理一下")
        self.line.session.answers("好。")
        self.sb.say(self.a, "谢谢")
        self.assertEqual(self.line.session.sent[-1], "谢谢")  # once

    def test_taken_back_with_the_words_that_switched_it(self):
        def say(words):
            turn = self.sb.say(self.a, words)["turn"]
            self.line.session.answers("好。")
            return turn
        store, before = self.line.store, lambda turn: self.sb._plan_before(self.line, turn)
        one, two = say("看看"), say("先别动手，给我个方案")
        self.assertEqual((store.plan, before(two), before(one)), ("on", "", None))
        three, four = say("图片也算上"), say("就这么做")
        self.assertEqual((store.plan, before(four), before(three)), ("", "on", None))
        self.sb.set_planning(self.a, True)
        self.assertIsNone(before(four))  # it is on again already
        self.assertIsNone(before("gone"))

    def test_a_claude_code_that_is_too_old(self):
        self.line.session.hooks_unsupported = True
        self.assertEqual(self.sb.set_planning(self.a, True), {"ok": False, "message": plan.TOO_OLD})
        self.assertEqual(self.line.store.plan, "")

    def test_a_plan_that_is_no_plan(self):
        for summary, text_ in (("", "p"), ("s", " "), ("s", "p" * (plan.MOST + 1))):
            self.assertFalse(self.sb.control_request(self.a, "present_plan", {"summary": summary, "plan": text_})["ok"])
        self.assertEqual((self.of("ask"), self.line.store.plan), ([], ""))

    def test_only_looking_whatever_was_allowed(self):
        self.sb.set_planning(self.a, True)
        for path, data in (("write_document", {"path": "a.docx", "content": "x"}), ("run_in_background", {"command": "echo x"}), ("update", {}),
                           ("board_clear", {}), ("rollback_diffs", {}), ("persona_delete", {"name": "x"}), ("no_such_tool", {})):
            self.assertEqual(self.sb.control_request(self.a, path, data), {"ok": False, "message": plan.REFUSED}, path)
        self.assertFalse((self.work / "a.docx").exists())
        self.assertNotIn(plan.REFUSED, json.dumps(self.sb.control_request(self.a, "get_permissions", {}), ensure_ascii=False))
        self.sb.cfg.transparent = True
        self.sb.cfg.permissions.update(codex_shell="allow", native_write="allow", click="allow")
        self.assertEqual(self.sb.gate(self.a, "codex_shell", "q", "dir"), (False, plan.REFUSED))
        self.assertEqual(self.sb.control_request(self.a, "ask", {"action": "click", "question": "q"})["message"], plan.REFUSED)
        self.assertEqual(self.sb.control_request(self.a, "ask", {"action": "batch", "question": "q", "actions": ["click"]})["message"], plan.REFUSED)
        self.assertEqual(self.sb.desktop_check(self.a, ["screenshot"]), (True, ""))
        self.assertEqual(self.sb.desktop_check(self.a, ["click", "screenshot"]), (False, plan.REFUSED))
        self.assertEqual(self.sb.desktop_check(self.a, ["other"]), (False, plan.REFUSED))
        self.assertEqual(self.of("ask"), [])
        self.sb.set_planning(self.a, False)
        b = self.sb.create_chat()["line"]
        self.assertEqual(self.sb.desktop_check(self.a, ["other"]), (True, ""))  # behind: as before
        self.assertFalse(self.sb.desktop_check(self.a, ["click"])[0])
        self.assertTrue(b)

    def test_a_step_that_waits_is_refused_when_it_is_switched_on_and_a_question_stays(self):
        self.sb.cfg.permissions["background_job"] = "ask"
        card, result = self.ask(self.sb.gate, self.a, "background_job", "跑一下？")
        self.sb.set_planning(self.a, True)
        ok, why = result()
        self.assertFalse(ok)
        self.assertIn("先出方案", why)
        self.assertTrue(until(lambda: any(d["request"] == card["request"] for d in self.of("ask_closed"))))
        self.sb.set_planning(self.a, False)
        card, result = self.ask(self.sb.ask_user, self.a, "按年份还是按月份？", ["年份", "月份"])
        self.sb.set_planning(self.a, True)
        self.sb.answer(card["request"], True, "月份", picked=[1])
        self.assertIn("月份", result()["message"])

    def test_said_to_a_step_it_switches_it_on(self):
        card, result = self.ask(self.sb.gate, self.a, "background_job", "跑一下？")
        self.sb.answer(card["request"], False, "先别动手，给我个方案")
        self.assertIn("用户说：「先别动手，给我个方案」", result()[1])
        self.assertEqual(self.line.store.plan, "on")

    def test_dropped_holds_until_the_next_words(self):
        self.plan_card("算了")
        self.assertFalse(self.sb._chat_record(self.line)["planning"])
        self.assertFalse(self.sb.control_request(self.a, "run_in_background", {"command": "echo x"})["ok"])
        self.sb.say(self.a, "帮我写个通知")
        self.assertEqual((self.line.store.plan, self.line.session.sent[-1]), ("", "帮我写个通知"))  # it had not been told of any holding back
        self.plan_card("算了")
        self.sb.set_planning(self.a, True)
        self.assertEqual(self.line.store.plan, "on")

    def test_it_outlives_the_line_and_a_stop(self):
        self.sb.set_planning(self.a, True)
        self.assertTrue(self.sb._chat_record(self.line)["planning"])
        self.sb.interrupt(self.a)
        self.sb.stop_all()
        self.assertEqual(self.line.store.plan, "on")
        self.assertEqual(session_store.SessionStore(self.a, path=self.line.store.path).plan, "on")
        self.assertFalse(self.sb.create_chat()["chat"]["planning"])

    def test_words_that_wait_come_before_the_plan(self):
        self.sb.say(self.a, "看看", "turn1")
        self.sb.words_wait(self.a, "turn1")
        r = self.sb.control_request(self.a, "present_plan", {"summary": "s", "plan": "p"})
        self.assertIn("还没有听到", r["message"])
        self.assertEqual(self.of("ask"), [])

    def test_a_codex_turn_is_ended_for_a_new_one(self):
        self.line.engine = "codex"
        self.sb.say(self.a, "看看", "turn1")
        self.sb.set_planning(self.a, True)
        self.assertEqual(self.line.session.calls[-1], "interrupt")
        self.line.session.answers("……", status="interrupted")
        done = self.of("done")[-1]
        self.assertEqual((done["status"], done.get("goes_on")), ("ok", True))
        self.sb.say(self.a, "（接着做）", "turn2")
        m = self.plan_card("就这么做")
        self.assertIn("下一轮", m)
        self.line.session.answers("好。")
        self.assertTrue(self.of("done")[-1].get("goes_on"))
        self.sb.say(self.a, "看看", "turn3")  # the user's own stop is an end
        self.sb.set_planning(self.a, True)
        self.sb.interrupt(self.a)
        self.line.session.answers("……", status="interrupted")
        self.assertFalse(self.of("done")[-1].get("goes_on"))
        self.assertEqual(self.of("done")[-1]["status"], "interrupted")

    def test_not_the_managers(self):
        self.sb.say(MANAGER, "先别动手")
        self.assertFalse(self.sb.set_planning(MANAGER, True)["ok"])
        self.assertEqual(self.sb.lines[MANAGER].store.plan, "")


class NativeTests(ten.Case):
    def test_only_looking(self):
        (self.tmp / "a.txt").write_text("old", "utf-8")
        self.store.set_plan("on")
        self.turn("整理", tools(call("read_file", path="a.txt")), tools(call("write_file", path="new.txt", content="x")), tools(call("run_shell", command="mkdir x")),
                  tools(call("list_dir")), says("看完了"))
        self.assertEqual([(r["name"], r["ok"]) for r in self.of("tool_result")], [("read_file", True), ("write_file", False), ("run_shell", False), ("list_dir", True)])
        self.assertEqual({r["output"] for r in self.of("tool_result") if not r["ok"]}, {plan.REFUSED})
        self.assertEqual((sorted(p.name for p in self.tmp.iterdir()), self.asked), (["a.txt"], []))
        self.assertRegex(self.result()["output"], r"a\.txt  3 字节  \d{4}-\d\d-\d\d")

    def test_a_large_folder_is_counted(self):
        for i in range(400):
            p = self.tmp / f"{i:03}.{'jpg' if i % 4 else 'txt'}"
            p.write_bytes(b"x")
            os.utime(p, (1_700_000_000 + i % 2 * 86400 * 60,) * 2)
        (self.tmp / "z").mkdir()
        self.turn("整理", tools(call("list_dir")), says("好"))
        self.assertIn("还有 101 个没有列出，用 search_files 的 glob 找。一共 400 个文件，1 个文件夹。\n按修改的月份：2024-01 200 个，2023-11 200 个。\n按类型：.jpg 300 个，.txt 100 个。",
                      self.result()["output"])

    def test_what_the_model_is_given_does_not_change(self):
        self.turn("一", says("好"))
        self.store.set_plan("on")
        self.turn("二", says("好"), note=plan.NOTE)
        self.store.set_plan("")
        self.turn("三", says("好"))
        self.assertEqual(len({json.dumps(p["tools"], ensure_ascii=False) for p in self.payloads}), 1)
        first, second = self.payloads[0]["messages"], self.payloads[1]["messages"]
        self.assertEqual(second[:len(first)], first)
        self.assertIn(plan.NOTE, json.dumps(second[-1], ensure_ascii=False))

    def test_its_list_is_not_pushed_on(self):
        self.store.set_plan("on")
        self.turn("整理", tools(call("todo_write", todos=[{"content": "移动", "status": "pending"}])), says("方案是这样。"))
        self.assertEqual(len(self.payloads), 2)

    def test_what_is_called_in_one_breath_with_the_plan_waits_for_the_answer(self):
        self.s._execute = mock.Mock(side_effect=lambda turn, name, args: (True, "用户说：「就这么做，但是总表别建了」", []))
        self.turn("整理", tools(call("mcp__voiceclaude__present_plan", "c1", summary="s", plan="p"), call("write_file", "c2", path="总表.txt", content="x"),
                              call("list_dir", "c3")), says("好"))
        self.assertEqual([c.args[1] for c in self.s._execute.call_args_list], ["mcp__voiceclaude__present_plan", "list_dir"])
        self.assertEqual([r["output"] for r in self.of("tool_result") if not r["ok"]], [plan.WAITS])

    def test_a_lock_in_the_middle_of_a_step_holds_for_the_rest_of_it(self):
        def lock(on_delta, stop):
            return tools(call("list_dir", "c1"), call("write_file", "c2", path="x.txt", content="x"))
        real = native_tools.Toolbox._list_dir

        def look(box, job, args):
            self.store.set_plan("on")
            return real(box, job, args)
        with mock.patch.object(native_tools.Toolbox, "_list_dir", look):
            self.turn("整理", lock, says("好"))
        self.assertFalse((self.tmp / "x.txt").exists())


def only_fixture(cls):
    """The fixture of another test class without its tests."""
    return type(cls.__name__, (unittest.TestCase,), {k: v for k, v in vars(cls).items() if not k.startswith(("test_", "__"))})


class ClaudeTests(only_fixture(ttg.ToolGateTests)):

    def ask_hook(self, tool, tool_input=None):
        self.s._answer_control(hook(tool, tool_input or {}, callback=LOOK_ID))
        return self.written[-1]["response"]

    def test_only_looking(self):
        self.assertEqual(self.ask_hook("Bash", {"command": "del x"}), {"subtype": "success", "request_id": "r1", "response": {}})  # off: no word on it
        self.s.looks_only = lambda: True
        for tool in ("Read", "Glob", "mcp__voiceclaude__present_plan", "mcp__voiceclaude__search_chats", "mcp__desktop__screenshot"):
            self.assertEqual(self.ask_hook(tool)["response"], {}, tool)
        for tool in ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "Monitor", "mcp__desktop__click", "mcp__voiceclaude__run_in_background", "Skill"):
            self.ask_hook(tool)
            self.assertEqual(self.decision()[1:], ("deny", plan.REFUSED), tool)

    def test_a_claude_code_without_the_hook_does_not_get_the_words(self):
        self.s.proc, self.s.hooks_unsupported = mock.Mock(**{"poll.return_value": None}), True
        self.s.send("你好")
        self.s.turn_done.set()
        self.s.looks_only = lambda: True
        with self.assertRaisesRegex(RuntimeError, "太旧"):
            self.s.send("先别动手")
        self.assertEqual(len(self.written), 1)


class CodexTests(only_fixture(tcx.CodexSessionTests)):
    def test_a_turn_that_only_looks(self):
        on = [True]
        self.s.looks_only = lambda: on[0]
        self.s.start()
        for want in ("readOnly", "workspaceWrite"):
            n = len(self.dones())
            self.s.send("你好")
            self.assertTrue(wait_for(lambda: len(self.dones()) > n))
            turn = [m for m in self.fake.received if m.get("method") == "turn/start"][-1]["params"]
            self.assertEqual(turn["sandboxPolicy"]["type"], want)
            on[0] = False


PLAN = "1. 建 12 个文件夹\n2. 按修改日期移进去"


class WindowTests(only_fixture(twb.Case)):
    """The workbench with the real service and a scripted model."""

    def rows(self):
        return {c["line"]: c["planning"] for c in (self.page.of("chats") or [{"chats": []}])[-1]["chats"]}

    def test_the_button(self):
        self.assertTrue(self.page("plan", {"line": self.first, "on": True})["ok"])
        self.assertTrue(twb.until(lambda: self.rows().get(self.first)), "the page was not told")
        self.assertEqual(self.page.of("chats")[-1]["active"], self.first)
        m = self.say("整理一下下载文件夹")
        self.assertIn(plan.NOTE, m.sent[-1])
        self.assertTrue(self.page("history?line=" + self.first)["chat"]["planning"])
        m.done()
        self.voice(busy=False)
        self.page("plan", {"line": self.first, "on": False})
        self.assertTrue(twb.until(lambda: self.rows().get(self.first) is False))
        self.assertIn(plan.OVER, self.say("做吧").sent[-1])

    def test_hands_off_in_the_middle_of_a_work(self):
        m = self.say("整理一下下载文件夹")
        self.page("send", {"text": "顺便看看桌面", "line": self.first})
        self.assertEqual(self.ctrl.voice()["queue"], ["顺便看看桌面"])  # any other words wait, as ever
        self.assertNotIn("interrupt", m.calls)
        self.page("send", {"text": "等一下，先别动手，给我个方案", "line": self.first})
        self.assertTrue(twb.until(lambda: len(m.sent) == 2), "it did not go out")
        self.assertIn("interrupt", m.calls)
        self.assertIn("顺便看看桌面", m.sent[1])
        self.assertIn("先别动手", m.sent[1])
        self.assertIn(plan.NOTE, m.sent[1])
        self.assertEqual((self.page.of("order"), self.ctrl.voice()["queue"]), ([], []))
        self.assertTrue(self.sb.lines[self.first].store.plan == "on")

    def hand_in(self, out):
        threading.Thread(target=lambda: out.append(self.sb.control_request(self.first, "present_plan", {"summary": "把 214 个文件按月份分好", "plan": PLAN})["message"]), daemon=True).start()
        n = len(out)
        self.assertTrue(twb.until(lambda: self.card or len(out) > n))
        return self.card

    def test_the_card(self):
        m, out = self.say("整理一下下载文件夹，先别动手"), []
        card = self.hand_in(out)
        self.assertEqual((card["action"], card["kind"], card["question"], card["detail"], card["options"]),
                         ("plan", "question", "把 214 个文件按月份分好。这样做吗？", PLAN, []))
        self.assertTrue(self.page("send", {"text": "第三步不要", "line": self.first, "answering": card["id"]})["ok"])  # in the text box
        self.assertTrue(twb.until(lambda: len(out) == 1))
        self.assertIn("「第三步不要」", out[0])
        self.assertIn("还没有同意", out[0])
        card = self.hand_in(out)
        self.assertFalse(self.page("answer", {"id": card["id"], "yes": True, "text": ""})["ok"])
        self.assertTrue(self.page("answer", {"id": card["id"], "yes": True, "text": "就这么做"})["ok"])
        self.assertTrue(twb.until(lambda: len(out) == 2))
        self.assertIn("照方案做", out[1])
        self.assertEqual(self.sb.lines[self.first].store.plan, "")
        self.assertEqual(len(m.sent), 1)  # all of it in one turn

    def test_a_job_is_stopped_with_a_click(self):
        self.sb.jobs = mock.Mock(cancel=lambda jid: jid == "j1", running=lambda: [], list=lambda: [])
        self.assertTrue(self.page("stop_job", {"id": "j1"})["ok"])
        self.assertFalse(self.page("stop_job", {"id": "gone"})["ok"])

    def test_words_while_it_is_read(self):
        self.say("整理一下下载文件夹，先别动手")
        out = []
        card = self.hand_in(out)
        self.assertTrue(self.page("send", {"text": "等一下，我看看", "line": self.first, "answering": card["id"]})["ok"])
        self.assertTrue(twb.until(lambda: self.page.of("ask_heard")))
        self.assertEqual((self.page.of("ask_heard")[-1]["text"], out), ("等一下，我看看", []))
        with self.ctrl.lock:
            a = self.ctrl.asks[card["id"]]
            a.listening = False  # the question was read out long ago
            self.assertIsNone(self.ctrl._take_answer(a, "对对对"))  # to somebody else in the room
            self.assertIn(card["id"], self.ctrl.asks)
            self.assertIsNone(self.ctrl._take_answer(a, "可以"))
        self.assertTrue(twb.until(lambda: out))
        self.assertIn("照方案做", out[0])

    def test_the_yes_key(self):
        self.say("整理一下下载文件夹，先别动手")
        out = []
        card = self.hand_in(out)
        with self.ctrl.lock:
            a = self.ctrl.approval = self.ctrl.asks[card["id"]]
            a.listening = False
            with mock.patch.object(self.ctrl, "_ask_again") as again:
                self.assertTrue(self.ctrl._press(True, "key"))  # pressed an hour later: read out once more
            again.assert_called_once_with(a)
            a.listening = True
            self.assertTrue(self.ctrl._press(True, "key"))
        self.assertTrue(twb.until(lambda: out))
        self.assertIn("「就这么做」", out[0])


class WordsTests(unittest.TestCase):
    def test_what_they_come_to(self):
        rows, how, want = 0, None, ""
        for row in (Path(__file__).parent / "data" / "plan_words.txt").read_text("utf-8").splitlines():
            heading = re.fullmatch(r"\[(said|to the plan|to a list|to a deletion): (\w+)\]", row)
            if heading:
                how = {"said": text.plan_words, "to the plan": text.plan_answer, "to a list": text.list_answer,
                       "to a deletion": lambda words: text.list_answer(words, deletes=True)}[heading[1]]
                want = {"yes": True, "no": False, "unclear": None}.get(heading[2], heading[2].replace("nothing", ""))
            elif row and not row.startswith("#"):
                rows += 1
                words = re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m[1], m[1]), row.replace("(empty)", ""))
                self.assertEqual(how(words), want, words)
        self.assertGreater(rows, 300)

    def test_long_after_the_question(self):
        """In 连续对话 a sentence to somebody else in the room is heard too."""
        for words in ("对对对", "好", "行", "是的，对", "嗯", "好，知道了"):
            self.assertEqual(text.plan_answer(words, late=True), "wait", words)
        for words in ("可以", "同意", "就这么做", "按方案做"):
            self.assertEqual(text.plan_answer(words, late=True), "go", words)
        for deletes in (False, True):
            for words in ("就这么办，明天下午三点开会", "动手吧，菜都凉了", "可以，三点到"):  # a yes to a list is nothing but a yes
                self.assertIs(text.list_answer(words, late=True, deletes=deletes), False, words)
            for words in ("这些都行", "开始了", "对了", "删吧" if deletes else "移吧", "嗯"):
                self.assertEqual(text.list_answer(words, late=True, deletes=deletes), "wait", words)
            for words in ("可以", "同意"):
                self.assertIs(text.list_answer(words, late=True, deletes=deletes), True, words)


class ListTests(unittest.TestCase):
    def test_every_tool_is_sorted(self):
        changes = {"transcribe", "export_chat", "edit_file", "edit_sheet", "write_file", "move_files", "delete_files", "run_shell", "board_clear", "board_page_delete", "update", "run_in_background",
                   "persona_delete", "write_document", "edit_document", "rollback_diffs", "self_dev_start", "self_dev_verify", "self_dev_apply",
                   "self_dev_rollback", "schedule_create", "schedule_change", "add_own", "change_own"}  # (use_own_tool asks the server what it does: own.py)
        src = (Path(ok_use_mcp.__file__).parent / "mcp_server.py").read_text("utf-8")
        ours = set(re.findall(r"^\s*def (\w+)\(", src, re.M)) - {"call"}
        for name in ours | set(native_tools.NAMES):
            self.assertEqual(plan.looks(name), name not in changes, name)
        for name, kind in ok_use_mcp.DESKTOP_KINDS.items():
            self.assertEqual(plan.looks("mcp__desktop__" + name), kind == "screenshot", name)
        for name in ("Bash", "PowerShell", "Edit", "Write", "NotebookEdit", "EnterWorktree", "SendMessage", "mcp__github__create_issue", ""):
            self.assertFalse(plan.looks(name), name)
        self.assertTrue(plan.looks("Skill", {"skill": "voice-claude:plan-and-progress"}))
        self.assertFalse(plan.looks("Skill", {"skill": "deploy"}))

    def test_ok_use(self):
        k = ok_use_mcp.desktop_kinds
        self.assertEqual((k("wait", {}), k("run_command", {}), k("brand_new", {}), k("screenshot", {})), (set(), {"other"}, {"other"}, {"screenshot"}))
        self.assertEqual(k("batch", {"steps": [{"tool": "screenshot"}, {"tool": "brand_new"}, {"tool": "wait"}]}), {"screenshot", "other"})


if __name__ == "__main__":
    unittest.main()
