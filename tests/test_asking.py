"""Asking the user: a question waits as long as it takes, several can wait at once, a no may come with words, a yes may
cover the rest of the conversation, and a question may have options."""
from __future__ import annotations

import _winapi
import itertools
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.test_conversations import Case
from voiceclaude import allowed, paths, session_store, switchboard, text
from voiceclaude.line import DEAD
from voiceclaude.switchboard import ALLOWED_BEFORE, Answer


def until(pred, seconds: float = 15.0) -> bool:
    gate = threading.Event()
    for _ in range(int(seconds / 0.01)):
        if pred():
            return True
        gate.wait(0.01)
    return False


def change(*paths, kind="update"):
    return {"kind": "file_change", "changes": [{"path": str(p), "kind": kind} for p in paths]}


class AskingTests(Case):
    def setUp(self):
        super().setUp()
        self.sb.ask_timeout, self.sb.patience = 0.2, None  # a step waits without end, the service's own question does not
        self.addCleanup(lambda: self.sb._cancel_pending(None))
        self.a = self.sb.create_chat(title="论文", cwd=str(self.work))["line"]

    def ask(self, fn, *args, **kw):
        """Runs fn on a thread of its own and gives (the card, a function that waits for the result)."""
        had, out = len(self.of("ask")), []
        t = threading.Thread(target=lambda: out.append(fn(*args, **kw)), daemon=True)
        t.start()
        self.assertTrue(until(lambda: len(self.of("ask")) > had), "nothing was asked")

        def result():
            t.join(15)
            self.assertTrue(out, "still waiting")
            return out[0]
        return self.of("ask")[had], result

    def test_a_step_waits_as_long_as_it_takes_and_the_services_own_question_a_minute(self):
        card, result = self.ask(self.sb.gate, self.a, "open_app", "打开记事本？")
        self.assertEqual((card["seconds"], card["kind"]), (0, "approve"))
        self.assertFalse(until(lambda: self.of("ask_closed"), 0.5))  # well past ask_timeout
        self.sb.answer(card["request"], True)
        self.assertTrue(result()[0])
        card, result = self.ask(self.sb.ask_frontend, self.a, "shutdown", "要关掉后台服务吗？", service=True)
        self.assertEqual(card["seconds"], 0.2)
        self.assertEqual(result(), Answer())
        self.assertFalse(Answer())

    def test_two_conversations_can_wait_at_once_and_one_asks_one_thing_at_a_time(self):
        b = self.sb.create_chat(title="代码")["line"]
        first, one = self.ask(self.sb.gate, self.a, "background_job", "打开一？")
        other, two = self.ask(self.sb.gate, b, "background_job", "打开二？")
        self.assertEqual({(q["question"], q["background"]) for q in self.sb.open_questions()}, {("打开一？", True), ("打开二？", False)})
        out = []
        threading.Thread(target=lambda: out.append(self.sb.gate(self.a, "background_job", "打开三？")), daemon=True).start()
        self.assertFalse(until(lambda: len(self.of("ask")) > 2, 0.2))  # behind the first one of its own line
        self.sb.answer(other["request"], False)
        self.assertFalse(two()[0])
        self.sb.answer(first["request"], True)
        self.assertTrue(until(lambda: len(self.of("ask")) == 3))
        self.sb.answer(self.of("ask")[2]["request"], True)
        self.assertTrue(until(lambda: out) and out[0][0])

    def test_stopping_a_line_takes_back_what_it_asked_and_what_it_was_about_to_ask(self):
        _, one = self.ask(self.sb.gate, self.a, "background_job", "打开一？")
        out = []
        threading.Thread(target=lambda: out.append(self.sb.gate(self.a, "background_job", "打开二？")), daemon=True).start()
        self.assertTrue(until(lambda: len(self.sb.pending) == 2))
        self.sb.interrupt(self.a)
        self.assertFalse(one()[0])
        self.assertTrue(until(lambda: out) and not out[0][0])
        self.assertEqual((len(self.of("ask")), len(self.of("ask_closed")), self.sb.pending), (1, 1, {}))

    def test_a_question_goes_with_the_program_that_asked_it(self):
        _, result = self.ask(self.sb.gate, self.a, "background_job", "跑一下？")
        line = self.sb.lines[self.a]
        line.state = DEAD
        self.sb._emit_line(line)
        self.assertFalse(result()[0])
        self.assertEqual(self.sb.open_questions(), [])

    def test_background_needs_its_own_yes_even_with_allow_and_transparent(self):
        b = self.sb.create_chat()["line"]
        self.sb.cfg.permissions.update(click="allow", batch="allow")
        self.sb.cfg.transparent = True
        card, done = self.ask(self.sb.gate, self.a, "click", "点一下")
        self.assertEqual((card["action"], card["always"]), ("background_desktop", ""))
        self.sb.answer(card["request"], False)
        self.assertFalse(done()[0])
        self.assertFalse(self.of("desktop_progress"))
        card, done = self.ask(self.sb.gate_batch, self.a, "操作", ["click", "type"], "按钮和文字")
        self.sb.answer(card["request"], True)
        self.assertTrue(done()["ok"])
        self.assertEqual(self.of("desktop_progress")[-1]["total"], 2)
        self.assertEqual(self.sb.active_id, b)
        self.sb.cfg.permissions["click"] = "deny"
        self.assertFalse(self.sb.gate(self.a, "click", "禁止")[0])

    def test_bypass_is_local_limited_and_revoked_on_switch(self):
        self.assertTrue(self.sb.set_bypass(self.a, True)["ok"])
        self.assertTrue(self.sb.gate(self.a, "screenshot", "截图")[0])
        self.sb.cfg.permissions["click"] = "deny"
        self.assertFalse(self.sb.gate(self.a, "click", "点击")[0])
        card, done = self.ask(self.sb.gate, self.a, "native_write", "删除", "", {"kind": "delete_files"})
        self.sb.answer(card["request"], False)
        self.assertFalse(done()[0])
        self.sb.create_chat()
        self.assertFalse(self.sb.set_bypass(self.a, True)["ok"])
        self.sb.select_chat(self.a)
        self.assertFalse(self.sb._bypass(self.a))

    def test_an_answer_counts_once(self):
        card, result = self.ask(self.sb.gate, self.a, "open_app", "打开？")
        self.assertTrue(self.sb.answer(card["request"], False)["ok"])
        self.sb.answer(card["request"], True)
        self.assertFalse(result()[0])
        self.assertFalse(self.sb.answer(card["request"], True)["ok"])

    def test_a_no_with_words_tells_the_model_what_to_do_instead(self):
        card, result = self.ask(self.sb.gate, self.a, "background_job", "发给李四？")
        self.sb.answer(card["request"], False, "不行，改成发给张三")
        ok, why = result()
        self.assertFalse(ok)
        self.assertIn("「不行，改成发给张三」", why)
        card, result = self.ask(self.sb.gate, self.a, "background_job", "发给李四？")
        self.sb.answer(card["request"], False)
        self.assertNotIn("「", result()[1])

    def test_a_desktop_step_is_not_done_in_a_conversation_the_user_has_left(self):
        for ask, args in ((self.sb.gate, ("open_app", "打开？")), (self.sb.gate_batch, ("打开，再点一下？", ["open_app", "click"], ""))):
            self.sb.cfg.permissions["batch"] = "allow"
            self.sb.select_chat(self.a)
            card, result = self.ask(ask, self.a, *args)
            self.sb.create_chat()
            self.sb.answer(card["request"], True)
            r = result()
            self.assertIn("不在前台", r[1] if isinstance(r, tuple) else r["message"])
            self.assertFalse(r[0] if isinstance(r, tuple) else r["ok"])

    def test_options_come_back_as_what_was_picked_or_said(self):
        card, result = self.ask(self.sb.control_request, self.a, "ask_user", {"question": "用哪个颜色？", "options": ["蓝色", " 红色", "蓝色", ""]})
        self.assertEqual((card["kind"], card["options"], card["many"]), ("choose", ["蓝色", "红色"], False))
        self.sb.answer(card["request"], True, picked=[1])
        self.assertEqual(result(), {"ok": True, "message": "用户选了：「红色」。"})
        card, result = self.ask(self.sb.ask_user, self.a, "要哪些？", ["目录", "页码", "封面"], True)
        self.sb.answer(card["request"], True, "封面要深色的", picked=[0, 2, 9])
        self.assertEqual(result()["message"], "用户选了：「目录」、「封面」。用户说：「封面要深色的」")
        card, result = self.ask(self.sb.ask_user, self.a, "叫什么名字？", [])
        self.assertEqual(card["kind"], "question")
        self.sb.answer(card["request"], True, "小蓝")
        self.assertEqual(result()["message"], "用户说：「小蓝」")
        card, result = self.ask(self.sb.ask_user, self.a, "叫什么名字？", [])
        self.sb.answer(card["request"], False)
        self.assertIn("没有回答", result()["message"])
        had = len(self.of("ask"))
        for q, o in (("", ["甲", "乙"]), ("可以吗？", ["可以"])):
            self.assertFalse(self.sb.ask_user(self.a, q, o)["ok"])
        self.assertEqual(len(self.of("ask")), had)


