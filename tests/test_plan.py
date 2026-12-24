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
        for words, state, note in (("就这么做", "", "照方案做"), ("可以", "", "照方案做"), ("就这么做，但是第三步不要", "", "照方案做"),
                                   ("第三步不要", "on", "还没有同意"), ("可以，第三步不要", "on", "还没有同意"), ("第三步算了", "on", "还没有同意"),
                                   ("不行", "on", "还没有同意"), ("算了", "dropped", "不做了"), ("停", "dropped", "不做了"), ("算了，帮我写个通知吧", "on", "还没有同意")):
            m = self.plan_card(words)
            self.assertEqual((self.line.store.plan, m.split("\n")[0]), (state, f"用户说：「{words}」"), words)
            self.assertIn(note, m.split("\n")[1])
        self.assertIn("没有回答", self.plan_card("", yes=False))
        self.assertEqual(self.line.store.plan, "on")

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

    def test_a_claude_code_that_is_too_old(self):
        self.line.session.hooks_unsupported = True
        self.assertEqual(self.sb.set_planning(self.a, True), {"ok": False, "message": plan.TOO_OLD})
        self.assertEqual(self.line.store.plan, "")

    def test_a_plan_that_is_no_plan(self):
        for summary, text_ in (("", "p"), ("s", " "), ("s" * 121, "p"), ("s", "p" * (plan.MOST + 1))):
            self.assertFalse(self.sb.control_request(self.a, "present_plan", {"summary": summary, "plan": text_})["ok"])
        self.assertEqual((self.of("ask"), self.line.store.plan), ([], ""))

    def test_only_looking_whatever_was_allowed(self):
        self.sb.set_planning(self.a, True)
        for path, data in (("write_document", {"path": "a.docx", "content": "x"}), ("run_in_background", {"command": "echo x"}), ("update", {}),
                           ("board_clear", {}), ("rollback_diffs", {}), ("persona_delete", {"name": "x"}), ("no_such_tool", {}), ("job_cancel", {"id": "x"})):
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
        self.assertEqual((self.line.store.plan, self.line.session.sent[-1]), ("", plan.OVER + "\n帮我写个通知"))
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
        self.s.proc, self.s.hooks_unsupported = mock.Mock(), True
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
        self.assertIn("再交一次", out[0])
        card = self.hand_in(out)
        self.assertFalse(self.page("answer", {"id": card["id"], "yes": True, "text": ""})["ok"])
        self.assertTrue(self.page("answer", {"id": card["id"], "yes": True, "text": "就这么做"})["ok"])
        self.assertTrue(twb.until(lambda: len(out) == 2))
        self.assertIn("照方案做", out[1])
        self.assertEqual(self.sb.lines[self.first].store.plan, "")
        self.assertEqual(len(m.sent), 1)  # all of it in one turn


class ListTests(unittest.TestCase):
    def test_every_tool_is_sorted(self):
        changes = {"export_chat", "edit_file", "edit_sheet", "write_file", "run_shell", "board_clear", "board_page_delete", "update", "run_in_background", "job_cancel",
                   "persona_delete", "write_document", "edit_document", "rollback_diffs", "self_dev_start", "self_dev_verify", "self_dev_apply",
                   "self_dev_rollback"}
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