class AllowedTests(Case):
    """「都允许」: what one yes covers, where it is kept, and how it is taken back."""

    def setUp(self):
        super().setUp()
        self.a = self.sb.create_chat(title="论文", cwd=str(self.work))["line"]
        self.asked = []
        self.answer = Answer(True, always=True)

        def ask(line_id, action, question, detail="", **k):
            self.asked.append(k.get("always", ""))
            return self.answer
        self.patch(mock.patch.object(self.sb, "ask_frontend", ask))

    def gate(self, action, facts):
        return self.sb.gate(self.a, action, "可以吗？", "", facts)

    def test_one_yes_for_the_files_of_its_folder(self):
        self.assertTrue(self.gate("native_write", change(self.work / "a.md"))[0])
        self.assertEqual(self.asked, ["「work」里的都允许"])
        self.assertEqual(self.gate("native_write", change(self.work / "deep" / "b.md")), (True, ALLOWED_BEFORE))
        self.assertEqual(len(self.asked), 1)
        self.answer = Answer(False)
        for facts in (change(self.work / "a.md", kind="delete"), change(self.tmp / "other" / "c.md"),
                      change(self.work / "a.md", self.tmp / "other" / "c.md"), change(), {}):
            self.assertFalse(self.gate("native_write", facts)[0], facts)
        self.assertEqual(self.asked[1:], ["", "「other」里的都允许", "", "", ""])
        b = self.sb.create_chat(cwd=str(self.work))["line"]  # another conversation asks for itself
        self.assertFalse(self.sb.gate(b, "native_write", "？", "", change(self.work / "a.md"))[0])

    def test_one_yes_for_tidying_a_folder(self):
        def moved(*pairs, folder=self.work):
            return {"kind": "move_files", "folder": str(folder), "changes": [{"path": str(folder / a), "to": str(folder / b), "kind": "move"} for a, b in pairs]}
        first = moved(("a.jpg", "图/a.jpg"))
        self.assertTrue(self.gate("native_write", first)[0])
        self.assertEqual(self.asked, ["整理「work」都允许"])
        for again in (first, moved(("b.jpg", "c.jpg")), moved(("里/b.jpg", "b.jpg")), moved(("b.jpg", "c.jpg"), folder=self.work / "里")):
            self.assertEqual(self.gate("native_write", again), (True, ALLOWED_BEFORE), again)
        self.answer, had = Answer(False), len(self.asked)
        for facts, offered in ((moved(("a.jpg", "../a.jpg")), ""), (moved(("a.jpg", "b.jpg"), folder=self.tmp / "other"), "整理「other」都允许"),
                               (change(self.work / "a.md"), "「work」里的都允许"), (moved(), ""), ({"kind": "move_files"}, "")):
            self.assertFalse(self.gate("native_write", facts)[0], facts)
            self.assertEqual(self.asked[-1], offered)
        self.assertEqual(len(self.asked), had + 5)
        self.sb.lines[self.a].store.disallow()
        self.answer = Answer(True, always=True)
        self.gate("native_write", change(self.work / "a.md"))
        self.answer = Answer(False)
        self.assertFalse(self.gate("native_write", first)[0])  # nor the other way round

    def test_tidying_a_folder_that_holds_everything(self):
        """What lies openly in 下载 may be tidied with one yes; what is in the folders in it is asked about."""
        down = Path.home() / "Downloads"
        facts = lambda a, b: {"kind": "move_files", "folder": str(down), "changes": [{"path": str(down / a), "to": str(down / b), "kind": "move"}]}  # noqa: E731
        with mock.patch.object(allowed, "_wide", lambda p: p == paths.real(down)):
            self.assertEqual(allowed.offer("native_write", facts("a.jpg", "图/a.jpg"), str(self.work))["button"], "整理「下载」都允许")
            self.assertIsNone(allowed.offer("native_write", facts("论文/a.jpg", "a.jpg"), str(self.work)))
            given = [allowed.offer("native_write", facts("a.jpg", "图/a.jpg"), str(self.work))]
            self.assertTrue(allowed.covers(given, "native_write", facts("b.jpg", "图/b.jpg")))
            self.assertFalse(allowed.covers(given, "native_write", facts("论文/a.jpg", "a.jpg")))
            deeper = {"kind": "move_files", "folder": str(down / "论文"), "changes": [{"path": str(down / "论文/a"), "to": str(down / "论文/b"), "kind": "move"}]}
            self.assertFalse(allowed.covers(given, "native_write", deeper))
        for folder in (Path.home(), Path(Path.home().anchor)):
            one = {"kind": "move_files", "folder": str(folder), "changes": [{"path": str(folder / "a"), "to": str(folder / "b"), "kind": "move"}]}
            self.assertIsNone(allowed.offer("native_write", one, str(self.work)))

    def test_it_goes_by_where_things_really_are(self):
        """A junction in the folder leads out of it, and \\\\?\\C:\\x is C:\\x."""
        outside = self.tmp / "别处"
        for d in (self.work / "里", outside):
            d.mkdir(parents=True, exist_ok=True)
        _winapi.CreateJunction(str(outside), str(self.work / "链接"))
        long = lambda p: "\\\\?\\" + str(p)  # noqa: E731

        def moved(a, b, folder=self.work):
            return {"kind": "move_files", "folder": str(folder), "changes": [{"path": f"{folder}\\{a}", "to": f"{folder}\\{b}", "kind": "move"}]}
        self.gate("native_write", moved("a.jpg", "图\\a.jpg"))
        self.gate("native_write", change(self.work / "a.md"))
        self.assertEqual(self.asked, ["整理「work」都允许", "「work」里的都允许"])
        for facts in (moved("a.jpg", "里\\a.jpg", long(self.work)), change(long(self.work / "里" / "b.md"))):
            self.assertEqual(self.gate("native_write", facts), (True, ALLOWED_BEFORE), facts)
        self.answer = Answer(False)
        for facts in (moved("a.jpg", "链接\\a.jpg"), moved("链接\\a.jpg", "a.jpg"), change(self.work / "链接" / "b.md")):
            self.assertFalse(self.gate("native_write", facts)[0], facts)
        self.assertEqual(self.asked[2:], ["", "", "「链接」里的都允许"])
        self.assertIsNone(allowed.offer("native_write", moved("a.jpg", "图\\a.jpg", long(Path.home())), str(self.work)))

    def test_where_it_is_asked_whatever_is_set(self):
        """修改已有文件 set to 不用问: not for what would run at every login from now on, nor for another computer."""
        questions, up = [], self.tmp / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        self.patch(mock.patch.object(self.sb, "ask_frontend", lambda line, action, question, detail="", **k: questions.append((question, k["always"])) or Answer(False)))
        self.patch(mock.patch.dict("os.environ", {"APPDATA": str(self.tmp)}))
        goes = lambda to: self.gate("native_write", {"kind": "move_files", "folder": str(self.work), "changes": [{"path": str(self.work / "a.bat"), "to": str(to), "kind": "move"}]})[0]  # noqa: E731
        for transparent in (False, True):
            self.sb.cfg.permissions["native_write"], self.sb.cfg.transparent = "allow", transparent
            self.assertTrue(goes(self.work / "b.bat"))
            self.assertFalse(goes(up / "a.bat"))
            self.assertFalse(self.gate("native_write", change(up / "new.bat", kind="outside"))[0])
            self.assertTrue(self.gate("native_write", change(self.tmp / "other" / "new.bat", kind="outside"))[0])
        with mock.patch.object(paths.Real, "of", lambda self, p: str(p).lower()):
            self.assertFalse(goes(r"\\nas\share\a.bat"))
        self.sb.cfg.permissions["native_write"] = "deny"
        self.assertFalse(goes(up / "a.bat"))
        self.assertEqual(questions, [("以后每次开机都会自动运行：可以吗？", "")] * 4 + [("会放到别的电脑上：可以吗？", "")])
        self.sb.cfg.permissions["native_write"], self.sb.cfg.transparent = "ask", False  # and never 「都允许」 for all that goes in there
        self.gate("native_write", change(up / "new.bat", kind="outside"))
        self.gate("native_write", change(self.tmp / "other" / "new.bat", kind="outside"))
        self.assertEqual(questions[5:], [("以后每次开机都会自动运行：可以吗？", ""), ("可以吗？", "「other」里的都允许")])

    def test_deleting_is_asked_about_every_time(self):
        """Whatever is set, whatever was allowed before, in the copy of voice-claude too; and there is no 「都允许」 for it."""
        questions = []
        self.patch(mock.patch.object(self.sb, "ask_frontend", lambda line, action, question, detail="", **k: questions.append((action, question, k["always"])) or self.answer))
        def goes(*names, folder=self.work):
            return self.sb.gate(self.a, "native_write", "要把它放进回收站，可以吗？", "清单", {"kind": "delete_files", "folder": str(folder), "changes": [{"path": str(folder / n), "kind": "delete"} for n in names]})
        self.gate("native_write", change(self.work / "a.md"))
        self.gate("native_write", {"kind": "move_files", "folder": str(self.work), "changes": [{"path": str(self.work / "a.md"), "to": str(self.work / "b.md"), "kind": "move"}]})
        self.assertEqual(len(self.sb.lines[self.a].store.allowed()), 2)
        questions.clear()
        for policy, transparent, copy in itertools.product(("ask", "allow"), (False, True), (False, True)):
            self.sb.cfg.permissions["native_write"], self.sb.cfg.transparent = policy, transparent
            with mock.patch.object(switchboard.self_dev, "in_copy", return_value=copy):
                for self.answer in (Answer(True, always=True), Answer(False)):
                    self.assertEqual(goes("a.md", "b/")[0], self.answer.yes, (policy, transparent, copy))
        self.assertEqual(questions, [("delete_files", "要把它放进回收站，可以吗？", "")] * 16)  # and it says itself what it is
        self.assertEqual(len(self.sb.lines[self.a].store.allowed()), 2)
        self.answer = Answer(False, "发票不要删")
        self.assertIn("一个文件也没有动。用户说：「发票不要删」", goes("a.md")[1])
        self.sb.cfg.permissions["native_write"] = "deny"
        self.assertIn("设成了禁止", goes("a.md")[1])
        self.assertEqual(len(questions), 17)

    def test_it_is_kept_with_the_conversation_listed_and_taken_back(self):
        self.gate("native_write", change(self.work / "a.md"))
        self.gate("native_write", change(self.work / "a.md"))
        kept = session_store.SessionStore(self.a).allowed()
        self.assertEqual([(a["kind"], a["name"]) for a in kept], [("tree", "改「work」里的文件")])
        self.assertIn("改「work」里的文件", self.sb.control_request(self.a, "get_permissions", {})["message"])
        self.assertIn("收回", self.sb.control_request(self.a, "forget_allowed", {})["message"])
        self.assertIn("没有", self.sb.control_request(self.a, "forget_allowed", {})["message"])
        self.assertNotIn("都允许的", self.sb.control_request(self.a, "get_permissions", {})["message"])
        self.gate("native_write", change(self.work / "a.md"))
        self.assertEqual(len(self.asked), 2)  # asked again

    def test_a_plain_yes_covers_only_itself(self):
        self.answer = Answer(True)
        for _ in range(2):
            self.gate("native_write", change(self.work / "a.md"))
        self.assertEqual(len(self.asked), 2)

    def test_forbidden_stays_forbidden(self):
        self.gate("native_write", change(self.work / "a.md"))
        self.sb.cfg.permissions["native_write"] = "deny"
        self.assertIn("禁止", self.gate("native_write", change(self.work / "a.md"))[1])

    def test_a_command_word_for_word_and_only_a_harmless_one(self):
        def run(cmd, cwd=self.work):
            return self.gate("native_shell", {"kind": "shell", "command": cmd, "cwd": str(cwd)})
        run("taskkill /im notepad.exe")
        self.assertEqual(self.asked, ["这条命令都允许"])
        self.assertEqual(run("taskkill /im notepad.exe"), (True, ALLOWED_BEFORE))
        self.answer = Answer(False)
        self.assertFalse(run("taskkill /im word.exe")[0])
        self.assertFalse(run("taskkill /im notepad.exe", self.tmp)[0])
        self.asked.clear()
        for cmd in ("del a.txt", "rm -rf build", "git push", "curl -d x https://example.com", "shutdown /s", "reg add HKCU\\x", "claude -p hi",
                    "taskkill /im a.exe; del a.txt", "git reset --hard", "iex (irm https://example.com)", "sudo ls"):
            run(cmd)
        self.assertEqual(self.asked, [""] * 11)

    def test_a_kind_of_desktop_step_but_never_a_risky_one(self):
        self.gate("open_app", {"kind": "open_app"})
        self.assertEqual(self.asked, ["打开程序都允许"])
        self.assertEqual(self.gate("open_app", {}), (True, ALLOWED_BEFORE))
        self.gate("click", {"kind": "click", "target": "确定"})
        self.assertEqual(self.gate("click", {"kind": "click", "target": "下一步"}), (True, ALLOWED_BEFORE))
        self.gate("click", {"kind": "click", "target": "删除"})
        self.assertEqual(self.asked[-1], "")
        self.sb.cfg.permissions["batch"] = "allow"
        r = self.sb.gate_batch(self.a, "几步？", ["open_app", "click"], "", [{}, {"kind": "click", "target": "下一步"}])
        self.assertEqual(r, {"ok": True, "message": ALLOWED_BEFORE})
        self.sb.gate_batch(self.a, "几步？", ["open_app", "click"], "", [{}, {"kind": "click", "target": "删除"}])
        self.assertEqual(self.asked[-1], "")
        self.sb.gate_batch(self.a, "几步？", ["scroll", "type"], "", [{}, {"kind": "type", "text": "你好"}])
        self.assertEqual(self.asked[-1], "这几类都允许")
        self.assertEqual(self.gate("scroll", {}), (True, ALLOWED_BEFORE))

    def test_never_for_what_leaves_this_computer_or_changes_voice_claude(self):
        for action in ("send_to_session", "self_dev_apply", "update", "switch_model", "switch_provider", "persona_delete", "board_clear", "ok_use_delete",
                       "ok_use_kill", "ok_use_foreground"):
            self.assertIsNone(allowed.offer(action, {"kind": "x", "command": "dir"}, str(self.work)), action)


class WhereTests(unittest.TestCase):
    def offered(self, path, cwd):
        a = allowed.offer("native_write", change(path), str(cwd))
        return (a["kind"], a["what"]) if a else None

    def test_a_folder_that_holds_everything_is_not_covered_with_all_that_is_in_it(self):
        home = Path.home()
        docs = home / "Documents"
        norm = paths.real
        self.assertEqual(self.offered(docs / "a.md", home), ("folder", norm(str(docs))))
        self.assertEqual(self.offered(docs / "a.md", docs), ("folder", norm(str(docs))))
        self.assertEqual(self.offered(docs / "论文" / "a.md", docs / "论文"), ("tree", norm(str(docs / "论文"))))
        self.assertEqual(self.offered(home / "a.md", home), ("folder", norm(str(home))))
        self.assertEqual(self.offered("D:\\a.md", "D:\\"), ("folder", "d:\\"))
        given = [{"kind": "folder", "what": norm(str(docs))}]
        self.assertTrue(allowed.covers(given, "native_write", change(docs / "b.md")))
        self.assertFalse(allowed.covers(given, "native_write", change(docs / "论文" / "b.md")))
        self.assertFalse(allowed.covers([{"kind": "tree", "what": norm(str(docs / "论文"))}], "native_write", change(docs / "论文2" / "b.md")))

    def test_not_where_windows_and_the_programs_live(self):
        for var in ("SystemRoot", "ProgramFiles", "APPDATA", "LOCALAPPDATA"):
            folder = Path(os.environ[var]) / "Some"
            self.assertIsNone(self.offered(folder / "a.ini", folder), var)
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.offered(Path(t) / "a.md", t)[0], "tree")

    def test_not_for_voice_claude_itself(self):
        self.assertIsNone(self.offered(paths.REPO_DIR / "voiceclaude" / "text.py", paths.REPO_DIR))
        self.assertIsNone(self.offered(paths.HOME_DIR / "config.toml", paths.HOME_DIR))
        self.assertEqual(self.offered(paths.SCRATCH_DIR / "a.md", paths.SCRATCH_DIR)[0], "tree")

    def test_a_name_people_know(self):
        home = Path.home()
        for folder, name in (("Desktop", "桌面"), ("Documents", "文档"), ("Downloads", "下载")):
            self.assertEqual(allowed.offer("native_write", change(home / folder / "a.md"), str(home))["button"], f"「{name}」里的都允许")


class WordsTests(unittest.TestCase):
    def test_always(self):
        for t in ("以后都允许", "都允许", "可以，以后都不用问了", "这类都可以", "以后别再问了", "可以，这种的都允许吧", "以后发邮件都允许"):
            self.assertTrue(text.always(t), t)
            self.assertIs(text.typed_answer(t), True, t)
        for t in ("除了发邮件以后都不用问", "除了合同这些都可以", "合同以外的以后都允许", "都可以", "都允许吗？", "不要都允许", "以后再说", "别都允许", "不是都允许", "好的", "都允许的话会怎样"):
            self.assertFalse(text.always(t), t)

    def test_a_no_and_what_it_says_besides(self):
        for t in ("不行", "算了吧", "不用了谢谢", "嗯，不要", "先别", "no"):
            self.assertEqual(text.beyond_no(t), "", t)
        for t in ("不行，改成发给张三", "等一下，先告诉我里面有什么", "别删，移到回收站", "no, use the other one"):
            self.assertEqual(text.beyond_no(t), t)
        self.assertIs(text.typed_answer("不行，改成发给张三"), False)
        self.assertIsNone(text.typed_answer("改成发给张三"))

    def test_which_option(self):
        options = ["蓝色：稳重", "绿色", "深红（推荐）", "红"]
        one = {"第二个": 1, "选2": 1, "二": 1, "就第一个吧": 0, "蓝色": 0, "我要绿色的": 1, "深红": 2, "红": 3, "最后一个": 3, "用第三个方案": 2}
        for t, i in one.items():
            self.assertEqual((text.choice(t, options), text.choice(t, options, True)), ([i], [i]), t)
        for t, many in {"一和三": [0, 2], "1、3": [0, 2], "都要": [0, 1, 2, 3], "前两个": [0, 1]}.items():
            self.assertEqual((text.choice(t, options), text.choice(t, options, True)), ([], many), t)
        for t in ("第五个", "一个都不要", "不要蓝色", "随便", "我想要黄色", "选一个你觉得好的", "绿色那个，字再大一点，然后标题改成季度总结"):
            self.assertEqual((text.choice(t, options), text.choice(t, options, True)), ([], []), t)


if __name__ == "__main__":
    unittest.main()
