import asyncio
import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests import test_deletes
from voiceclaude import access, config, jobs, paths, records, self_dev, switchboard
from voiceclaude.line import WORKING, Unsent
from voiceclaude.projects import Project
from voiceclaude.switchboard import MANAGER, SCRATCH, Switchboard


class FakeSession:
    def __init__(self, line, resume):
        self.line, self.resume = line, resume
        self.model = "opus"
        self.provider = getattr(line, "provider", "claude")
        self.sent, self.calls = [], []

    def start(self):
        self.calls.append("start")
        self.line.on_session("ready", {"session_id": "sess-" + self.line.id})

    def send(self, text):
        self.sent.append(text)

    def interrupt(self):
        self.calls.append("interrupt")

    def close(self):
        self.calls.append("close")

    def kill(self):
        self.calls.append("kill")

    def restart(self, model=None, provider=None, fresh=False):
        self.calls.append(("restart", model) if provider is None and not fresh else ("restart", model, provider, fresh))
        if provider:
            self.provider = provider
        if model:
            self.model = model

    refuse_rewind = False

    def rewind_to(self, keep, drop, single=True):
        self.calls.append(("rewind_to", keep.get("last") or keep.get("codex_turn"), drop.get("prompt") or drop.get("codex_turn"), single))
        if self.refuse_rewind:
            raise RuntimeError("Claude Code 不接受这次撤回（那几轮里有没看到的内容）")

    dry_files = None  # what Claude Code's dry run reports as filesChanged (None: it does not say)

    still_after = None  # what a dry run right after a restore still reports (files that were not put back)

    def rewind_files(self, user_message_id, dry_run=False):
        self.calls.append(("rewind_files", user_message_id) + (("dry",) if dry_run else ()))
        if dry_run and getattr(self, "_restored", False):
            self._restored = False
            return {"ok": True, "error": "", "files": self.still_after or [], "skipped": 0}
        self._restored = not dry_run
        return {"ok": True, "error": "", "files": self.dry_files, "skipped": 0}


def project(name, cwd, key=None, aliases=(), session_id=""):
    return Project(key=key or cwd.lower(), name=name, display_name=name, cwd=cwd, aliases=list(aliases), session_id=session_id)


class SwitchboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name in ("HOME_DIR", "MANAGER_DIR", "MANAGER_LOG_DIR", "SCRATCH_DIR", "JOBS_DIR", "LINES_DIR"):
            mock.patch.object(paths, name, self.tmp / name.lower()).start()
        mock.patch.object(paths, "LINES_FILE", self.tmp / "lines.json").start()
        mock.patch.object(paths, "USAGE_FILE", self.tmp / "usage.json").start()
        mock.patch.object(paths, "PROJECTS_FILE", self.tmp / "projects.toml").start()
        mock.patch.object(paths, "AUTH_FILE", self.tmp / "auth.json").start()  # never the user's real key file
        from voiceclaude import access
        mock.patch.object(access, "check_reach", lambda pid, cfg=None: (True, "")).start()  # no network in tests
        mock.patch.object(switchboard, "config_save", lambda *a, **k: None).start()
        self.events = []
        self.forwarded = []
        self.clock = [1000.0]
        self.cfg = config.Config()
        self.cfg.max_lines = 2
        self.cfg.idle_minutes = 10
        (self.tmp / "atlas").mkdir()
        (self.tmp / "beacon").mkdir()
        (self.tmp / "bench").mkdir()
        self.projects = [project("Atlas", str(self.tmp / "atlas"), aliases=["服务器"], session_id="old-atlas"),
                         project("Beacon", str(self.tmp / "beacon")),
                         project("benchmarking", str(self.tmp / "bench"))]
        self.jobs = jobs.Jobs(self.tmp / "jobs", self.tmp / "jobs.json", lambda j: None, poll_seconds=0.2)
        self.jobs.load()
        self.sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                              forward=lambda p, d: (self.forwarded.append((p, d)), {"ok": True, "message": "前台做了"})[1],
                              session_factory=FakeSession, scan_projects=lambda: list(self.projects),
                              detect_access=lambda cmd: __import__("voiceclaude.access", fromlist=["x"]).AccessStatus(True, "subscription", "测试"),
                              now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3)
        self.sb.start()

    def tearDown(self):
        self.jobs.close()
        mock.patch.stopall()

    def notices(self):
        return [d["text"] for k, d in self.events if k == "notice"]

    def test_start_with_manager_emits_notice(self):
        self.assertEqual(self.sb.active_id, MANAGER)
        self.assertEqual(self.notices().count("我是总机，要去哪个项目？"), 1)
        self.assertEqual(set(self.sb.lines), {MANAGER})  # the scratch line is started on first use
        self.assertTrue(any(k == "line" and d["line"] == MANAGER and d["active"] for k, d in self.events))
        self.assertEqual(self.sb.greeting(), "我是总机，要去哪个项目？")

    def test_greets_and_accepts_words_before_claude_reports_ready(self):
        """Claude Code's init only arrives after the first message: never wait for it."""
        slow = []

        class SlowSession(FakeSession):
            def start(self):
                self.calls.append("start")
                slow.append(self)  # no 'ready' yet

        from voiceclaude import access
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=SlowSession,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "测试"))  # never the real machine's
        self.events.clear()
        sb.start()
        self.assertEqual(sb.greeting(), "我是总机，要去哪个项目？")
        self.assertEqual(self.notices().count("我是总机，要去哪个项目？"), 1)
        r = sb.say(MANAGER, "接我到 Atlas")
        self.assertTrue(r["ok"])
        self.assertEqual(slow[0].sent, ["接我到 Atlas"])  # written to stdin immediately
        slow[0].line.on_session("ready", {"session_id": "m"})
        self.assertEqual(self.notices().count("我是总机，要去哪个项目？"), 1)  # no second greeting on init

    def test_switch_to_project_resolves_and_announces(self):
        r = self.sb.switch_to_project("接我到 服务器")
        self.assertTrue(r["ok"], r)
        line = self.sb.active()
        self.assertEqual((line.kind, line.name), ("project", "Atlas"))
        self.assertEqual(line.session.resume, "old-atlas")  # resumes the voice app's own last session
        self.assertIn("接到Atlas项目", self.notices())
        self.assertEqual(self.sb.switch_to_project("服务器")["line"], line.id)  # same line again
        self.assertEqual(len([l for l in self.sb.lines.values() if l.kind == "project"]), 1)

    def test_manager_switch_to_asks_first(self):
        results = {}

        def worker():
            results["r"] = self.sb.control_request(MANAGER, "switch_to", {"project": "服务器"})
        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        ask = [d for k, d in self.events if k == "ask"][0]
        self.assertEqual((ask["question"], ask["line"], ask["background"]), ("要接到Atlas项目吗？", MANAGER, False))
        self.assertEqual(self.sb.active_id, MANAGER)  # nothing moved yet
        self.sb.answer(ask["request"], False)
        t.join(15)
        self.assertFalse(results["r"]["ok"])
        self.assertIn("没有同意", results["r"]["message"])
        self.assertEqual(self.sb.active_id, MANAGER)
        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(self._wait(lambda: len([d for k, d in self.events if k == "ask"]) == 2))
        self.sb.answer([d for k, d in self.events if k == "ask"][1]["request"], True)
        t.join(15)
        self.assertTrue(results["r"]["ok"])
        self.assertEqual(self.sb.active().name, "Atlas")
        self.assertIn("接到Atlas项目", self.notices())

    def test_ambiguous_and_unknown_project(self):
        self.projects.append(project("Atlas", str(self.tmp / "beacon"), key="other"))
        self.projects[-1].display_name = "Atlas（D 盘）"
        self.projects[0].display_name = "Atlas（E 盘）"
        self.sb.refresh_index()
        r = self.sb.switch_to_project("Atlas")
        self.assertFalse(r["ok"])
        self.assertIn("你指哪个", r["message"])
        self.assertEqual(len(r["candidates"]), 2)
        r = self.sb.switch_to_project("火星")
        self.assertFalse(r["ok"])
        self.assertIn("没有找到", r["message"])
        self.assertEqual(self.sb.active_id, MANAGER)

    def test_phrases(self):
        self.sb.switch_to_project("Beacon")
        line = self.sb.active()
        self.assertEqual(self.sb.phrase("background_mode")["spoken"], "现在没有在干活的线路。")
        self.sb.say(line.id, "干活")
        self.assertEqual(line.state, WORKING)
        r = self.sb.phrase("background_mode")
        self.assertIn("在后台继续", r["spoken"])
        self.assertEqual(self.sb.active_id, MANAGER)
        self.assertEqual(line.state, WORKING)  # not interrupted
        self.assertEqual(self.sb.phrase("scratch")["ok"], True)
        self.assertEqual(self.sb.active_id, SCRATCH)
        self.assertEqual(self.sb.phrase("back_to_manager")["spoken"], "")  # announced through a notice instead
        self.assertIn("好，回到总机。", self.notices())
        r = self.sb.phrase("shutdown_daemon")  # Beacon is mid-turn: asked out loud, not cut off
        self.assertFalse(r.get("shutdown"))
        self.assertTrue(self._wait(lambda: any(k == "ask" and d["action"] == "shutdown"
                                               and d["question"] == "Beacon还在做事，要关掉后台服务吗？" for k, d in self.events)))
        self.assertTrue(self._wait(lambda: "没有关掉后台服务。" in self.notices()))  # nobody answered: it stays up
        self.assertIn("Beacon在干活", self.sb.phrase("background_status")["spoken"])

    def test_return_summary_after_background_work(self):
        self.sb.switch_to_project("Beacon")
        line = self.sb.active()
        self.sb.say(line.id, "干活")
        self.sb.phrase("back_to_manager")
        line.on_session("text", "都跑完了。")
        line.on_session("done", {"status": "ok", "message": "都跑完了。"})
        self.assertNotIn("Beacon问你", "".join(self.notices()))  # a plain report waits in the mailbox
        self.sb.switch_to_project("Beacon")
        self.assertIn("你不在的时候，Beacon说：都跑完了", self.notices())
        self.assertEqual(line.unread(), [])

    def test_background_line_question_interrupts(self):
        self.sb.switch_to_project("Beacon")
        line = self.sb.active()
        self.sb.say(line.id, "干活")
        self.sb.phrase("back_to_manager")
        line.on_session("done", {"status": "ok", "message": "要不要继续？"})
        self.assertIn("Beacon问你：要不要继续", self.notices())

    def test_eviction_exceptions(self):
        self.sb.switch_to_project("Atlas")
        atlas = self.sb.active()
        self.sb.say(atlas.id, "干活")  # busy: must survive
        self.sb.switch_to_project("Beacon")
        tp = self.sb.active()
        self.clock[0] += 5
        r = self.sb.switch_to_project("benchmarking")  # max_lines = 2: someone has to go
        self.assertTrue(r["ok"])
        self.assertNotEqual(atlas.state, "closed")
        self.assertEqual(tp.state, "closed")  # idle and not active -> evicted
        self.clock[0] += 11 * 60
        self.sb.tick()
        self.assertNotEqual(atlas.state, "closed")  # still working
        atlas.on_session("done", {"status": "ok", "message": "好了。"})
        self.sb.tick()
        self.assertNotEqual(atlas.state, "closed")  # unread mail protects it
        atlas.mark_read()
        self.sb.tick()
        self.assertEqual(atlas.state, "closed")

    def test_ask_queue_one_at_a_time_and_answer(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        results = {}

        def worker(name):
            results[name] = self.sb.control_request(line.id, "ask", {"action": "open_app", "question": f"{name}，可以吗？"})
        t1 = threading.Thread(target=worker, args=("甲",))
        t1.start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        t2 = threading.Thread(target=worker, args=("乙",))
        t2.start()
        asks = [d for k, d in self.events if k == "ask"]
        self.assertEqual(len(asks), 1)  # 乙 waits until 甲 is answered
        self.sb.answer(asks[0]["request"], True)
        t1.join(15)
        self.assertTrue(results["甲"]["ok"])
        self.assertTrue(self._wait(lambda: len([d for k, d in self.events if k == "ask"]) == 2))
        second = [d for k, d in self.events if k == "ask"][1]
        self.sb.answer(second["request"], False)
        t2.join(15)
        self.assertFalse(results["乙"]["ok"])
        self.assertIn("没有同意", results["乙"]["message"])

    def test_ask_without_frontend_times_out(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        r = self.sb.control_request(line.id, "ask", {"action": "click", "question": "点一下，可以吗？"})
        self.assertFalse(r["ok"])
        self.assertTrue(any(m["text"].startswith("申请没人回答") for m in line.mailbox))

    def test_desktop_action_from_background_line_refused(self):
        self.sb.switch_to_project("Atlas")
        atlas = self.sb.active()
        self.sb.phrase("back_to_manager")
        r = self.sb.control_request(atlas.id, "ask", {"action": "click", "question": "点一下，可以吗？"})
        self.assertFalse(r["ok"])
        self.assertIn("不在前台", r["message"])
        self.assertFalse(any(k == "ask" for k, d in self.events))
        r = self.sb.control_request(atlas.id, "ask", {"action": "batch", "actions": ["open_app", "type"], "question": "q"})
        self.assertIn("不在前台", r["message"])

    def test_table_allow_and_deny(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["scroll"] = "allow"
        self.cfg.permissions["screenshot"] = "deny"
        self.assertTrue(self.sb.control_request(line.id, "ask", {"action": "scroll", "question": "q"})["ok"])
        r = self.sb.control_request(line.id, "ask", {"action": "screenshot", "question": "q"})
        self.assertIn("禁止", r["message"])
        self.assertFalse(any(k == "ask" for k, d in self.events))

    def test_files_of_the_copy_it_changes_itself_in_are_not_asked_about(self):
        """Changing voice-claude is asked about once, when it is applied. A 禁止 in the table still counts."""
        self.sb.switch_to_project("Atlas")
        line, copy = self.sb.active(), self_dev.self_dev_dir() / "worktree"

        def gate(*names):
            return self.sb.gate(line.id, "native_write", "改？", "", {"changes": [{"kind": "update", "path": str(copy / n)} for n in names]})
        with mock.patch.object(self.sb, "ask_frontend", return_value=switchboard.Answer(False)) as ask:
            self.assertEqual(gate("voiceclaude/text.py", "tests/test_text.py"), (True, ""))
            ask.assert_not_called()
            for names in (("../state.json",), ("voiceclaude/text.py", "../../config.toml"), (".git",), ()):
                self.assertFalse(gate(*names)[0], names)
            self.assertEqual(ask.call_count, 4)
            self.cfg.permissions["native_write"] = "deny"
            self.assertIn("禁止", gate("voiceclaude/text.py")[1])

    def test_frontend_requests_are_forwarded(self):
        r = self.sb.control_request(MANAGER, "set_font_size", {"size": 14})
        self.assertEqual(r["message"], "前台做了")
        self.assertEqual(self.forwarded, [("set_font_size", {"size": 14})])

    def test_run_in_background_and_status(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["background_job"] = "allow"
        r = self.sb.control_request(line.id, "run_in_background", {"command": "echo ok", "note": "试一下"})
        self.assertTrue(r["ok"], r)
        jid = r["job"]
        self.assertTrue(self._wait(lambda: self.jobs.get(jid).state == "done", 10))
        self.sb.on_job_change(self.jobs.get(jid))
        self.assertIn("做完了", self.sb.control_request(line.id, "job_status", {"id": jid})["message"])
        self.assertIn("试一下", self.sb.background_status_text())
        self.assertFalse(self.sb.control_request(line.id, "run_in_background", {"command": ""})["ok"])

    def test_a_failed_job_announced_on_the_line_in_front_is_read(self):
        """The window counts unread as "not idle": what was just said out loud must not stay unread."""
        from types import SimpleNamespace
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        mock.patch.object(self.jobs, "tail", lambda *a: "").start()
        job = SimpleNamespace(id="j1", state="failed", note="编译", line=line.id, spoken="后台任务 j1（编译）失败了。")
        self.sb.on_job_change(job)
        self.assertIn("后台任务 j1（编译）失败了。", self.notices())
        self.assertEqual(line.unread(), [])
        self.sb.switch_to_project("Beacon")  # Atlas is in the background now: its failure waits for the user
        self.sb.on_job_change(job)
        self.assertEqual([m["text"] for m in line.unread()], ["后台任务 j1（编译）失败了。"])

    def test_remember_alias_and_list(self):
        r = self.sb.control_request(MANAGER, "remember_alias", {"alias": "基准", "project": "benchmarking"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(Path(paths.PROJECTS_FILE).exists(), True)
        self.assertIn("Atlas", self.sb.control_request(MANAGER, "list_projects", {})["message"])

    def test_a_saved_codex_thread_is_not_given_to_claude_code(self):
        """The user's case: the project last ran on GPT (Codex); now the default is a Claude Code engine."""
        self.projects[0].session_id, self.projects[0].session_engine = "01a166ba-23fd-7603-bdf4-1df493071b07", "codex"
        self.sb.index = self.sb.scan_projects()
        self.sb.switch_to_project("Atlas")
        self.assertEqual(self.sb.active().session.resume, "")  # a new conversation, not claude --resume <codex id>
        self.sb.switch_to_project("Beacon")
        import json
        self.sb._close_line(self.sb.active(), "test")
        data = json.loads(paths.LINES_FILE.read_text("utf-8"))
        data[self.projects[1].key] = {"session_id": "3f2b6c1e-8d4a-4b7e-9c21-5a6d7e8f9012", "engine": "claude"}
        paths.LINES_FILE.write_text(json.dumps(data), "utf-8")
        self.sb.switch_to_project("Beacon")
        self.assertEqual(self.sb.active().session.resume, "3f2b6c1e-8d4a-4b7e-9c21-5a6d7e8f9012")  # its own engine's conversation is continued

    def test_saved_lines_record_the_engine_and_provider(self):
        self.sb.switch_to_project("Atlas")  # FakeSession reports ready with a session id
        import json
        rec = json.loads(paths.LINES_FILE.read_text("utf-8"))[self.projects[0].key]
        self.assertEqual((rec["engine"], rec["provider"]), ("claude", "claude"))

    def test_a_conversation_that_does_not_resume_starts_fresh_with_the_waiting_words(self):
        """claude --resume <id> says "No conversation found" and exits: forget the id, start a new conversation,
        give it the words the user said, and never leave the window on 思考中."""
        import json

        class NoResume(FakeSession):
            def start(self):
                self.calls.append("start")  # no "ready": a resumed process never accepted anything
        self.sb.session_factory = NoResume  # Atlas was saved with the conversation "old-atlas"
        paths.LINES_FILE.write_text(json.dumps({self.projects[0].key: {"session_id": "old-atlas"}}), "utf-8")
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertEqual(line.started_resume, "old-atlas")
        self.sb.say(line.id, "打开记事本")
        self.events.clear()
        line.session.resume_failed = True  # what claude's stderr said
        line.on_session("exit", 1)
        self.assertIn(("restart", None, None, True), line.session.calls)
        self.assertEqual(line.session.sent[-2:], ["打开记事本", "打开记事本"])  # sent again, to the new conversation
        self.assertIn("Atlas接不上上次的对话，对话重新开始。", self.notices())
        self.assertFalse(any(k == "done" for k, d in self.events))  # the turn goes on in the new conversation
        self.assertNotIn(self.projects[0].key, json.loads(paths.LINES_FILE.read_text("utf-8")))  # the id is forgotten
        self.assertEqual(line.started_resume, "")
        line.on_session("exit", 1)  # dies again: no second fresh start, the turn ends instead
        self.assertEqual(line.session.calls.count(("restart", None, None, True)), 1)
        self.assertTrue(any(k == "done" and d["status"] == "error" for k, d in self.events))

    def test_a_process_exit_mid_turn_ends_the_turn_and_the_next_words_reconnect(self):
        self.sb.switch_to_project("Beacon")  # no saved conversation
        line = self.sb.active()
        turn = self.sb.say(line.id, "x")["turn"]
        self.events.clear()
        line.on_session("exit", 1)
        self.assertEqual(line.state, switchboard.DEAD)
        self.assertIn({"line": line.id, "turn": turn, "status": "error", "last": "程序退出了"}, [d for k, d in self.events if k == "done"])
        self.assertIn("Beacon的程序退出了，下次说话时会重新连接。", self.notices())
        self.assertNotIn(("restart", None, None, True), line.session.calls)  # nothing to resume: no fresh-start path
        r = self.sb.say(line.id, "y")
        self.assertTrue(r["ok"], r)
        self.assertIn(("restart", None), line.session.calls)  # continues its own conversation
        self.assertEqual(line.session.sent[-1], "y")
        self.assertIn("Beacon已重新连接", self.notices())
        self.sb.switch_to_project("Atlas")
        idle = self.sb.active()
        self.events.clear()
        idle.on_session("exit", 1)  # an idle line: no turn to end
        self.assertFalse(any(k == "done" for k, d in self.events))

    def _turn(self, line, text, n, files=()):
        """One user turn as the engine reports it: the prompt's uuid p<n>, the last entry a<n>, files written."""
        r = self.sb.say(line.id, text)
        line.on_session("mark", {"prompt": f"p{n}", "last": f"p{n}", "codex_turn": f"turn-{n}"})  # either engine's ids
        for f in files:
            line.on_session("tool", {"name": "Write", "input": {"file_path": f}})
        line.on_session("mark", {"last": f"a{n}"})
        line.on_session("done", {"status": "ok", "message": "好。"})
        return r["turn"]

    def test_rewind_by_steps_and_by_turn(self):
        self.projects[0].session_id = ""  # a new conversation: the record reaches its first sentence
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        t1, t2, t3 = self._turn(line, "一", 1), self._turn(line, "二", 2), self._turn(line, "打开记事本输入hello然后另存为", 3)
        self.assertTrue(t1.startswith("t") and len({t1, t2, t3}) == 3)  # say's reply carries a stable id per message
        self.events.clear()
        r = self.sb.rewind(line.id, steps=1)
        self.assertEqual(r, {"ok": True, "message": "撤回到「打开记事本输入hello……」之前。", "text": "打开记事本输入hello然后另存为",
                             "files_restored": 0, "heard": ""})
        self.assertIn(("rewind_to", "a2", "p3", True), line.session.calls)  # keep turn 2's last entry, drop turn 3's prompt
        self.assertIn(("rewound", {"line": line.id, "turn": t3, "text": "打开记事本输入hello然后另存为"}), self.events)
        self.assertEqual([e["turn"] for e in line.turn_log], [t1, t2])
        r = self.sb.rewind("", turn=t1)  # "" = the active line; the first turn: nothing to keep, a new conversation
        self.assertEqual((r["ok"], r["text"]), (True, "一"))
        self.assertIn(("restart", None, None, True), line.session.calls)
        self.assertEqual(line.turn_log, [])
        self.assertEqual(self.sb.rewind(line.id)["message"], "没有可以撤回的话。")
        self.assertFalse(self.sb.rewind(line.id, turn="t-unknown")["ok"])
        t4, t5 = self._turn(line, "四", 4), self._turn(line, "五", 5)
        r = self.sb.rewind(line.id, steps=5)  # more steps than turns: back to the start
        self.assertEqual((r["ok"], r["text"]), (True, "四"))

    def test_what_is_still_to_be_told_after_a_rewind(self):
        """What was put right in a sentence that stays, and what is remembered of the user; not what was about the turns that are gone."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        t1, t2, t3 = self._turn(line, "找裴听兰", 1), self._turn(line, "找陈功", 2), self._turn(line, "写一段", 3)
        self.sb.fix_words(line.id, t1, "找裴听澜")
        self.sb.fix_words(line.id, t2, "找陈工")
        line.pending_note += "\n（关于用户的记忆变了：记住了：\n- 喝茶（不加糖）\n- 早睡）\n（说明：a.txt 已改回到「写一段」之前的样子，但对话没有撤回。）"
        self.assertTrue(self.sb.rewind(line.id, turn=t2)["ok"])
        self.assertEqual(line.pending_note, "（用户改正了语音认错的一句话，原话是：「找裴听澜」）\n（关于用户的记忆变了：记住了：\n- 喝茶（不加糖）\n- 早睡）")

    def test_rewind_over_two_turns_then_one_more(self):
        """The end-to-end case: 记住暗号：苹果 / write a file / 暗号改成：香蕉, rewound to before the second. Two turns go,
        so the guard that checks for ONE dropped turn is not asked for; afterwards another rewind still works."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        t1 = self._turn(line, "记住暗号：苹果", 1)
        t2 = self._turn(line, "用 Write 工具写 note.txt", 2)
        self._turn(line, "暗号改成：香蕉", 3)
        r = self.sb.rewind(line.id, turn=t2)
        self.assertTrue(r["ok"], r)
        self.assertIn(("rewind_to", "a1", "p2", False), line.session.calls)  # more than one turn: no drops-turn guard
        self.assertEqual([e["turn"] for e in line.turn_log], [t1])
        self._turn(line, "刚才的暗号是什么？", 4)
        r = self.sb.rewind(line.id, steps=1)  # the turn record is consistent: the next rewind finds its place
        self.assertTrue(r["ok"], r)
        self.assertIn(("rewind_to", "a1", "p4", True), line.session.calls)

    def test_a_refused_rewind_leaves_the_conversation_and_the_record_as_they_were(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self._turn(line, "二", 2)
        before = [e["turn"] for e in line.turn_log]
        line.session.refuse_rewind = True
        self.events.clear()
        r = self.sb.rewind(line.id)
        self.assertEqual((r["ok"], r["message"]), (False, "撤回没成功：Claude Code 不接受这次撤回（那几轮里有没看到的内容）。对话保持原样。"))
        self.assertEqual([e["turn"] for e in line.turn_log], before)
        self.assertFalse(any(k == "rewound" for k, d in self.events))
        line.session.refuse_rewind = False
        self.assertTrue(self.sb.rewind(line.id)["ok"])  # nothing broken: the next one works

    def test_documents_on_a_claude_line_are_asked_about_shown_and_taken_back(self):
        """Claude Code has no way to read or write Word and Excel: our tool server offers the native engine's."""
        from voiceclaude import documents
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        f = Path(line.cwd) / "合同.docx"
        f.write_bytes(documents.made(f, "租金 3000 元。"))
        was, asked = f.read_bytes(), []

        def ask(action, question, detail="", facts=None):
            asked.append((action, question, detail))
            return True, ""
        self.sb.say(line.id, "改一下租金")
        self.assertIn("租金 3000 元。", self.sb.control_request(line.id, "read_document", {"path": "合同.docx"})["message"])
        self.assertIn("用你自己", self.sb.control_request(line.id, "read_document", {"path": "a.py"})["message"])
        with mock.patch.object(self.sb, "gate", lambda lid, *a: ask(*a)):
            for old, new in (("3000", "3500"), ("元", "块")):
                r = self.sb.control_request(line.id, "edit_document", {"path": "合同.docx", "old_text": old, "new_text": new})
                self.assertTrue(r["ok"], r)
        self.assertEqual([a[0] for a in asked], ["native_write"])  # once for this file in this turn
        self.assertIn("+租金 3500 元。", asked[0][2])
        self.assertEqual([d["path"] for k, d in self.events if k == "diff"], [str(f)] * 2)
        self.assertIn("租金 3500 块。", documents.text(f))
        line.on_session("mark", {"prompt": "p1", "last": "a1"})
        line.on_session("done", {"status": "ok", "message": "改好了"})
        results = {}
        t = threading.Thread(target=lambda: results.update(r=self.sb.rewind(line.id)))
        t.start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, _ in self.events)))
        q = [d for k, d in self.events if k == "ask"][-1]
        self.assertEqual((q["action"], q["question"]), ("rewind_files", "这几轮改过 合同.docx，要一起改回去吗？"))
        self.sb.answer(q["request"], True)
        t.join(15)
        self.assertTrue(results["r"]["ok"], results)
        self.assertEqual((f.read_bytes(), results["r"]["files_restored"]), (was, 1))

    def test_a_chart_into_an_excel_file_on_a_claude_line(self):
        from voiceclaude import documents
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line, asked = self.sb.active(), []
        f = Path(line.cwd) / "销售.xlsx"
        f.write_bytes(documents.made(f, "| 店 | 销售额 |\n|---|---|\n| 甲 | 3 |\n| 乙 | 5 |\n"))
        was = f.read_bytes()
        self.sb.say(line.id, "加个柱状图")
        with mock.patch.object(self.sb, "gate", lambda lid, *a: (asked.append(a[1]), (True, ""))[1]):
            r = self.sb.control_request(line.id, "edit_sheet", {"path": "销售.xlsx", "cells": {}, "charts": "图表：雷达图"})
            self.assertEqual((r["ok"], f.read_bytes(), asked), (False, was, []))
            self.assertIn("没有改 销售.xlsx：「图表：雷达图」：雷达图还画不了", r["message"])
            r = self.sb.control_request(line.id, "edit_sheet", {"path": "销售.xlsx", "cells": {}, "charts": ["图表：柱形图，标题：各店"]})
        self.assertTrue(r["ok"], r)
        self.assertEqual(asked, ["要修改 销售.xlsx：在表「Sheet1」里加柱形图「各店」，可以吗？"])
        self.assertIn("图表：柱形图，标题：各店", documents.text(f))

    def test_charts_in_word_and_slides_on_a_claude_line(self):
        """With a table there, and with the numbers taken from an Excel file in the folder that the conversation works in: the same line for Claude Code and Codex as for the native engine."""
        from voiceclaude import documents
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        (Path(line.cwd) / "数").mkdir()
        (Path(line.cwd) / "数/销售.xlsx").write_bytes(documents.made(Path("销售.xlsx"), "# 五月\n\n| 店 | 销售额 |\n|---|---|\n| 甲 | 2 |\n| 乙 | 4 |\n\n# 六月\n\n| 店 | 销售额 |\n|---|---|\n| 甲 | 3 |\n| 乙 | 5 |\n"))
        self.sb.say(line.id, "写个月报，配张图")
        for name in ("月报.docx", "月报.pptx"):
            r = self.sb.control_request(line.id, "write_document", {"path": f"报告/{name}", "content": "## 一\n\n| 店 | 客流 |\n|---|---|\n| 甲 | 7 |\n| 乙 | 9 |\n\n图表：条形图\n\n## 二\n\n图表：柱形图，文件：数/销售.xlsx，表：六月\n"})
            self.assertTrue(r["ok"], r)
            self.assertIn("数取自「销售.xlsx」的表「六月」A1:B3", r["message"])
            self.assertIn("图里的数是从 Excel 抄过来的，那份 Excel 以后改了，图不会跟着变", r["message"])
            text = self.sb.control_request(line.id, "read_document", {"path": f"报告/{name}"})["message"]
            self.assertIn("条形图", text)
            self.assertRegex(text, r"\| 甲 \| 3 \|[^#]*\| 乙 \| 5 \|[^#]*图表：柱形图")
        r = self.sb.control_request(line.id, "write_document", {"path": "报告/季报.docx", "content": "图表：柱形图，文件：销售.xlsx\n"})
        self.assertFalse(r["ok"])
        self.assertIn("没有写：「图表：柱形图，文件：销售.xlsx」：没有找到「销售.xlsx」。", r["message"])
        self.assertFalse((Path(line.cwd) / "报告/季报.docx").exists())

    def test_charts_into_word_and_slides_that_are_there_on_a_claude_line(self):
        """Asked about once, by the name of the chart and its place; what cannot be drawn changes nothing."""
        from voiceclaude import documents
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        self.sb.say(line.id, "配张图")
        for name, place, ask, told in (("月报.docx", "「费用」后面", "加柱形图「各店客流」", "在「费用」这一节的最后"), ("月报.pptx", "第 2 页", "在第 2 页加柱形图「各店客流」", "在第 2 页"),
                                       ("周报.pptx", "第 1 页后面新开一页", "新开第 2 页，放柱形图「各店客流」", "新开了第 2 页放图表，后面的页往后顺延")):
            f, asked = Path(line.cwd) / name, []
            f.write_bytes(documents.made(f, "## 各店\n\n| 店 | 客流 |\n|---|---|\n| 甲 | 7 |\n| 乙 | 9 |\n\n## 费用\n\n开支不大。\n"))
            was = f.read_bytes()
            with mock.patch.object(self.sb, "gate", lambda lid, *a, asked=asked: (asked.append(a[1]), (True, ""))[1]):
                r = self.sb.control_request(line.id, "edit_document", {"path": name, "charts": "图表：雷达图"})
                self.assertEqual((r["ok"], f.read_bytes(), asked), (False, was, []))
                self.assertIn("雷达图还画不了", r["message"])
                r = self.sb.control_request(line.id, "edit_document", {"path": name, "charts": [f"图表：柱形图，标题：各店客流，位置：{place}"]})
            self.assertTrue(r["ok"], r)
            self.assertEqual(asked, [f"要修改 {name}：{ask}，可以吗？"])
            self.assertIn(told, r["message"])
            self.assertRegex(documents.text(f), r"图表：柱形图")

    def test_charts_that_are_there_on_a_claude_line(self):
        """Another kind, another title, gone: the same line as for the native engine, asked about once."""
        from voiceclaude import documents
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        self.sb.say(line.id, "改一下图")
        for name, tool, said, ask, there in (("月报.docx", "edit_document", ["改图：各店客流，换成条形图，标题：客流"], "柱形图「各店客流」换成条形图「客流」", "条形图"), ("月报.pptx", "edit_document", "把第 1 页的图换成折线图", "第 1 页的柱形图「各店客流」换成折线图", "折线图"),
                                             ("月报.xlsx", "edit_sheet", {"删图": "各店客流"}, "删掉柱形图「各店客流」", "")):
            f, asked = Path(line.cwd) / name, []
            f.write_bytes(documents.made(f, "## 各店\n\n| 店 | 客流 |\n|---|---|\n| 甲 | 7 |\n| 乙 | 9 |\n\n图表：柱形图，标题：各店客流\n", []))
            was = f.read_bytes()
            with mock.patch.object(self.sb, "gate", lambda lid, *a, asked=asked: (asked.append(a[1]), (True, ""))[1]):
                r = self.sb.control_request(line.id, tool, {"path": name, "charts": "改图：第 2 张图，换成折线图"})
                self.assertEqual((r["ok"], f.read_bytes(), asked), (False, was, []))
                self.assertIn("没有第 2 张图。文件里有 1 张图：第 1 张图在", r["message"])
                r = self.sb.control_request(line.id, tool, {"path": name, "charts": said})
            self.assertTrue(r["ok"], r)
            self.assertEqual(asked, [f"要修改 {name}：{ask}，可以吗？"])
            self.assertEqual([k for k in ("柱形图", "条形图", "折线图") if k in documents.text(f)], [there] * bool(there))

    def test_words_that_are_json_stay_words(self):
        """[1] is a mark in a paper, not a list; and nothing is nothing."""
        from voiceclaude import mcp_server
        for args in (("[1]", "[2]"), ("见文献", "[2025]"), ("{}", "null"), ("true", "12"), ("[1]", ""), (None, None)):
            with mock.patch.object(mcp_server, "call", return_value="好了") as call:
                asyncio.run(mcp_server.server.call_tool("edit_document", {"path": "a.docx", "old_text": args[0], "new_text": args[1]}))
            self.assertEqual((call.call_args.kwargs["old_text"], call.call_args.kwargs["new_text"]), args)

    def test_moving_files_on_a_claude_line(self):
        """Claude Code's Bash moves files so that nobody knows where they were: our tool server has move_files for it too."""
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        there = lambda: sorted(str(p.relative_to(line.cwd)).replace("\\", "/") for p in Path(line.cwd).rglob("*") if p.is_file())  # noqa: E731
        for n in ("a.jpg", "b.jpg", "c.txt"):
            (Path(line.cwd) / n).write_text(n, "utf-8")
        asked = []

        def answering(yes=True):
            self.assertTrue(self._wait(lambda: len([k for k, _ in self.events if k == "ask"]) > len(asked)))
            asked.append([d for k, d in self.events if k == "ask"][-1])
            self.sb.answer(asked[-1]["request"], yes)

        def do(path, data, yes=True):
            t = threading.Thread(target=answering, args=(yes,), daemon=True)
            t.start()
            r = self.sb.control_request(line.id, path, data)
            t.join(15)
            return r
        self.sb.say(line.id, "整理一下")
        rules = [{"files": "图片", "to": "图片"}]
        self.assertIn("还没有动", self.sb.control_request(line.id, "move_files", {"path": ".", "rules": rules, "dry_run": True})["message"])
        self.assertFalse(do("move_files", {"path": ".", "rules": rules}, yes=False)["ok"])
        self.assertEqual(there(), ["a.jpg", "b.jpg", "c.txt"])
        r = do("move_files", {"path": ".", "rules": rules, "recursive": False, "sort": "name", "dry_run": False})
        self.assertTrue(r["ok"], r)
        self.assertEqual(there(), ["c.txt", "图片/a.jpg", "图片/b.jpg"])
        self.assertEqual([(a["action"], a["question"]) for a in asked], [("move_files", "要把「%s」里的 2 个文件移到里面的「图片」，可以吗？" % Path(line.cwd).name)] * 2)
        self.assertEqual([(d["action"], d["name"]) for k, d in self.events if k == "diff"], [("move", "移动 2 个文件")])
        # Claude Code changes one of them where it is now, and the sentence is taken back: first its content, then its place
        a = os.path.join(line.cwd, "图片", "a.jpg")
        line.on_session("mark", {"prompt": "p1", "last": "p1"})
        line.on_session("tool", {"name": "Edit", "input": {"file_path": a}})
        line.on_session("mark", {"last": "a1"})
        line.on_session("done", {"status": "ok", "message": "好了"})
        line.session.dry_files, was = [a], []
        real = line.session.rewind_files
        line.session.rewind_files = lambda p, dry_run=False: (None if dry_run else was.append(there()), real(p, dry_run))[1]
        t = threading.Thread(target=answering, daemon=True)
        t.start()
        r = self.sb.rewind(line.id)
        t.join(15)
        self.assertTrue(r["ok"], r)
        self.assertEqual((was, there()), ([["c.txt", "图片/a.jpg", "图片/b.jpg"]], ["a.jpg", "b.jpg", "c.txt"]))
        self.assertEqual(asked[-1]["question"], "这几轮动过 a.jpg、b.jpg，改过 a.jpg，要一起恢复原样吗？")
        self.assertIn("a.jpg、b.jpg 放回了原处。", r["message"])
        # stopped while the question is up: nothing is moved
        self.sb.say(line.id, "再来")
        t = threading.Thread(target=lambda: (self._wait(lambda: len([k for k, _ in self.events if k == "ask"]) > len(asked)), self.sb.interrupt(line.id)), daemon=True)
        t.start()
        self.assertFalse(self.sb.control_request(line.id, "move_files", {"path": ".", "rules": rules})["ok"])
        t.join(15)
        self.assertEqual(there(), ["a.jpg", "b.jpg", "c.txt"])

    def test_deleting_files_on_a_claude_line(self):
        """Our tool server has it for the engines with file tools of their own; a command that deletes would be the end of the file."""
        place = test_deletes.bin_in(self, Path(self.tmp))
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        there = lambda: sorted(str(p.relative_to(line.cwd)).replace("\\", "/") for p in Path(line.cwd).rglob("*") if p.is_file())  # noqa: E731
        for n in ("a.log", "b.log", "c.txt"):
            (Path(line.cwd) / n).write_text(n, "utf-8")
        self.sb.cfg.transparent = True
        self.sb.say(line.id, "清一下")

        def do(yes, **data):
            had = len([k for k, _ in self.events if k == "ask"])
            t = threading.Thread(target=lambda: (self._wait(lambda: len([k for k, _ in self.events if k == "ask"]) > had),
                                                 self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], yes)), daemon=True)
            t.start()
            r = self.sb.control_request(line.id, "delete_files", {"path": ".", "skip": "", "dates": "", "recursive": False, "dry_run": False, **data})
            t.join(15)
            return r
        self.assertFalse(do(False, files="*.log")["ok"])
        self.assertEqual(there(), ["a.log", "b.log", "c.txt"])
        r = do(True, files=["a.log", "b.log"])  # as a list, which the tool takes too
        self.assertTrue(r["ok"], r)
        self.assertEqual((there(), len(list(place.iterdir()))), (["c.txt"], 4))
        self.assertEqual({(d["action"], d["question"]) for k, d in self.events if k == "ask"}, {("delete_files", "要把「%s」里的 2 个文件放进回收站，可以吗？" % Path(line.cwd).name)})
        self.assertEqual([(d["action"], d["name"]) for k, d in self.events if k == "diff"], [("move", "删除 2 个文件")])
        self.assertTrue(self.sb.roll_back_files(line.id, what="deleted")["ok"])
        self.assertEqual((there(), list(place.iterdir())), (["a.log", "b.log", "c.txt"], []))

    def test_claude_codes_own_way_back_beside_moved_files(self):
        """It goes by the path: what a file held before its first change is written where the file was then. By now another one
        may be there, one of yours that was given its old name back."""
        self.projects[0].session_id = ""
        self.sb.switch_to_project("服务器")
        line = self.sb.active()
        top = Path(line.cwd)
        self.sb.cfg.transparent = True
        there = lambda: {str(p.relative_to(top)).replace("\\", "/"): p.read_text("utf-8") for p in top.rglob("*") if p.is_file()}  # noqa: E731
        held = {}  # what Claude Code keeps: path -> what was there before it first wrote there

        def rewind_files(prompt, dry_run=False):
            now = {p: p.read_text("utf-8") if p.is_file() else None for p in held}
            for p, was in held.items() if not dry_run else ():
                p.unlink(missing_ok=True) if was is None else p.write_text(was, "utf-8")
            return {"ok": True, "error": "", "files": [str(p) for p in held if now[p] != held[p]], "skipped": 0}
        line.session.rewind_files = rewind_files

        def edit(name, text):
            held.setdefault(top / name, (top / name).read_text("utf-8") if (top / name).is_file() else None)
            line.on_session("tool", {"name": "Edit", "input": {"file_path": str(top / name)}})
            (top / name).write_text(text, "utf-8")

        def move(*rules):
            r = self.sb.control_request(line.id, "move_files", {"path": ".", "rules": list(rules)})
            self.assertTrue(r["ok"], r)

        def rename(a, b):
            return {"files": a, "rename": b}
        old, new = {"files": "报告.txt", "to": "归档"}, "归档/报告.txt"
        cases = {
            "the draft takes the report's name": lambda: (move(rename("报告.txt", "报告-旧"), rename("草稿.txt", "报告")), edit("报告.txt", "改了标题")),
            "changed, then put into a folder": lambda: (edit("报告.txt", "改过"), move({"files": "报告.txt", "to": "去"})),
            "changed at two places": lambda: (edit("报告.txt", "一"), move({"files": "报告.txt", "to": "去"}), edit("去/报告.txt", "二")),
            "a new one where the old one was": lambda: (move(old), edit("报告.txt", "全新的"), edit("草稿.txt", "改过")),
            "and gone again": lambda: (move(old), edit("报告.txt", "全新的"), (top / "报告.txt").unlink(), edit("草稿.txt", "改过")),
            "changed in a folder that was renamed": lambda: (move(old), edit(new, "改过"), move({"files": "归档", "rename": "旧的"})),
        }
        for n, (what, work) in enumerate(cases.items()):
            for back_first in (False, True):
                with self.subTest(what, back_first=back_first):
                    held.clear()
                    for name in ("报告.txt", "草稿.txt"):
                        (top / name).write_text(f"用户的{name}", "utf-8")
                    before = there()
                    self.sb.say(line.id, what)
                    line.on_session("mark", {"prompt": f"p{n}{back_first}", "last": "a"})
                    work()
                    line.on_session("done", {"status": "ok", "message": "好了"})
                    if back_first and "gone again" not in what:
                        self.sb.roll_back_files(line.id)
                    threading.Thread(target=lambda: (self._wait(lambda: self.sb.pending), self.sb.answer(next(iter(self.sb.pending)), True)), daemon=True).start()
                    self.assertTrue(self.sb.rewind(line.id)["ok"])
                    self.assertEqual({k: v for k, v in there().items() if v}, before)

    def test_a_rewind_asks_apart_about_what_you_may_have_saved(self):
        """A table that voice-claude's own tool has changed for Claude Code, twice, and that you have saved in between."""
        self.projects[0].session_id = ""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        a, b = Path(line.cwd) / "费用.csv", Path(line.cwd) / "名单.csv"
        q1, q2 = "这几轮改过 名单.csv，要一起改回去吗？", "要把 费用.csv 改回去吗？里面可能有你自己存的内容，也会没了。"
        for n, (others, yes, says, now) in enumerate(((False, [True], "费用.csv已改回去。", "0"), (False, [False], "文件保持现在的样子。", "2"),
                                                      (True, [True, True], "2 个文件", "0"), (True, [True, False], "名单.csv已改回去。费用.csv分不清是谁改的，保持现在的样子。", "2"),
                                                      (True, [False], "文件保持现在的样子。", "2"))):
            with self.subTest(others=others, yes=yes):
                turn, asked, left = self._turn(line, "改表", n + 1), [], [*yes]
                for f, was, is_ in ((a, "0", "1"), (a, "你存的", "2"), *([(b, "0", "2")] if others else [])):
                    line.store.record_file_diff(turn, str(f), was, is_)
                    f.write_bytes(is_.encode())

                def emit(kind, data):
                    if kind == "ask":
                        asked.append(data["question"])
                        threading.Thread(target=self.sb.answer, args=(data["request"], left.pop(0)), daemon=True).start()
                with mock.patch.object(self.sb, "emit", emit), mock.patch.object(line.session, "rewind_files", lambda *a, **k: {"ok": True, "error": "", "files": [], "skipped": 0}):
                    r = self.sb.rewind(line.id)
                self.assertTrue(r["ok"], r)
                self.assertIn(says, r["message"].replace("名单.csv、费用.csv", "2 个文件").replace("费用.csv、名单.csv", "2 个文件"))
                self.assertEqual("分不清" in r["message"], "分不清" in says)  # (once it is put back, no more is said of that)
                self.assertEqual((asked, a.read_text("utf-8")), (([q1] if others else []) + [q2] * (len(yes) - others), now))

    def test_rewind_waits_while_a_line_is_answering(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self.sb.say(line.id, "二")  # still answering
        r = self.sb.rewind(line.id)
        self.assertEqual((r["ok"], r["message"]), (False, "正在回答，先打断再撤回。"))
        self.assertFalse([c for c in line.session.calls if c[0:1] == ("rewind_to",)])

    def test_rewind_asks_once_about_changed_files(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        for n in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt"):
            (Path(line.cwd) / n).write_text("old", "utf-8")  # edited, not created, by the turns below
        self._turn(line, "一", 1)
        self._turn(line, "写两个文件", 2, files=["a.txt", "b.txt"])
        self._turn(line, "再改一个", 3, files=["a.txt"])

        def answer():
            self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
            self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], True)
        self.events.clear()
        threading.Thread(target=answer, daemon=True).start()
        r = self.sb.rewind(line.id, steps=2)
        asks = [d for k, d in self.events if k == "ask"]
        self.assertEqual([(a["action"], a["question"]) for a in asks], [("rewind_files", "这几轮改过 a.txt、b.txt，要一起改回去吗？")])
        a, b = (os.path.join(line.cwd, n) for n in ("a.txt", "b.txt"))  # as written, not lowercased
        self.assertEqual(asks[0]["detail"], f"{a}\n{b}")  # the card lists the files
        self.assertEqual(line.session.calls[-4:], [("rewind_files", "p2", "dry"), ("rewind_files", "p2"),  # dry run first
                                                   ("rewind_files", "p2", "dry"),  # and after: what still differs
                                                   ("rewind_to", "a1", "p2", False)])
        self.assertEqual((r["files_restored"], r["message"]), (2, "撤回到「写两个文件」之前。a.txt、b.txt已改回去。用命令改的文件不在内。"))
        self._turn(line, "再写", 4, files=["c.txt"])
        r = self.sb.rewind(line.id)  # nobody answers: the files stay
        self.assertEqual((r["files_restored"], r["message"]), (0, "撤回到「再写」之前。文件保持现在的样子。"))
        self.assertEqual(line.session.calls.count(("rewind_files", "p2")), 1)
        # Claude Code's own list is the authority: it restores every file it tracks, kept turns' edits included
        self._turn(line, "改 c", 6, files=["c.txt"])
        kept = os.path.join(line.cwd, "config.py")
        line.session.dry_files = [os.path.join(line.cwd, "c.txt"), kept, os.path.join(line.cwd, "x.txt")]
        self.events.clear()
        self.sb.rewind(line.id)
        q = [d for k, d in self.events if k == "ask"][0]
        self.assertEqual(q["question"], "要把 3 个文件改回去吗？其中 2 个不只是这几轮改的，会被改回那时的样子，那时还没有的会被删掉。")
        self.assertIn(kept + "（不只是这几轮改的）", q["detail"])
        line.session.dry_files = []
        self._turn(line, "没改文件的一句", 7, files=["e.txt"])
        self.events.clear()
        r = self.sb.rewind(line.id)  # Claude Code says nothing would change: no question
        self.assertFalse(any(k == "ask" for k, d in self.events))
        line.session.dry_files = None
        line.engine = "codex"  # Codex: the conversation only, no question
        self._turn(line, "改", 5, files=["d.txt"])
        self.events.clear()
        r = self.sb.rewind(line.id)
        self.assertEqual(r["message"], "撤回到「改」之前。改过的 1 个文件没有改回去（这条线只能撤回对话）。")
        self.assertFalse(any(k == "ask" for k, d in self.events))

    def test_a_resumed_line_never_loses_its_earlier_conversation(self):
        """Yesterday's conversation resumed, one sentence today, 撤回上一句: back to where yesterday ended, not a new
        conversation; without that point, refused."""
        self.sb.transcript_tail = lambda sid: "y-last" if sid == "old-atlas" else ""
        self.sb.switch_to_project("Atlas")  # resumes "old-atlas"
        line = self.sb.active()
        self.assertEqual((line.log_from_start, line.base_point), (False, {"last": "y-last"}))
        self._turn(line, "把 README 标题改一下", 1)
        r = self.sb.rewind(line.id)
        self.assertTrue(r["ok"], r)
        self.assertIn(("rewind_to", "y-last", "p1", True), line.session.calls)
        self.assertNotIn(("restart", None, None, True), line.session.calls)  # no fresh start, nothing forgotten
        self._turn(line, "又一句", 2)
        line.base_point = None
        r = self.sb.rewind(line.id)
        self.assertEqual((r["ok"], r["message"]), (False, "这条线是接着以前的对话开的，撤回不到这次接上后的第一句之前。"))
        self.assertEqual(len(line.turn_log), 1)

    def test_a_rewind_is_alone_on_its_line(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self._turn(line, "二", 2, files=["a.txt"])
        said = {}

        def answer_after_speaking():
            self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
            said["say"] = self.sb.say(line.id, "趁撤回时说的话")  # the window refuses too; the service must as well
            said["rewind"] = self.sb.rewind(line.id)
            self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], False)
        self.events.clear()
        threading.Thread(target=answer_after_speaking, daemon=True).start()
        r = self.sb.rewind(line.id)
        self.assertTrue(r["ok"], r)
        self.assertEqual((said["say"]["message"], said["rewind"]["message"]), ("正在撤回，稍等。", "正在撤回，稍等。"))
        self.assertTrue(self.sb.say(line.id, "现在可以了")["ok"])

    def test_a_pending_rewind_survives_closing_the_line(self):
        """A Claude Code rewind is made real only by the next message; closing first must not bring the dropped turns
        back: lines.json keeps the fork point, and the line opened again goes on from it."""
        import json
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.session.session_id, line.session_id = "S", "S"
        line.session.fork_at = ("a1", "p2")
        self.sb._save_lines()
        rec = json.loads(paths.LINES_FILE.read_text("utf-8"))[self.projects[0].key]
        self.assertEqual((rec["session_id"], rec["fork_at"]), ("S", ["a1", "p2"]))
        from voiceclaude import projects as projmod
        self.assertEqual(projmod.scan(self.tmp / "none", paths.PROJECTS_FILE, paths.LINES_FILE, exists=lambda p: True), [])
        self.sb._close_line(line, "test")  # the start-up index still says old-atlas without a fork: lines.json wins
        self.sb.switch_to_project("Atlas")
        again = self.sb.active()
        self.assertEqual((again.resume_fork, again.base_point), (["a1", "p2"], {"last": "a1"}))

    def test_the_question_says_what_is_deleted_and_what_was_edited_since(self):
        """Claude created notes.md and the user then typed into it; Claude edited plan.md and the user edited it
        afterwards: the question says both, the card marks them."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        cwd = Path(line.cwd)
        (cwd / "plan.md").write_text("v1", "utf-8")
        self._turn(line, "一", 1)
        r = self.sb.say(line.id, "写笔记、改计划")
        line.on_session("mark", {"prompt": "p2", "last": "p2"})
        line.on_session("tool", {"name": "Write", "input": {"file_path": "notes.md"}})  # does not exist yet: created
        (cwd / "notes.md").write_text("Claude 写的", "utf-8")
        line.on_session("tool", {"name": "Edit", "input": {"file_path": "plan.md"}})
        (cwd / "plan.md").write_text("v2 by Claude", "utf-8")
        line.on_session("mark", {"last": "a2"})
        line.on_session("done", {"status": "ok", "message": "好。"})  # what the files look like after the turn
        (cwd / "plan.md").write_text("v3 by the user", "utf-8")  # the user's own edit afterwards
        self.events.clear()
        self.sb.rewind(line.id)
        q = [d for k, d in self.events if k == "ask"][0]
        self.assertEqual(q["question"], "要把 notes.md、plan.md改回去吗？notes.md是这几轮新建的，会被删掉；plan.md之后又被改过，那些改动也会没了。")
        self.assertIn("notes.md（会被删掉）", q["detail"])
        self.assertIn("plan.md（之后又被改过）", q["detail"])

    def test_shutting_down_while_a_line_works_needs_a_yes(self):
        closed = []
        self.sb.shutdown_hook = lambda: closed.append(1)
        self.assertTrue(self.sb.request_shutdown().get("shutdown"))  # nothing running: at once, as before
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "重构一下")

        def yes():
            self.assertTrue(self._wait(lambda: any(k == "ask" and d["action"] == "shutdown" for k, d in self.events)))
            self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], True)
        threading.Thread(target=yes, daemon=True).start()
        self.assertFalse(self.sb.request_shutdown().get("shutdown"))
        self.assertTrue(self._wait(lambda: closed == [1]))
        self.assertTrue(self.sb.request_shutdown(jobs="keep").get("shutdown"))  # the window's own quit: it asked already

    def test_usage_events_ledger_report_and_phrase(self):
        """Each Claude Code result: a 'usage' event with the line, provider, model, turn, tokens and (Claude only) the
        cost; the ledger counts it; the report and 用量怎么样 tell it back."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        r = self.sb.say(line.id, "一")
        self.events.clear()
        line.on_session("usage", {"model": "claude-haiku-4-5", "tokens": {"input": 20000, "output": 1200, "cache_read": 12000,
                                                                          "cache_write": 0}, "cost_usd": 0.01, "cost_basis": "list"})
        ev = [d for k, d in self.events if k == "usage"][0]
        self.assertEqual({k: ev[k] for k in ("line", "provider", "model", "turn", "tokens", "cost_usd", "cost_basis")},
                         {"line": line.id, "provider": "claude", "model": "claude-haiku-4-5", "turn": r["turn"],
                          "tokens": {"input": 20000, "output": 1200, "cache_read": 12000, "cache_write": 0},
                          "cost_usd": 0.01, "cost_basis": "list"})
        self.assertEqual(ev["all_tokens"]["input"], 20000)  # no modelUsage given: the turn's own tokens
        self.assertNotIn("baseline", ev)  # bookkeeping stays in the service
        line.provider = "deepseek"  # another vendor: its tokens are counted, no cost is claimed for it
        line.on_session("usage", {"model": "deepseek-flash", "tokens": {"input": 500, "output": 80}, "cost_usd": 0.002})
        self.assertIsNone([d for k, d in self.events if k == "usage"][-1]["cost_usd"])
        rep = self.sb.usage_report()
        self.assertEqual((rep["today"]["claude"]["turns"], rep["today"]["deepseek"]["turns"], rep["today"]["deepseek"]["cost_usd"]), (1, 1, 0.0))
        self.assertEqual(rep["since_start"]["claude"]["input"], 20000)
        self.assertEqual(rep["limits"], {"claude": None, "deepseek": None, "kimi": None, "openai": None})
        self.assertEqual(rep["last_turn"][line.id]["provider"], "deepseek")
        line.provider = "claude"
        info = {"status": "allowed", "resetsAt": 1792760400, "rateLimitType": "five_hour",
                "unifiedWindows": {"five_hour": {"utilization": 0.08, "resetsAt": 1792760400}, "seven_day": {"utilization": 0.75}}}
        line.on_session("limits", info)
        lim = [d for k, d in self.events if k == "limits"][-1]
        self.assertEqual((lim["provider"], lim["status"], lim["windows"]["seven_day"]["used"]), ("claude", "allowed", 0.75))
        self.assertEqual(self.sb.usage_report()["limits"]["claude"]["status"], "allowed")
        spoken = self.sb.phrase("usage_status")["spoken"]
        self.assertTrue(spoken.startswith("Claude 这周额度用了 75%，5 小时窗口用了 8%。"), spoken)
        self.assertIn("Claude今天用了 1 轮，输入 3.2 万、输出 1200 token。", spoken)  # 2 万 + 1.2 万 from the cache
        self.assertNotIn("额度快用完了", "".join(self.notices()))
        warn = {**info, "status": "allowed_warning", "unifiedWindows": {"five_hour": {"utilization": 0.9, "resetsAt": 1792760400}}}
        line.on_session("limits", warn)
        line.on_session("limits", warn)  # the same status again: said once
        self.assertEqual(sum("额度快用完了" in n for n in self.notices()), 1)
        line.on_session("limits", {**info, "status": "rejected"})
        self.assertTrue(any(n.startswith("Claude 的额度用完了") for n in self.notices()))

    def test_going_back_into_a_work_that_had_stopped(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        for unfinished, said in ((True, "撤回到「标题用红色」之前。前面那件事还没做完，说「继续」就接着做。"), (False, "撤回到「标题用红色」之前。")):
            with mock.patch.object(self.sb, "_rewind", return_value={"ok": True, "message": "撤回到「标题用红色」之前。", "text": "标题用红色", "files_restored": 0}), \
                    mock.patch.object(line.store, "unfinished", return_value=unfinished):
                self.assertEqual(self.sb.rewind(line.id)["message"], said)

    def test_money_per_turn_and_conversation_and_what_is_left(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.provider = "deepseek"
        turns = []
        for cny in (0.2, 0.05):
            turns.append(self.sb.say(line.id, "一")["turn"])
            line.on_session("usage", {"model": "deepseek-flash", "tokens": {"input": 500, "output": 80}, "cost_usd": None, "cost_cny": cny})
        ev = [d for k, d in self.events if k == "usage"][-1]
        self.assertEqual((ev["cost_cny"], ev["chat_cny"]), (0.05, 0.25))
        h = self.sb.chat_history(line.id)
        self.assertEqual((h["spent_cny"], [t.get("used", {}).get("cost_cny") for t in h["turns"] if t["id"] in turns]), (0.25, [0.2, 0.05]))
        line.store.truncate_before(turns[-1])
        self.assertEqual(self.sb.chat_history(line.id)["spent_cny"], 0.25)  # taken back, but paid for
        self.sb.balances.ask = lambda provider, cfg: {"amount": 1.5, "currency": "CNY"}
        with mock.patch.object(access, "provider_key", lambda pid, path=None: "sk-x" if pid == "deepseek" else ""):
            self.assertEqual(self.sb.phrase("money")["spoken"], "AI 今天花了 0.25 元。DeepSeek 余额 1.5 元。")
            self.assertTrue(self.sb.phrase("usage_status")["spoken"].endswith("约 0.25 元。DeepSeek 余额 1.5 元。"))
            line.store.data["spent_cny"] = 3.2  # (most of it on other days)
            self.assertTrue(self.sb.control_request(line.id, "usage_status", {})["message"].endswith(
                "约 0.25 元。AI 今天花了 0.25 元，这个对话 3.2 元。DeepSeek 余额 1.5 元。"))
            line.store.data["spent_cny"] = 0.25
            rep = self.sb.usage_report()
        self.assertEqual((rep["balances"]["deepseek"]["amount"], rep["month"]["deepseek"]["cost_cny"]), (1.5, 0.25))
        self.assertEqual([d["amount"] for k, d in self.events if k == "balance"], [1.5])
        self.assertEqual([n for n in self.notices() if "余额" in n], ["DeepSeek 的余额只剩 1.5 元。"])
        self.assertTrue(self.sb.spoke(line.id, "deepseek", 40, 0.012)["ok"])  # the window read an answer aloud
        self.assertEqual([d for k, d in self.events if k == "spent"], [{"line": line.id, "chat_cny": 0.262}])
        self.assertTrue(self.sb.spoke("gone", "deepseek", 10, 0.003)["ok"])
        today = self.sb.usage_report()["today"]["deepseek"]
        self.assertEqual((today["read_aloud"], today["cost_cny"], today["turns"], line.store.spent_cny), (50, 0.265, 2, 0.262))
        self.sb._key_changed("deepseek")
        self.assertEqual(self.sb.usage.balances()["deepseek"], {})

    def test_usage_totals_count_every_model_and_baselines_are_kept(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "一")
        line.on_session("usage", {"model": "claude-opus-5-5", "tokens": {"input": 5, "output": 65},
                                  "all_tokens": {"input": 905, "output": 185, "cache_read": 0, "cache_write": 0, "web_search": 2},
                                  "cost_usd": 0.0037, "session": "S9", "baseline": {"models": {"m": {"cost": 1.0}}, "cost": 1.0}})
        today = self.sb.usage_report()["today"]["claude"]
        self.assertEqual((today["input"], today["output"], today["web_search"], today["cost_usd"]), (905, 185, 2, 0.0037))
        self.assertEqual(self.sb.usage.baseline("S9")["cost"], 1.0)  # a later resume of S9 starts from here

    def test_the_windows_own_quit_after_its_own_dialog(self):
        """× / 退出 voice-claude: the window already asked about the busy line; the service must not ask again (the
        window would wait for a bye that never comes)."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "重构一下")
        self.events.clear()
        self.assertTrue(self.sb.request_shutdown(jobs="ask", lines_confirmed=True).get("shutdown"))
        self.assertFalse(any(k == "ask" for k, d in self.events))
        from voiceclaude import client as clientmod
        c = clientmod.DaemonClient(lambda k, d: None)
        with mock.patch.object(c, "_call", lambda cmd, **kw: kw):
            self.assertEqual(c.shutdown("ask", lines_confirmed=True), {"jobs": "ask", "lines_confirmed": True})
            # say waits as long as the service may (a Codex thread up to 90 s): never "没发出去" while it still goes out
            from voiceclaude import engine_codex
            self.assertGreater(c.say("p-1", "hi")["timeout"], engine_codex.READY_TIMEOUT)

    def test_a_service_question_leaves_the_line_alone(self):
        """The shutdown question shows on the working line's card, but its turn ending meanwhile is kept, and no answer
        does not put '申请没人回答' into that project's mailbox."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "重构一下")

        def turn_ends_while_asked():
            self.assertTrue(self._wait(lambda: any(k == "ask" and d["action"] == "shutdown" for k, d in self.events)))
            self.assertEqual(line.state, switchboard.WORKING)  # not flipped to WAITING by the service's question
            line.on_session("done", {"status": "ok", "message": "重构完了。"})
        threading.Thread(target=turn_ends_while_asked, daemon=True).start()
        self.sb.request_shutdown()
        self.assertTrue(self._wait(lambda: "没有关掉后台服务。" in self.notices()))
        self.assertEqual(line.state, switchboard.IDLE)
        self.assertFalse(any("申请没人回答" in m["text"] for m in line.mailbox))

    def test_a_codex_exit_keeps_its_saved_thread(self):
        """Codex falls back from a failed thread/resume by itself; an early exit is not that, so the thread is kept."""
        import json
        paths.LINES_FILE.write_text(json.dumps({self.projects[0].key: {"session_id": "old-atlas", "engine": "codex"}}), "utf-8")
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.engine, line.ready_seen = "codex", False
        line.on_session("exit", 1)
        self.assertNotIn(("restart", None, None, True), line.session.calls)
        self.assertIn(self.projects[0].key, json.loads(paths.LINES_FILE.read_text("utf-8")))

    def test_no_double_send_when_the_fresh_start_comes_while_a_send_waits(self):
        """The process goes while a sentence is on its way to it: whoever says it gives it to the one that takes its place, once, and
        its record entry is kept."""
        self.sb.switch_to_project("Atlas")  # resumed from old-atlas
        line = self.sb.active()
        self.assertEqual(line.started_resume, "old-atlas")
        sent_before, send = len(line.session.sent), line.session.send

        def goes(text):
            line.session.send, line.session.resume_failed = send, True
            line.on_session("exit", 1)
            raise Unsent("")
        line.session.send, line.ready_seen = goes, False  # (it never came up)
        line.say("第一句", "t1")
        self.assertIn(("restart", None, None, True), line.session.calls)
        self.assertEqual(line.session.sent[sent_before:], ["第一句"])  # not sent a second time
        self.assertEqual(([e["turn"] for e in line.turn_log], line.state), (["t1"], switchboard.WORKING))

    def test_lines_json_survives_saves_from_many_threads(self):
        """A Codex rewind saved from two threads at once and left lines.json unparseable (every other project then lost
        its conversation). One lock and an atomic write: always whole, other projects' records kept."""
        import json
        paths.LINES_FILE.write_text(json.dumps({"c:\\other": {"session_id": "keep-me", "engine": "claude"}}), "utf-8")
        self.sb.switch_to_project("Atlas")
        self.sb.switch_to_project("Beacon")
        errors = []

        def hammer(n):
            try:
                for _ in range(40):
                    self.sb._save_lines()
                    if n == 0:
                        self.sb._forget_session(self.sb.lines[self.sb.active_id])
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=hammer, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        data = json.loads(paths.LINES_FILE.read_text("utf-8"))  # never half a file
        self.assertEqual((errors, data["c:\\other"]["session_id"]), ([], "keep-me"))
        self.assertFalse(list(paths.LINES_FILE.parent.glob("lines.json.*.tmp")))  # no temp files left behind

    def test_a_sentence_said_while_a_codex_thread_resumes_can_still_be_rewound(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.engine = "codex"
        line.log_from_start, line.base_point, line.turn_log = False, None, []
        self.sb.say(line.id, "改一下 README")  # said during thread/resume: no Codex turn for it yet
        line.on_session("ready", {"session_id": "thread-old", "base_turn": "turn-9"})
        self.assertEqual(line.base_point, {"codex_turn": "turn-9"})
        line.on_session("mark", {"prompt": "p1", "last": "p1", "codex_turn": "turn-10"})
        line.on_session("done", {"status": "ok", "message": "好。"})
        self.assertTrue(self.sb.rewind(line.id)["ok"])
        self.assertIn(("rewind_to", "turn-9", "p1", True), line.session.calls)

    def test_a_partly_failed_restore_says_what_was_not_put_back(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        for n in ("a.py", "b.py"):
            (Path(line.cwd) / n).write_text("x", "utf-8")
        self._turn(line, "一", 1)
        self._turn(line, "改两个", 2, files=["a.py", "B.py"])
        line.session.still_after = [os.path.join(line.cwd, "B.py")]  # its backup was missing: it still differs

        def yes():
            self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
            self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], True)
        self.events.clear()
        threading.Thread(target=yes, daemon=True).start()
        r = self.sb.rewind(line.id)
        self.assertEqual(r["files_restored"], 1)
        self.assertEqual(r["message"], "撤回到「改两个」之前。a.py已改回去。1 个没能改回去。用命令改的文件不在内。")
        q = [d for k, d in self.events if k == "ask"][0]
        self.assertIn("B.py", q["question"])  # its own spelling, not lowercased

    def test_a_line_waiting_for_the_user_can_be_rewound(self):
        """The last reply ended in a question (needs_you: WAITING). The files question must not leave it WORKING."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        (Path(line.cwd) / "README.md").write_text("x", "utf-8")
        self._turn(line, "一", 1)
        self.sb.say(line.id, "改 README")
        line.on_session("mark", {"prompt": "p2", "last": "p2"})
        line.on_session("tool", {"name": "Edit", "input": {"file_path": "README.md"}})
        line.on_session("mark", {"last": "a2"})
        line.on_session("done", {"status": "ok", "message": "改好了，要不要也改英文版？"})
        self.assertEqual(line.state, switchboard.WAITING)
        r = self.sb.rewind(line.id)  # nobody answers the files question
        self.assertTrue(r["ok"], r)
        self.assertNotEqual(line.state, switchboard.WORKING)

    def test_words_the_session_refuses_leave_nothing_behind(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        line.pending_note = "（说明：……）"
        before = (line.state, [e["turn"] for e in line.turn_log])
        with mock.patch.object(line.session, "send", side_effect=RuntimeError("Claude 正在重启，请稍后再说一遍")):
            r = self.sb.say(line.id, "二")
        self.assertFalse(r["ok"])
        self.assertEqual((line.state, [e["turn"] for e in line.turn_log]), before)  # no orphan entry, not WORKING
        self.assertEqual(line.pending_note, "（说明：……）")  # still to be said with the next words that do go through

    def test_a_stale_note_is_never_said_after_the_conversation_moved_on(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self._turn(line, "二", 2)
        line.pending_note = "（说明：a.txt已改回到「二」之前的样子，但对话没有撤回。）"
        self.assertTrue(self.sb.rewind(line.id)["ok"])  # this time the rewind worked
        self.assertEqual(line.pending_note, "")
        self.sb.say(line.id, "继续")
        self.assertEqual(line.session.sent[-1], "继续")

    def test_reopening_a_project_in_the_same_run_follows_lines_json(self):
        """Rewind, switch away, the line is closed (idle or to make room), reopen: the pending fork is continued, not the
        whole conversation from the start-up index."""
        self.sb.transcript_tail = lambda sid: "tail"
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self._turn(line, "二", 2)
        line.session.session_id = line.session_id
        line.session.fork_at = None

        def rewind_to(keep, drop, single=True):
            line.session.fork_at = (keep["last"], drop["prompt"] if single else None)
        with mock.patch.object(line.session, "rewind_to", rewind_to):
            self.assertTrue(self.sb.rewind(line.id)["ok"])  # saved right away, not at the next tick
        import json
        rec = json.loads(paths.LINES_FILE.read_text("utf-8"))[self.projects[0].key]
        self.assertEqual(rec["fork_at"], ["a1", "p2"])
        self.sb._close_line(line, "太多线路了")
        self.sb.switch_to_project("Atlas")
        again = self.sb.active()
        self.assertEqual((again.session.resume, again.resume_fork), (line.session_id, ["a1", "p2"]))

    def test_a_resumed_codex_line_rewinds_its_first_sentence_after_the_threads_last_turn(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.engine = "codex"
        line.log_from_start, line.base_point, line.turn_log = False, None, []
        line.on_session("ready", {"session_id": "thread-old", "base_turn": "turn-9"})  # what thread/resume said
        self.assertEqual(line.base_point, {"codex_turn": "turn-9"})
        self._turn(line, "改一下 README", 1)
        self.assertTrue(self.sb.rewind(line.id)["ok"])
        self.assertIn(("rewind_to", "turn-9", "p1", True), line.session.calls)

    def test_a_refused_rewind_after_restoring_files_says_so_and_tells_the_model(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        self._turn(line, "写文件", 2, files=["a.txt"])
        line.session.refuse_rewind = True

        def yes():
            self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
            self.sb.answer([d for k, d in self.events if k == "ask"][-1]["request"], True)
        self.events.clear()
        threading.Thread(target=yes, daemon=True).start()
        r = self.sb.rewind(line.id)
        self.assertEqual((r["ok"], r["files_restored"]), (False, 1))
        self.assertTrue(r["message"].startswith("文件已改回去，但对话没撤回："), r["message"])
        self.sb.say(line.id, "继续")
        self.assertTrue(line.session.sent[-1].startswith("（说明：a.txt已改回到「写文件」之前的样子，但对话没有撤回。）\n继续"))
        self.assertEqual(line.turn_log[-1]["text"], "继续")  # the record keeps the user's own words

    def test_rewind_by_voice_and_a_refused_truncation(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self._turn(line, "一", 1)
        t2 = self._turn(line, "二", 2)
        r = self.sb.phrase("rewind_last")  # 撤回上一句
        self.assertEqual((r["ok"], r["spoken"], r["text"]), (True, "撤回到「二」之前。", "二"))
        self.assertEqual([e["text"] for e in line.turn_log], ["一"])
        line.on_session("rewind_failed", {})  # Claude Code refused the truncated conversation: as it was (no files)
        self.assertEqual([e["turn"] for e in line.turn_log][-1], t2)
        self.assertIn("Atlas撤回没成功（那几轮里有没看到的内容），对话保持原样。", self.notices())
        self.sb.switch(MANAGER)
        m = self.sb.lines[MANAGER]
        self._turn(m, "接我到 Atlas", 9)
        self.assertTrue(self.sb.phrase("rewind_last")["ok"])  # the manager line by the same rules

    def test_stop_all_kills_stuck_lines(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "干活")
        r = self.sb.stop_all()
        self.assertEqual(r["killed"], ["Atlas"])
        self.assertIn("kill", line.session.calls)
        self.assertIn("已紧急停止", "".join(self.notices()))

    def test_stop_all_also_stops_a_line_waiting_for_an_approval(self):
        """The brake is most likely pressed while a line is asking: its request is answered no AND its turn stops."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.say(line.id, "干活")
        line.session.turn_active = True
        asked = threading.Thread(target=lambda: self.sb.control_request(line.id, "run_in_background", {"command": "echo x"}),
                                 daemon=True)
        asked.start()
        self.assertTrue(self._wait(lambda: line.state == switchboard.WAITING))
        self.sb.stop_all()
        asked.join(15)
        self.assertIn("interrupt", line.session.calls)
        self.assertFalse(self.jobs.running())  # the cancelled request ran nothing

    def test_a_request_queued_behind_the_brake_is_never_asked(self):
        """A line's second request waiting its turn when the brake is pulled: refused, never spoken afterwards."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        results = []
        first = threading.Thread(target=lambda: results.append(self.sb.ask_frontend(line.id, "background_job", "第一个？")), daemon=True)
        first.start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        second = threading.Thread(target=lambda: results.append(self.sb.ask_frontend(line.id, "switch_provider", "第二个？")), daemon=True)
        second.start()
        threading.Event().wait(0.05)  # the second one is now waiting for the first to finish
        self.sb.stop_all()
        first.join(15)
        second.join(15)
        self.assertEqual([a.yes for a in results], [False, False])
        self.assertEqual([d["question"] for k, d in self.events if k == "ask"], ["第一个？"])
        self.assertEqual(self.sb.control_request(line.id, "brake", {})["brake"], 1)  # what run_steps checks between steps

    def test_a_desktop_step_is_shown_where_it_lands(self):
        """desktop.py's point: the window gets a tool event with the spot; the step is told the beat and the brake."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.desktop_beat_seconds = 0.5
        self.events.clear()
        r = self.sb.control_request(line.id, "point", {"action": "click", "name": "click", "detail": "保存按钮", "x": 200, "y": 20})
        self.assertEqual(r, {"ok": True, "message": "", "beat": 0.5, "brake": self.sb.brake_gen})
        self.assertEqual(self.events, [("tool", {"line": line.id, "name": "click", "detail": "保存按钮", "action": "click",
                                                 "x": 200, "y": 20})])
        self.events.clear()
        self.sb.control_request(line.id, "point", {"action": "screenshot", "name": "screenshot", "detail": ""})
        self.assertEqual(self.events, [("tool", {"line": line.id, "name": "screenshot", "detail": "", "action": "screenshot"})])
        self.cfg.desktop_beat_seconds = 0.0
        self.assertEqual(self.sb.control_request(line.id, "point", {"action": "type", "x": 1, "y": 2})["beat"], 0.0)

    def test_a_line_can_ask_whether_a_provider_is_ready(self):
        """For the skills, read-only: has this provider a key or a login (and the engine to run it)? Ready or not and
        what to do, never the key, not even masked."""
        from voiceclaude import access
        mock.patch.object(access, "_restrict_to_me", lambda p: None).start()
        self.sb.detect_provider = lambda pid, cmd, cfg=None: access.detect_provider(pid, cmd, cfg=cfg, find=lambda c="claude": r"C:\claude.exe")
        r = self.sb.control_request("", "provider_ready", {"provider": "DeepSeek"})
        self.assertFalse(r["ok"])
        self.assertTrue(r["message"].startswith("DeepSeek：还没接入。"), r)
        self.assertIn("API key", r["message"])
        key = "sk-" + "0123456789abcdef" * 2 + "wxyz"
        self.assertTrue(access.set_provider_key("deepseek", key)[0])
        r = self.sb.control_request("", "provider_ready", {"provider": "深度求索"})
        self.assertEqual(r, {"ok": True, "message": "DeepSeek：已接入（API key 已填）。"})
        self.sb.detect_access = lambda cmd: access.AccessStatus(True, "subscription", "用你自己的 Claude Code 登录接入（a@b.c Max）。",
                                                                r"C:\claude.exe", "a@b.c Max")
        self.assertEqual(self.sb.control_request("", "provider_ready", {"provider": "claude"}),
                         {"ok": True, "message": "Claude：已接入（Claude Code 已登录）。"})  # not who is signed in
        self.sb.detect_access = lambda cmd: access.AccessStatus(False, "none", "Claude Code 装了但没登录：在「AI 服务商」页登录，或填任一家的 API key。",
                                                                r"C:\claude.exe")
        r = self.sb.control_request("", "provider_ready", {"provider": "Claude"})
        self.assertEqual(r, {"ok": False, "message": "Claude：还没接入。Claude Code 装了但没登录：在「AI 服务商」页登录，或填任一家的 API key。"})
        self.sb.detect_provider = lambda pid, cmd, cfg=None: access.AccessStatus(False, "none", f"key {access.mask(key)} 有问题", account=access.mask(key))
        r = self.sb.control_request("", "provider_ready", {"provider": "deepseek"})
        self.assertNotIn(access.mask(key), r["message"])  # whatever a status says, no piece of a key
        self.assertNotIn("wxyz", r["message"])
        r = self.sb.control_request("", "provider_ready", {"provider": "百度"})
        self.assertEqual((r["ok"], r["message"]), (False, "没有叫 百度 的厂商（可选：claude、deepseek、kimi、openai）"))

    def test_a_line_can_ask_whether_a_reading_engine_has_its_keys(self):
        from voiceclaude import access
        mock.patch.object(access, "_restrict_to_me", lambda p: None).start()
        self.assertEqual(self.sb.control_request("", "tts_ready", {"engine": " Kokoro "}), {"ok": True, "message": "本机声音（Kokoro）：随时能用。"})
        r = self.sb.control_request("", "tts_ready", {"engine": "minimax"})
        self.assertEqual(r, {"ok": False, "message": "MiniMax：没填 key 和 GroupId：设置 → 朗读，粘进 MiniMax 那两格。"})
        mm, group = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.mmmm9876", "1782658868262748467"
        self.assertTrue(access.set_minimax_key(mm, group)[0])
        r = self.sb.control_request("", "tts_ready", {"engine": "MiniMax"})
        self.assertEqual(r, {"ok": True, "message": "MiniMax：key 和 GroupId 都填了。"})
        saved = json.loads(paths.AUTH_FILE.read_text("utf-8"))
        del saved["minimax_group"]
        paths.AUTH_FILE.write_text(json.dumps(saved), "utf-8")
        r = self.sb.control_request("", "tts_ready", {"engine": "minimax"})
        self.assertEqual(r, {"ok": False, "message": "MiniMax：没填 GroupId：设置 → 朗读，粘进 MiniMax 那两格。"})
        r = self.sb.control_request("", "tts_ready", {"engine": "openai"})
        self.assertEqual(r, {"ok": False, "message": "OpenAI：没填 API key：设置 → AI 服务商 → GPT，粘进 API key 框。"})
        self.assertTrue(access.set_provider_key("openai", "sk-proj-" + "o" * 30 + "9876")[0])
        r = self.sb.control_request("", "tts_ready", {"engine": "OpenAI"})
        self.assertEqual(r, {"ok": True, "message": "OpenAI：API key 填了。"})
        r = self.sb.control_request("", "tts_ready", {"engine": "fish"})
        self.assertFalse(r["ok"])
        self.assertIn("Fish Audio：没填 key", r["message"])
        self.assertTrue(access.set_fish_key("fa-" + "x" * 30)[0])
        r = self.sb.control_request("", "tts_ready", {"engine": " Fish "})
        self.assertEqual(r["ok"], True)
        self.assertIn("免费模型", r["message"])
        r = self.sb.control_request("", "tts_ready", {"engine": "espeak"})
        self.assertEqual(r, {"ok": False, "message": "朗读引擎只有这几种：kokoro（本机）、deepseek、minimax、openai、fish（Fish Audio）"})
        r = self.sb.control_request("", "tts_ready", {"engine": "deepseek"})
        self.assertEqual(r, {"ok": False, "message": "DeepSeek：没填 API key：设置 → AI 服务商 → DeepSeek，粘进 API key 框。"})
        self.assertTrue(access.set_provider_key("deepseek", "sk-" + "d" * 32)[0])
        r = self.sb.control_request("", "tts_ready", {"engine": "deepseek"})
        self.assertEqual(r, {"ok": True, "message": "DeepSeek：API key 填了。朗读每千字约 0.3 元。"})
        with mock.patch.dict(self.sb.cfg.providers, {"deepseek": {"base_url": "https://relay.example.com/v1"}}):
            self.assertFalse(self.sb.control_request("", "tts_ready", {"engine": "deepseek"})["ok"])
        self.assertEqual(self.forwarded, [])  # answered here, never by the window

    def test_what_a_phrase_does_a_line_can_do_with_a_tool(self):
        """The user should not have to say the exact phrase: a line that understood calls the tool (the phrases
        stay). The window's own ones are forwarded like set_voice; open_board is always the asking line's own board."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        for path, data, sent in (("open_board", {}, {"line": line.id}), ("open_settings", {"page": "access"}, {"page": "access"}),
                                 ("standby", {"action": "status"}, {"action": "status"}),
                                 ("set_wake_word", {"keyword": "hi chat"}, {"keyword": "hi chat"})):
            self.assertEqual(self.sb.control_request(line.id, path, data)["message"], "前台做了", path)
            self.assertEqual(self.forwarded[-1], (path, sent))
        n = len(self.forwarded)
        r = self.sb.control_request(MANAGER, "open_board", {})
        self.assertEqual((r["ok"], len(self.forwarded)), (False, n))
        self.assertIn("总机没有白板", r["message"])
        self.assertEqual(self.sb.control_request(line.id, "usage_status", {})["message"], self.sb.phrase("usage_status")["spoken"] + "还没有花费记录。")
        with mock.patch.object(access, "tell_network", lambda pid, cfg, method: (False, f"{pid} {method}：查过了。")):
            self.assertEqual(self.sb.control_request(line.id, "check_network", {})["message"], self.sb.phrase("network")["spoken"])
            self.assertTrue(self.sb.phrase("network")["spoken"].startswith(line.provider + " "))
        self.assertEqual(self.sb.control_request(line.id, "background", {"mode": "status"})["message"],
                         self.sb.background_status_text())
        from voiceclaude import prompts
        for name in ("open_settings", "usage_status", "check_network", "set_transparent", "switch_line", "background", "open_board",
                     "standby", "set_wake_word"):
            self.assertIn(name, prompts.PROJECT_PROMPT, name)
        self.assertNotIn("open_board", prompts.SCRATCH_PROMPT)  # only project lines have a board

    def test_a_line_can_go_to_the_background_or_hand_the_user_back(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.events.clear()
        r = self.sb.control_request(line.id, "background", {"mode": "on"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.sb.active_id, MANAGER)
        self.assertIn(("notice", {"text": "好，Atlas在后台继续。"}), self.events)  # said by the program: this line is not heard now
        self.assertIn("已经在后台", self.sb.control_request(line.id, "background", {"mode": "on"})["message"])
        r = self.sb.control_request(line.id, "switch_line", {"to": "scratch"})
        self.assertFalse(r["ok"])  # a line in the background never takes the user anywhere
        self.assertEqual(self.sb.active_id, MANAGER)
        self.assertFalse(self.sb.control_request(MANAGER, "background", {"mode": "on"})["ok"])  # nothing to put aside
        self.sb.switch(line.id)
        self.events.clear()
        r = self.sb.control_request(line.id, "switch_line", {"to": "总机"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.sb.active_id, MANAGER)
        self.assertIn(("notice", {"text": "好，回到总机。"}), self.events)
        self.assertTrue(self.sb.control_request(MANAGER, "switch_line", {"to": "scratch"})["ok"])
        self.assertEqual(self.sb.active_id, SCRATCH)
        self.assertIn("已经在杂项", self.sb.control_request(SCRATCH, "switch_line", {"to": "杂项"})["message"])
        r = self.sb.control_request(SCRATCH, "switch_line", {"to": "Beacon"})
        self.assertFalse(r["ok"])
        self.assertIn("回总机", r["message"])  # other projects: through the manager, which asks first
        self.assertEqual(self.sb.active_id, SCRATCH)
        self.assertFalse(self.sb.control_request(SCRATCH, "background", {"mode": "sideways"})["ok"])

    def test_voice_tools_reach_the_front_end(self):
        for path, data in (("list_voices", {}), ("set_voice", {"name": "小山"}), ("set_speed", {"speed": 1.1}),
                           ("set_silence_seconds", {"seconds": 3.0}), ("set_end_by", {"mode": "phrase"}),
                           ("set_tts_engine", {"engine": "openai"}), ("set_live_text", {"on": False})):
            r = self.sb.control_request("", path, data)
            self.assertEqual(r["message"], "前台做了", path)
        self.assertEqual(self.forwarded[-7:], [("list_voices", {}), ("set_voice", {"name": "小山"}), ("set_speed", {"speed": 1.1}),
                                               ("set_silence_seconds", {"seconds": 3.0}), ("set_end_by", {"mode": "phrase"}),
                                               ("set_tts_engine", {"engine": "openai"}), ("set_live_text", {"on": False})])
        from voiceclaude import prompts
        self.assertIn("set_end_by", prompts.PROJECT_PROMPT)

    def test_endless_job_is_flagged_in_the_question(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        threading.Thread(target=lambda: self.sb.control_request(line.id, "run_in_background", {"command": "ping -t 127.0.0.1"}),
                         daemon=True).start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertIn("不会自己结束", q)
        self.sb.answer([d for k, d in self.events if k == "ask"][0]["request"], False)

    def test_shutdown_asks_about_running_jobs(self):
        hooked = []
        self.sb.shutdown_hook = lambda: hooked.append(1)
        self.assertEqual(self.sb.phrase("shutdown_daemon"), {"ok": True, "spoken": "好，关掉后台服务。", "shutdown": True})
        job = self.jobs.start("ping -n 30 127.0.0.1 >nul", str(self.tmp), "l1", "慢活")
        r = self.sb.phrase("shutdown_daemon")
        self.assertFalse(r["shutdown"])
        self.assertTrue(self._wait(lambda: any(k == "ask" and d["action"] == "stop_jobs" for k, d in self.events)))
        ask = [d for k, d in self.events if k == "ask" and d["action"] == "stop_jobs"][0]
        self.assertIn("慢活", ask["question"])
        self.sb.answer(ask["request"], True)
        self.assertTrue(self._wait(lambda: hooked == [1]))
        self.assertEqual(self.jobs.get(job.id).state, "cancelled")

    def test_shutdown_kills_jobs_when_nobody_answers(self):
        hooked = []
        self.sb.shutdown_hook = lambda: hooked.append(1)
        job = self.jobs.start("ping -n 30 127.0.0.1 >nul", str(self.tmp), "l1", "慢活")
        self.sb.phrase("shutdown_daemon")
        self.assertTrue(self._wait(lambda: hooked == [1]))  # ask_timeout is 0.3 s in these tests
        self.assertEqual(self.jobs.get(job.id).state, "cancelled")

    def test_brake_keeps_jobs_when_nobody_answers(self):
        job = self.jobs.start("ping -n 30 127.0.0.1 >nul", str(self.tmp), "l1", "慢活")
        self.sb.stop_all()
        self.assertTrue(self._wait(lambda: any(k == "ask" and d["action"] == "stop_jobs" for k, d in self.events)))
        import time
        time.sleep(0.6)  # past the (test) ask timeout
        self.assertEqual(self.jobs.get(job.id).state, "running")
        self.jobs.cancel(job.id)

    def test_switch_to_fable_by_spoken_alias(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        for alias in ("飞 five", "Fable 5", "飞五", "claude-fable-5-2", "claude-fable-5-1", "Claude Fable 5.2"):
            self.assertEqual(switchboard.normalize_model(alias), "fable", alias)
        self.assertEqual([switchboard.normalize_model(x) for x in ("Opus 5.6", "claude-sonnet-5-6", "opus", "haiku", "opusplan", "flash", "")],
                         ["opus", "sonnet", "opus", None, None, None, None])
        self.assertIsNone(switchboard.normalize_model("gpt"))
        results = {}
        threading.Thread(target=lambda: results.update(r=self.sb.control_request(line.id, "switch_model", {"model": "飞 five"})),
                         daemon=True).start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        ask = [d for k, d in self.events if k == "ask"][0]
        self.assertIn("fable", ask["question"])
        self.assertIn("慢", ask["question"])
        self.sb.answer(ask["request"], True)
        self.assertTrue(self._wait(lambda: "r" in results))
        self.assertTrue(results["r"]["ok"], results["r"])
        self.assertEqual(line.pending_model, "claude-fable-5-2")
        self.assertEqual(self.cfg.model, "claude-fable-5-2")
        line.session.model = "claude-fable-5-2"  # as it is once the turn ends and the line restarts
        self.assertIn("现在用的就是 fable", self.sb.control_request(line.id, "switch_model", {"model": "飞宝"})["message"])
        self.assertIn("只能是", self.sb.control_request(line.id, "switch_model", {"model": "gpt"})["message"])

    def test_switch_model_on_the_manager_changes_project_lines_not_the_manager(self):
        self.sb.switch_to_project("Atlas")
        atlas = self.sb.active()
        self.sb.phrase("back_to_manager")
        self.cfg.permissions["switch_model"] = "allow"
        r = self.sb.control_request(MANAGER, "switch_model", {"model": "fable"})
        self.assertTrue(r["ok"], r)
        self.assertIn("总机自己不换", r["message"])
        self.assertEqual(self.cfg.model, "claude-fable-5-2")
        self.assertEqual(atlas.pending_model, "claude-fable-5-2")
        self.assertIsNone(getattr(self.sb.lines[MANAGER], "pending_model", None))
        self.sb.tick()  # idle project line restarts on the new model right away; the manager does not
        self.assertIn(("restart", "claude-fable-5-2"), atlas.session.calls)
        self.assertNotIn(("restart", "claude-fable-5-2"), self.sb.lines[MANAGER].session.calls)
        atlas.session.model = "claude-fable-5-2"
        self.assertIn("现在用的就是 fable", self.sb.control_request(MANAGER, "switch_model", {"model": "飞五"})["message"])

    def test_no_access_means_no_lines_until_a_key_arrives(self):
        from voiceclaude import access
        state = {"st": access.AccessStatus(False, "none", "没装 Claude Code，也没有 API key。")}
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=FakeSession,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: state["st"])
        self.events.clear()
        sb.start()
        from voiceclaude.managers import RulesSession
        self.assertEqual(set(sb.lines), {MANAGER})  # the manager is up on plain rules, no project lines
        self.assertIsInstance(sb.lines[MANAGER].session, RulesSession)
        self.assertTrue(sb.greeting().startswith("还没接入"))
        self.assertTrue(any(n.startswith("还没接入 AI：在「AI 服务商」页填 DeepSeek") for n in self.notices()))
        state["st"] = access.AccessStatus(False, "none", "Claude Code 装了但没登录。", claude="c")
        sb.access = state["st"]
        self.assertTrue(sb.greeting().startswith("还没接入：Claude Code 装了但没登录。"))
        self.assertFalse(sb.switch_to_project("Atlas")["ok"])  # no project line can start without access
        self.assertEqual(sb.status()["access"]["method"], "none")
        state["st"] = access.AccessStatus(True, "api_key", "用 API key（…mnop）接入。", claude="c", account="…mnop")
        with mock.patch.object(access, "set_api_key", lambda key: state["st"]):
            r = sb.set_api_key("sk-ant-api03-abcdefghijklmnop")
        self.assertTrue(r["ok"])
        self.assertNotIsInstance(sb.lines[MANAGER].session, RulesSession)  # the real manager took over
        self.assertEqual(sb.active_id, MANAGER)
        self.assertEqual(sb.greeting(), "我是总机，要去哪个项目？")
        self.assertTrue(sb.switch_to_project("Atlas")["ok"])

    def _deepseek_ok(self, sb=None):
        from voiceclaude import access

        def detect_provider(pid, cmd, cfg=None):
            if pid == "deepseek":
                return access.AccessStatus(True, "deepseek_key", "用 DeepSeek（deepseek-flash，key …1234）接入。", claude="c",
                                           account="…1234", provider="deepseek", provider_name="DeepSeek（深度求索）", model="deepseek-flash")
            return access.AccessStatus(False, "none", f"还没填 {pid} 的 API key。", provider=pid, provider_name=pid)
        (sb or self.sb).detect_provider = detect_provider

    def test_switch_provider_on_a_line_asks_then_switches_after_the_turn(self):
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertEqual(line.provider, "claude")
        self.assertIn("只能是", self.sb.control_request(line.id, "switch_provider", {"provider": "gemini"})["message"])
        self.assertIn("用不了", self.sb.control_request(line.id, "switch_provider", {"provider": "gpt"})["message"])
        self.cfg.permissions["switch_provider"] = "allow"
        r = self.sb.control_request(line.id, "switch_provider", {"provider": "DeepSeek"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(line.pending_provider, "deepseek")
        old_sess = line.session
        self.sb.say(line.id, "x")
        self.assertNotIn("close", old_sess.calls)
        line.on_session("done", {"status": "ok", "message": "好。"})
        self.assertIn("close", old_sess.calls)  # cross-engine switch (claude -> native) closes old session and starts new
        self.assertIsNot(line.session, old_sess)
        self.assertEqual(line.provider, "deepseek")
        self.assertEqual(self.sb.provider, "claude")  # the default is untouched
        self.assertTrue(any("已换到DeepSeek" in n for n in self.notices()))
        lines = {l["line"]: l for l in self.sb.status()["lines"]}
        self.assertEqual(lines[line.id]["provider"], "deepseek")
        self.assertIn("现在就在", self.sb.control_request(line.id, "switch_provider", {"provider": "deepseek"})["message"])
        # right after the switch an error ends the old conversation: the line starts afresh once and says so
        self.sb.say(line.id, "y")
        line.on_session("done", {"status": "error", "message": "400"})
        self.assertIn(("restart", None, None, True), line.session.calls)
        self.assertTrue(any("重新开始" in n for n in self.notices()))

    def test_switch_provider_default_from_the_access_page(self):
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        atlas = self.sb.active()
        old_atlas_sess = atlas.session
        self.assertFalse(self.sb.switch_provider("openai")["ok"])  # no key
        r = self.sb.switch_provider("deepseek")  # no spoken gate: the click is the approval
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.sb.provider, "deepseek")
        self.assertEqual(self.sb.status()["access"]["provider"], "deepseek")
        self.assertIn("close", old_atlas_sess.calls)  # idle line switched engine (claude -> native) at once
        self.assertIsNot(atlas.session, old_atlas_sess)
        self.assertEqual(atlas.provider, "deepseek")
        self.assertEqual(self.sb.lines[MANAGER].provider, "deepseek")  # the manager follows the default
        p = self.sb.list_providers()
        self.assertEqual((p["default"], [x["id"] for x in p["providers"]]), ("deepseek", ["claude", "deepseek", "kimi", "openai"]))
        self.assertEqual(switchboard.normalize_provider("月之暗面"), "kimi")
        self.assertEqual(switchboard.normalize_provider("Kimi"), "kimi")
        self.assertTrue(p["providers"][1]["ok"] and p["providers"][1]["is_default"])
        self.assertEqual(p["providers"][1]["models"], ["flash", "pro"])
        self.assertEqual({l["line"]: l["provider"] for l in p["lines"]}[atlas.id], "deepseek")
        self.assertIn("现在就是", self.sb.switch_provider("deepseek")["message"])
        r = self.sb.switch_provider("claude", line_id=atlas.id)  # one line back to Claude; the default stays
        self.assertTrue(r["ok"], r)
        self.assertEqual((atlas.provider, self.sb.provider), ("claude", "deepseek"))

    def test_unreachable_vendor_is_refused_in_three_seconds(self):
        from voiceclaude import access
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["switch_provider"] = "allow"
        with mock.patch.object(access, "check_reach", lambda pid, cfg=None: (False, "连不上 api.deepseek.com（屏蔽）。")):
            self.sb.reach = access.check_reach
            r = self.sb.switch_provider("deepseek")
            self.assertFalse(r["ok"])
            self.assertIn("屏蔽", r["message"])
            self.assertEqual(self.sb.provider, "claude")
            r = self.sb.control_request(line.id, "switch_provider", {"provider": "deepseek"})
            self.assertFalse(r["ok"])
            self.assertIn("屏蔽", r["message"])
            self.assertIsNone(line.pending_provider)
            with mock.patch.object(access, "set_provider_key", lambda pid, key, path=None: (True, "存好了。")):
                r = self.sb.set_provider_key("deepseek", "sk-0123456789abcdef0123456789", switch=True)
            self.assertEqual((r["ok"], self.sb.provider), (True, "claude"))  # saved, but not switched onto a dead route
            self.assertEqual(r["message"], "存好了。 现在连不上 api.deepseek.com（屏蔽）。")

    def test_pending_waits_for_the_turn_and_a_spoken_approval(self):
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.session.turn_active = True  # mid-turn: Claude is asking the user something through the gate
        line.state = switchboard.WAITING
        line.pending_provider = "deepseek"
        self.sb._apply_pending(line)
        self.assertEqual(line.pending_provider, "deepseek")  # untouched
        self.assertNotIn(("restart", None, "deepseek", False), line.session.calls)
        line.session.turn_active = False
        line.state = switchboard.IDLE
        self.sb._apply_pending(line)
        self.assertEqual(line.provider, "deepseek")

    def test_fresh_restart_only_on_the_first_turn_after_a_switch(self):
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.switch_provider("deepseek", line_id=line.id)
        self.assertTrue(line.first_turn_after_switch)
        self.clock[0] += 1000  # however long the user waits
        self.sb.say(line.id, "x")
        line.on_session("done", {"status": "ok", "message": "好。"})  # the first turn went fine: no more fallback
        self.assertFalse(line.first_turn_after_switch)
        self.sb.say(line.id, "y")
        line.on_session("done", {"status": "error", "message": "401"})
        self.assertNotIn(("restart", None, None, True), line.session.calls)  # a later error keeps the conversation

    def test_a_vendor_refusal_on_the_first_turn_after_a_switch_keeps_the_conversation(self):
        """No balance or a bad key says nothing about whether the old conversation resumes on the new side: it is
        not thrown away (a 400, which can be that, still is)."""
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.switch_provider("deepseek", line_id=line.id)
        self.sb.say(line.id, "x")
        line.on_session("api_error", {"status": 402, "text": "DeepSeek 余额不足，充值后再说。", "final": True})
        line.on_session("done", {"status": "error", "message": "API Error: 402 Insufficient Balance", "api_status": 402})
        self.assertNotIn(("restart", None, None, True), line.session.calls)
        self.assertNotIn("接不上上次的对话", " ".join(self.notices()))
        self.assertIn(("text", {"line": line.id, "turn": line.turn_log[-1]["turn"], "text": "DeepSeek 余额不足，充值后再说。", "at": 0}), self.events)

    def test_clearing_the_default_key_falls_back_to_a_working_vendor(self):
        from voiceclaude import access
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        atlas = self.sb.active()
        self.sb.switch_provider("deepseek")
        self.assertEqual(self.sb.provider, "deepseek")
        with mock.patch.object(access, "clear_provider_key", lambda pid, path=None: (True, "删掉了。")):
            r = self.sb.clear_provider_key("deepseek")
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.sb.provider, r["default"]), ("claude", "claude"))  # Claude still answers: it takes over
        self.assertIn("默认改成了", r["message"])
        self.assertEqual(atlas.provider, "claude")
        m = self.sb.lines[MANAGER]
        self.assertEqual(m.provider, "claude")
        self.assertIn(("restart", "sonnet", "claude", False), m.session.calls)  # the manager is back on its own model

    def test_manager_line_that_cannot_start_falls_back_to_rules(self):
        from voiceclaude import access
        from voiceclaude.managers import RulesSession

        def factory(line, resume):
            if line.kind == MANAGER:
                raise RuntimeError("GPT（OpenAI）：翻译层刚启动就退出了")
            return FakeSession(line, resume)
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=factory,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "测试"))
        sb.start()
        self.assertIsInstance(sb.lines[MANAGER].session, RulesSession)
        self.assertTrue(any("规则总机" in n for n in self.notices()))
        self.assertEqual(sb.active_id, MANAGER)

    def test_set_provider_key_ok_means_stored(self):
        from voiceclaude import access
        state = {"st": access.AccessStatus(False, "none", "有 API key，但找不到 Claude Code 程序。")}
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=FakeSession,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: state["st"])
        sb.start()
        with mock.patch.object(access, "set_provider_key", lambda pid, key, path=None: (True, "存好了。")):
            r = sb.set_provider_key("claude", "sk-ant-api03-abcdefghijklmnop")
        self.assertTrue(r["ok"])  # stored, even though Claude cannot answer yet
        self.assertFalse(r["provider"]["ok"])
        self.assertIn("找不到 Claude Code", r["message"])

    def test_switch_model_on_a_deepseek_line_uses_that_providers_names(self):
        self._deepseek_ok()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["switch_model"] = "allow"
        self.sb.switch_provider("deepseek", line_id=line.id)
        line.session.model = "deepseek-flash"
        r = self.sb.control_request(line.id, "switch_model", {"model": "pro"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(line.pending_model, "deepseek-v4-pro")
        self.assertIn("flash", self.sb.control_request(line.id, "switch_model", {"model": "gpt"})["message"])  # unknown: the names
        line.session.model = "deepseek-v4-pro"  # as it is once the pro switch has been applied
        r = self.sb.control_request(line.id, "switch_model", {"model": "sonnet"})  # a Claude name = this vendor's middle slot
        self.assertTrue(r["ok"], r)
        self.assertEqual(line.pending_model, "deepseek-flash")
        line.session.model = "deepseek-flash"
        self.assertIn("现在用的就是", self.sb.control_request(line.id, "switch_model", {"model": "sonnet"})["message"])
        r = self.sb.control_request(line.id, "switch_model", {"model": "飞五"})  # fable = the deep one here
        self.assertEqual(line.pending_model, "deepseek-v4-pro")
        self.assertEqual(self.cfg.model, "opus")  # Claude's default model is untouched

    def test_filling_a_deepseek_key_without_claude_makes_it_the_default(self):
        from voiceclaude import access
        from voiceclaude.managers import RulesSession
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=FakeSession,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: access.AccessStatus(False, "none", "没装 Claude Code，也没有 API key。"))
        self._deepseek_ok(sb)
        sb.start()
        self.assertIsInstance(sb.lines[MANAGER].session, RulesSession)
        with mock.patch.object(access, "set_provider_key", lambda pid, key, path=None: (True, "DeepSeek 的 key 存好了。")):
            r = sb.set_provider_key("deepseek", "sk-0123456789abcdef0123456789")
        self.assertTrue(r["ok"], r)
        self.assertIn("默认改成了", r["message"])
        self.assertEqual((sb.provider, r["default"]), ("deepseek", "deepseek"))
        self.assertNotIsInstance(sb.lines[MANAGER].session, RulesSession)  # a real manager, on DeepSeek
        self.assertEqual(sb.lines[MANAGER].provider, "deepseek")
        self.assertTrue(sb.switch_to_project("Atlas")["ok"])
        self.assertEqual(sb.active().provider, "deepseek")

    def test_started_while_the_network_is_broken(self):
        """The proxy program comes up a little later, say: it opens all the same, on the model, and says itself what is in the way."""
        from voiceclaude import access, engine_native
        from voiceclaude.managers import RulesSession
        self.cfg.provider = "deepseek"
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)), forward=lambda p, d: {"ok": True},
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: access.AccessStatus(False, "none", "没装 Claude Code，也没有 API key。"))
        self._deepseek_ok(sb)
        sb.reach = lambda pid, cfg=None: (False, "电脑没有联网：看看 Wi-Fi 或者网线。")
        with mock.patch.object(engine_native.NativeSession, "start", lambda s: None):
            sb.start()
            self.assertIsInstance(sb.lines[MANAGER].session, engine_native.NativeSession)
            r = sb.create_chat("新对话", str(self.tmp) if hasattr(self, "tmp") else ".")
        self.assertTrue(r["ok"], r)
        self.assertFalse(sb.manager_fallback)
        self.assertNotIsInstance(sb.active().session, RulesSession)

    def test_a_key_saved_while_its_host_is_out_of_reach(self):
        """Nothing else can answer: it is the default all the same, and the reason is told."""
        from voiceclaude import access
        sb = Switchboard(self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
                         forward=lambda p, d: {"ok": True}, session_factory=FakeSession,
                         scan_projects=lambda: list(self.projects), now=lambda: self.clock[0], ask_timeout=0.3, patience=0.3,
                         detect_access=lambda cmd: access.AccessStatus(False, "none", "没装 Claude Code，也没有 API key。"))
        self._deepseek_ok(sb)
        sb.reach = lambda pid, cfg=None: (False, "连不上 api.deepseek.com（TimeoutError）。")
        sb.start()
        with mock.patch.object(access, "set_provider_key", lambda pid, key, path=None: (True, "DeepSeek 的 key 存好了。")):
            r = sb.set_provider_key("deepseek", "sk-0123456789abcdef0123456789", switch=True)
        self.assertEqual((r["ok"], sb.provider), (True, "deepseek"))
        self.assertEqual(r["message"], "DeepSeek 的 key 存好了。 默认改成了DeepSeek（深度求索）。 现在连不上 api.deepseek.com（TimeoutError）。")

    def test_save_and_use(self):
        from voiceclaude import access
        self._deepseek_ok()
        with mock.patch.object(access, "set_provider_key", lambda pid, key, path=None: (True, "存好了。")):
            r = self.sb.set_provider_key("deepseek", "sk-0123456789abcdef0123456789")  # Claude answers: no switch
            self.assertEqual((r["ok"], self.sb.provider), (True, "claude"))
            r = self.sb.set_provider_key("deepseek", "sk-0123456789abcdef0123456789", switch=True)
        self.assertEqual((r["ok"], self.sb.provider, r["default"]), (True, "deepseek", "deepseek"))
        self.assertIn("默认改成了", r["message"])

    def test_openai_line_goes_through_the_gateway(self):
        from voiceclaude import access
        calls = []

        class FakeGateway:
            answer = (True, "")

            def ensure(self, pid):
                calls.append(pid)
                return self.answer

            def endpoint(self):
                return ("http://127.0.0.1:4242", "tok")

            def stop(self):
                calls.append("stop")
        self.sb.gateway = FakeGateway()
        self.cfg.providers = {"openai": {"via": "litellm"}}

        def detect_provider(pid, cmd, cfg=None):
            return access.AccessStatus(pid == "openai", "openai_key" if pid == "openai" else "none", "ok", claude="c",
                                       provider=pid, provider_name="GPT（OpenAI）", model="gpt-6.1-sol")
        self.sb.detect_provider = detect_provider
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        FakeGateway.answer = (False, "翻译层还没装：pip install ...")
        r = self.sb.switch_provider("openai", line_id=line.id)
        self.assertFalse(r["ok"])  # the layer must prove it starts before anything changes
        self.assertIn("翻译层", r["message"])
        self.assertEqual((line.provider, self.sb.provider), ("claude", "claude"))
        self.cfg.permissions["switch_provider"] = "allow"
        self.assertFalse(self.sb.control_request(line.id, "switch_provider", {"provider": "gpt"})["ok"])
        FakeGateway.answer = (True, "")
        r = self.sb.switch_provider("openai", line_id=line.id)
        self.assertTrue(r["ok"], r)
        # ensured on each of the two refused attempts, then on the accepted click and again when the line restarts
        self.assertEqual((line.provider, calls), ("openai", ["openai"] * 4))
        self.sb.shutdown()
        self.assertIn("stop", calls)

    def test_codex_login_picks_the_codex_engine_and_wires_the_gate(self):
        from voiceclaude import access
        made = {}

        class FakeCodex:
            def __init__(self, cfg, prompt, on_event, **kw):
                made.update(kw, prompt=prompt)
                self.model = kw.get("model") or "gpt-6.1-sol"
                self.port = 0

            def start(self):
                pass
        self.sb.detect_provider = lambda pid, cmd, cfg=None: access.AccessStatus(
            pid == "openai", "codex_login" if pid == "openai" else "none", "ok", claude=r"C:\codex\codex.exe", provider=pid,
            provider_name="GPT（OpenAI）", model="gpt-6.1-sol", account="ChatGPT（Codex 已登录）")
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.provider = "openai"
        with mock.patch.object(switchboard, "CodexSession", FakeCodex):
            s = self.sb._claude_session(line, "thread-1")
        self.assertIsInstance(s, FakeCodex)
        self.assertEqual((line.engine, made["resume"], made["exe"]), ("codex", "thread-1", r"C:\codex\codex.exe"))
        self.assertIn("voiceclaude", made["servers"])
        self.cfg.permissions["codex_shell"] = "allow"
        self.assertEqual(made["ask"]("codex_shell", "Codex 想在沙箱外运行命令：rm，可以吗？", "rm"), (True, ""))
        self.cfg.permissions["codex_edit"] = "deny"
        ok, why = made["ask"]("codex_edit", "改文件？", "")
        self.assertFalse(ok)
        self.assertIn("禁止", why)
        info = self.sb._provider_info("openai")
        self.assertEqual((info["engine"], info["login_state"], info["methods"]), ("codex", "logged_in", ["login", "key"]))
        self.assertEqual(self.sb.status()["lines"][0]["engine"], "claude")  # the manager stayed on Claude Code
        self.assertFalse(self.sb.login_provider("deepseek")["ok"])
        self.assertFalse(self.sb.login_provider("openai")["ok"])  # refused under the test runner, never a real codex login

    def test_gpt_through_codex_needs_no_litellm(self):
        """A fresh install with Codex signed in and no LiteLLM could not pick GPT. The Codex
        route needs neither the gateway nor our probe of api.openai.com; changing engines makes a new session."""
        from voiceclaude import access
        ensured, reached, made = [], [], []

        class NoGateway:
            def ensure(self, pid):
                ensured.append(pid)
                return False, "翻译层还没装"

            def endpoint(self):
                return ("", "")

            def stop(self):
                pass

        class Fake(FakeSession):
            def __init__(self, cfg, prompt, on_event, **kw):
                self.kw, self.model, self.port, self.calls, self.sent = kw, kw.get("model") or "m", 0, [], []
                made.append(self)

            def start(self):
                self.calls.append("start")

        class FakeCodex(Fake):
            pass

        class FakeClaude(Fake):
            pass
        self.sb.gateway = NoGateway()
        mock.patch.object(access, "gateway_problem", lambda: "翻译层还没装").start()
        mock.patch.object(access, "test_provider", lambda pid, cmd, cfg=None: {"ok": True, "message": "通了", "seconds": 1.0}).start()
        mock.patch.object(switchboard, "CodexSession", FakeCodex).start()
        mock.patch.object(switchboard, "ClaudeSession", FakeClaude).start()
        self.sb.reach = lambda pid, cfg=None: (reached.append(pid), (False, "连不上 api.openai.com") if pid == "openai" else (True, ""))[1]
        self.sb.detect_provider = lambda pid, cmd, cfg=None: access.AccessStatus(
            pid == "openai", "codex_login" if pid == "openai" else "none", "ok", claude=r"C:\codex\codex.exe", provider=pid,
            provider_name="GPT（OpenAI）", model="gpt-6.1-sol", account="ChatGPT（Codex 已登录）")
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        old = line.session
        line.session_factory = self.sb._claude_session  # the real factory: it picks the engine from the provider's status
        r = self.sb.switch_provider("openai", line_id=line.id)
        self.assertTrue(r["ok"], r)
        self.assertEqual((line.provider, line.engine), ("openai", "codex"))
        self.assertIsInstance(line.session, FakeCodex)
        self.assertIn("close", old.calls)  # the Claude Code session was closed, not restarted on the wrong engine
        self.assertEqual(line.session.kw["resume"], "")  # a Claude Code conversation cannot continue in Codex
        self.assertTrue(self.sb.test_provider("openai")["ok"])
        r = self.sb.switch_provider("claude", line_id=line.id)  # and back: a new Claude Code session
        self.assertTrue(r["ok"], r)
        self.assertEqual((line.provider, line.engine), ("claude", "claude"))
        self.assertIsInstance(line.session, FakeClaude)
        self.assertIn("close", made[0].calls)
        self.cfg.permissions["switch_provider"] = "allow"
        r = self.sb.control_request(line.id, "switch_provider", {"provider": "gpt"})  # by voice
        self.assertTrue(r["ok"], r)
        self.assertEqual(line.pending_provider, "openai")
        r = self.sb.switch_provider("openai")  # the default
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.sb.provider, "openai")
        self.assertEqual((ensured, [p for p in reached if p == "openai"]), ([], []))

    def test_transparent_mode_passes_asks_but_still_asks_for_delete_and_overwrite(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.transparent = True
        passed = (True, switchboard.TRANSPARENT_PASSED)
        self.assertEqual(self.sb.gate(line.id, "screenshot", "我想看一眼屏幕，可以吗？", "", {"kind": "screenshot"}), passed)
        self.assertEqual(self.sb.gate(line.id, "type", "我想输入文字：hello，可以吗？", "hello", {"kind": "type", "text": "hello"}), passed)
        # through the control endpoint the model is told nobody was asked, never that the user agreed
        r = self.sb.control_request(line.id, "ask", {"action": "screenshot", "question": "我想看一眼屏幕，可以吗？",
                                                     "facts": {"kind": "screenshot"}})
        self.assertEqual(r, {"ok": True, "message": "通透模式：直接执行。", "brake": 0})  # brake: the count, for run_steps
        self.assertEqual(self.sb.gate(line.id, "switch_model", "要把模型切换成 sonnet。可以吗？")[0], True)
        self.cfg.permissions["click"] = "deny"
        self.assertFalse(self.sb.gate(line.id, "click", "我想点一下保存，可以吗？", "", {"kind": "click", "target": "保存"})[0])  # deny stays
        self.cfg.permissions["click"] = "ask"
        self.events.clear()
        ok, why = self.sb.gate(line.id, "hotkey", "我想按Delete，可以吗？", "", {"kind": "hotkey", "keys": ["delete"]})  # nobody answers
        self.assertFalse(ok)
        asks = [d for k, d in self.events if k == "ask"]
        self.assertEqual(asks[0]["question"], "删除：我想按Delete，可以吗？")
        self.events.clear()
        self.sb.gate(line.id, "background_job", "我想在后台运行：echo x > D:\\a.txt，可以吗？", "echo x > D:\\a.txt", {"kind": "shell", "command": "echo x > D:\\a.txt"})
        with mock.patch("os.path.exists", lambda p: True):
            self.sb.gate(line.id, "background_job", "我想在后台运行：echo x > D:\\a.txt，可以吗？", "echo x > D:\\a.txt", {"kind": "shell", "command": "echo x > D:\\a.txt"})
        asks = [d for k, d in self.events if k == "ask"]
        self.assertTrue(any(q["question"].startswith("会覆盖已有文件") for q in asks), [q["question"] for q in asks])
        self.events.clear()
        for c in ("scp a.txt lab:/x", "scp lab:/x/none.zip ."):  # to put it there is asked about, to fetch it from there is not
            self.sb.gate(line.id, "native_shell", f"要运行：{c}，可以吗？", c, {"kind": "shell", "command": c, "cwd": line.cwd})
        self.assertEqual([d["question"] for k, d in self.events if k == "ask"], ["会放到别的电脑上：要运行：scp a.txt lab:/x，可以吗？"])
        # a batch: no risky step -> straight through, even with batch = ask; a risky step -> one question naming it
        self.cfg.permissions["batch"] = "ask"
        r = self.sb.gate_batch(line.id, "我想打开记事本，然后输入 hi，可以吗？", ["open_app", "type"], "1. 打开记事本\n2. 输入文字：hi",
                               [{"kind": "open_app", "name": "记事本"}, {"kind": "type", "text": "hi"}])
        self.assertTrue(r["ok"], r)
        self.events.clear()
        r = self.sb.gate_batch(line.id, "我想打开记事本，然后按Delete，可以吗？", ["open_app", "hotkey"], "1. 打开记事本\n2. 按Delete",
                               [{"kind": "open_app", "name": "记事本"}, {"kind": "hotkey", "keys": ["delete"]}])
        self.assertFalse(r["ok"])
        self.assertFalse(r.get("per_step"))
        self.assertEqual([d for k, d in self.events if k == "ask"][0]["question"], "删除：我想打开记事本，然后按Delete，可以吗？")
        # the user's case: open Notepad, type, Save As test.txt. A plain Save As passes; Windows' "replace it?" asks once
        self.events.clear()
        steps = [{"kind": "click", "target": "文件名框", "window": "另存为"}, {"kind": "type", "text": "test.txt", "window": "另存为"},
                 {"kind": "hotkey", "keys": ["enter"], "window": "另存为"}]
        r = self.sb.gate_batch(line.id, "我想在“另存为”里：点一下文件名框，然后输入文字：test.txt，然后按回车，可以吗？",
                               ["click", "type", "hotkey"], "", steps)
        self.assertTrue(r["ok"], r)
        self.assertEqual([d for k, d in self.events if k == "ask"], [])
        r = self.sb.gate_batch(line.id, "我想在“确认另存为”里：点一下是，然后按回车，可以吗？", ["click", "type", "hotkey"], "",
                               [dict(f, window="确认另存为") for f in steps])
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertEqual(q, "会覆盖已有文件：我想在“确认另存为”里：点一下是，然后按回车，可以吗？")  # one reason, no list of steps

    def _answer_asks(self, yes=True, count=1):
        """Answer the next `count` spoken questions from another thread, the way the window would."""
        def run():
            done = set()
            for _ in range(200):
                for k, d in list(self.events):
                    if k == "ask" and d["request"] not in done:
                        done.add(d["request"])
                        self.sb.answer(d["request"], yes)
                if len(done) >= count:
                    return
                time.sleep(0.01)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    def test_send_message_to_another_session_is_asked_out_loud_even_in_transparent_mode(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        target = {"sessionId": "S", "name": "论文写作辅助", "cwd": "D:\\thesis", "_file": ""}
        transcript = self.tmp / "S.jsonl"
        transcript.write_text("x" * 7, "utf-8")
        mock.patch.object(switchboard.relay, "find_target", lambda to, d=None: target if "论文" in to else None).start()
        mock.patch.object(switchboard.relay, "transcript_path", lambda t: transcript).start()
        watched = []
        self.sb.relay_watch = lambda *a, **kw: (watched.append(a[:4]), kws.append(kw),
                                                {"text": "引言改好了。", "done": True, "session": "S"})[2]
        kws = []
        self.cfg.transparent = True
        self.events.clear()
        self._answer_asks(True)
        ok, why = self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助 [3fa9c1]", "message": "用户口述：把引言改短"}, "tu1")
        self.assertEqual((ok, why), (True, "用户同意了。"))
        ask = [d for k, d in self.events if k == "ask"][0]
        self.assertEqual((ask["action"], ask["question"]), ("send_to_session", "我想发给「论文写作辅助」：用户口述：把引言改短，可以吗？"))
        self.assertEqual(ask["detail"], "发给：论文写作辅助 [3fa9c1]\n\n用户口述：把引言改短")
        self.assertEqual(self.sb.relays["tu1"]["offset"], 7)  # the answer is looked for after what was there already
        # delivered: the service reads the answer itself and hands it to the window
        expected = self.sb.relays["tu1"]["expected"]
        self.assertEqual((expected.offset, expected.skip), (7, 0))  # noted at the spoken yes, with the size then
        line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": "tu1", "ok": True,
                                         "text": '{"success":true,"msg_id":"m-1"}'})
        self.assertTrue(self._wait(lambda: any(k == "relay_reply" for k, d in self.events)))
        self.assertEqual([(k, d) for k, d in self.events if k.startswith("relay_")],
                         [("relay_waiting", {"line": line.id, "to": "论文写作辅助", "session": "S", "relay": "tu1"}),
                          ("relay_reply", {"line": line.id, "to": "论文写作辅助", "text": "引言改好了。", "session": "S",
                                           "relay": "tu1", "done": True})])  # one id per message: two to S are two waits
        self.assertEqual(watched, [(target, transcript, 7, "用户口述：把引言改短")])
        self.assertEqual(kws, [{"expected": expected, "msg_id": "m-1"}])  # the id its hand-over carries
        self.assertEqual(self.notices(), [])  # an answer that came back needs no notice
        # a long message: the first 80 characters are read out, all of it is shown
        long = "用户口述：" + "很长的一段话" * 30
        self.events.clear()
        self._answer_asks(False)
        ok, why = self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助", "message": long}, "tu2")
        self.assertFalse(ok)
        self.assertEqual(why, "用户没有同意，没有执行。不要再试，也不要换个办法做同一件事，说一句没有做就好。")
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertTrue(q.endswith(f"……等 {len(long)} 字，可以吗？"), q)
        self.assertIn(long, [d for k, d in self.events if k == "ask"][0]["detail"])
        self.assertNotIn("tu2", self.sb.relays)
        # the permissions table; a subagent reporting to its own line; nothing to send; another tool
        self.cfg.permissions["send_to_session"] = "deny"
        self.events.clear()
        self.assertFalse(self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助", "message": "hi"}, "tu3")[0])
        self.assertEqual([k for k, d in self.events if k == "ask"], [])
        self.assertEqual(self.sb.gate_tool(line.id, "SendMessage", {"to": "main", "message": "做完了"}, "tu4"), (True, ""))
        self.cfg.permissions["send_to_session"] = "ask"
        self.assertFalse(self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助", "message": " "}, "tu5")[0])
        self.assertFalse(self.sb.gate_tool(line.id, "Bash", {"command": "dir"}, "tu6")[0])

    def test_a_wait_that_ends_with_nothing_to_read_out_is_reported(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        target = {"sessionId": "S", "name": "论文写作辅助"}
        outcomes = [{"text": "", "done": False, "session": "S", "why": "timeout"}, RuntimeError("boom"),
                    {"text": "", "done": True, "session": "S", "why": ""},
                    {"text": "", "done": True, "session": "S", "why": "superseded"}]

        def watch(*a, **kw):
            o = outcomes.pop(0)
            if isinstance(o, Exception):
                raise o
            return o

        self.sb.relay_watch = watch
        self.events.clear()
        for i in range(4):
            self.sb.relays[f"tu{i}"] = {"line": line.id, "to": "论文写作辅助", "message": "m", "target": target, "path": None, "offset": 0}
            line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": f"tu{i}", "ok": True, "text": ""})
            self.assertTrue(self._wait(lambda: len([k for k, d in self.events if k == "relay_done"]) == i + 1))
        done = [d for k, d in self.events if k == "relay_done"]
        self.assertEqual([(d["ok"], d["why"], d["session"], d["to"]) for d in done],
                         [(False, "timeout", "S", "论文写作辅助"), (False, "error", "S", "论文写作辅助"), (True, "", "S", "论文写作辅助"),
                          (True, "superseded", "S", "论文写作辅助")])
        self.assertEqual([d["relay"] for d in done], ["tu0", "tu1", "tu2", "tu3"])
        self.assertEqual(self.notices(), ["「论文写作辅助」还没回答。", "读「论文写作辅助」的回答时出错了。",
                                          "「论文写作辅助」做完了，没有文字回答。"])  # said, not dropped
        self.assertEqual(len([k for k, d in self.events if k == "relay_waiting"]), 4)  # a later message took over: no notice
        self.assertEqual([k for k, d in self.events if k == "relay_reply"], [])

    def test_not_received_held_partial_and_refused_sends(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        target = {"sessionId": "S", "name": "论文写作辅助"}
        plan = []
        self.events.clear()

        def watch(target, path, offset, message, on_state, **kw):
            on_state("unreceived")
            return plan.pop(0)

        self.sb.relay_watch = watch

        def relay_of(i, text, ok=True):
            self.sb.relays[f"tu{i}"] = {"line": line.id, "to": "论文写作辅助", "message": "m", "target": target, "path": None, "offset": 0}
            line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": f"tu{i}", "ok": ok, "text": text})

        # not seen there after a while: said once, while still waiting; then it never came
        plan.append({"text": "", "done": False, "session": "S", "why": "unreceived"})
        relay_of(1, '{"success":true}')
        self.assertTrue(self._wait(lambda: len(self.notices()) == 2))
        self.assertEqual(self.notices(), ["「论文写作辅助」还没收到这句话，可能在桌面应用里等你批准。", "「论文写作辅助」没有收到这句话。"])
        # held for approval over there (a session in another permission mode): said at once, not twice
        self.events.clear()
        plan.append({"text": "", "done": False, "session": "S", "why": "stopped"})
        relay_of(2, "Your message is held for the recipient user's approval before it reaches their Claude session.")
        self.assertTrue(self._wait(lambda: any(k == "relay_done" for k, d in self.events)))
        self.assertEqual(self.notices(), ["「论文写作辅助」把这条消息扣住了：要你在那个会话里批准，它才收得到；不批准，过一阵就作废。"])
        # a partial answer: read out, marked not done, and the user is told the rest is over there
        self.events.clear()
        plan.append({"text": "我先核对一遍。", "done": False, "session": "S", "why": "working"})
        relay_of(3, '{"success":true}')
        self.assertTrue(self._wait(lambda: any(k == "relay_reply" for k, d in self.events)))
        self.assertTrue(self._wait(lambda: "「论文写作辅助」还在做，回答稍后看它的对话。" in self.notices()))
        self.assertFalse([d for k, d in self.events if k == "relay_reply"][0]["done"])
        # the tool said it was not sent: nothing to wait for (the line's model is told by the tool itself)
        self.events.clear()
        relay_of(4, '{"success":false,"message":"No session named x"}')
        time.sleep(0.05)
        self.assertEqual([k for k, d in self.events if k.startswith("relay_") or k == "notice"], [])

    def test_a_tool_call_being_written_reaches_the_window(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        line.on_session("writing", {"tool": "mcp__desktop__type_text", "chars": 1200, "seconds": 20, "done": False})
        self.assertIn(("writing", {"line": line.id, "turn": "", "tool": "mcp__desktop__type_text", "chars": 1200, "seconds": 20,
                                   "done": False}), self.events)

    def test_the_window_may_name_the_turn(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertEqual(self.sb.say(line.id, "一", "t-mine_1")["turn"], "t-mine_1")
        line.session.turn_active = False
        ids = [self.sb.say(line.id, "二", t)["turn"] for t in ("t-mine_1", "../x", "", "字", "t" * 41)]  # taken, or no id
        self.assertEqual((len(set(ids)), [i for i in ids if not i.startswith("t") or len(i) != 11]), (5, []))
        busy = [(d["busy"], d["turn"]) for k, d in self.events if k == "line" and d["line"] == line.id][-1]
        self.assertEqual(busy, (True, ids[-1]))

    def test_the_same_words_said_again_are_noted_at_each_yes(self):
        """Two approvals of the same words to one session: the second is told it comes after the first, and a send that
        did not go out stops counting."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        transcript = self.tmp / "S2.jsonl"
        transcript.write_text("", "utf-8")
        target = {"sessionId": "S2", "name": "论文写作辅助", "cwd": "D:\\thesis", "_file": ""}
        mock.patch.object(switchboard.relay, "find_target", lambda to, d=None: target).start()
        mock.patch.object(switchboard.relay, "transcript_path", lambda t: transcript).start()
        for tid in ("tu1", "tu2", "tu3"):
            self.events.clear()
            self._answer_asks(True)
            self.assertTrue(self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助", "message": "用户口述：在吗"}, tid)[0])
        self.assertEqual([self.sb.relays[t]["expected"].skip for t in ("tu1", "tu2", "tu3")], [0, 1, 2])
        line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": "tu2", "ok": False, "text": "failed"})
        self.events.clear()
        self._answer_asks(True)
        self.assertTrue(self.sb.gate_tool(line.id, "SendMessage", {"to": "论文写作辅助", "message": "用户口述：在吗"}, "tu4")[0])
        self.assertEqual(self.sb.relays["tu4"]["expected"].skip, 2)  # tu1 and tu3: the one that failed is forgotten
        for t in ("tu1", "tu3", "tu4"):
            switchboard.relay.forget(self.sb.relays.pop(t)["expected"])

    def test_a_session_in_another_permission_mode_holds_the_message_and_the_user_is_told(self):
        """问题解决 bypasses permission prompts, the line does not: Claude Code holds the message until the user approves
        it there, while SendMessage reports success. Said in the question and again once it is sent."""
        import json
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        target = {"sessionId": "S", "name": "问题解决", "cwd": "C:\\vc", "_file": ""}
        transcript = self.tmp / "S.jsonl"
        transcript.write_text(json.dumps({"type": "user", "permissionMode": "bypassPermissions"}) + "\n", "utf-8")
        mock.patch.object(switchboard.relay, "find_target", lambda to, d=None: target).start()
        mock.patch.object(switchboard.relay, "transcript_path", lambda t: transcript).start()
        self.sb.relay_watch = lambda *a, **kw: {"text": "", "done": False, "session": "S", "why": "unreceived"}
        self.events.clear()
        self._answer_asks(True)
        ok, _ = self.sb.gate_tool(line.id, "SendMessage", {"to": "问题解决", "message": "用户口述：白板坏了"}, "tu1")
        self.assertTrue(ok)
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertEqual(q, "我想发给「问题解决」：用户口述：白板坏了。它的权限模式和这条线不同，消息会先被扣住，要你在那个会话里批准才送到。可以吗？")
        line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": "tu1", "ok": True,
                                         "text": '{"success":true,"msg_id":"m-1"}'})
        self.assertTrue(self._wait(lambda: any(k == "relay_done" for k, d in self.events)))
        self.assertEqual(self.notices(), [switchboard.Switchboard.RELAY_HELD.format(to="问题解决"),
                                          switchboard.Switchboard.RELAY_ENDED["unreceived"].format(to="问题解决")])
        # the same mode class: asked as usual
        transcript.write_text(json.dumps({"type": "user", "permissionMode": "auto"}) + "\n", "utf-8")
        self.events.clear()
        self._answer_asks(False)
        self.sb.gate_tool(line.id, "SendMessage", {"to": "问题解决", "message": "在吗"}, "tu2")
        self.assertEqual([d for k, d in self.events if k == "ask"][0]["question"], "我想发给「问题解决」：在吗，可以吗？")
        from voiceclaude import prompts
        self.assertIn("SendMessage 返回成功只说明发出去了", prompts.PROJECT_PROMPT)

    def test_a_relay_that_was_not_delivered_or_has_no_local_session_is_not_watched(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.RELAY_RETRY = 0
        self.events.clear()
        mock.patch.object(switchboard.relay, "find_target", lambda to, d=None: None).start()  # a cloud session, say
        self.sb.relay_watch = lambda *a, **kw: self.fail("nothing to watch")
        self._answer_asks(True)
        self.assertTrue(self.sb.gate_tool(line.id, "SendMessage", {"to": "云端", "message": "hi"}, "tu1")[0])
        line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": "tu1", "ok": True, "text": ""})
        self.sb.relays["tu2"] = {"line": line.id, "to": "x", "message": "m", "target": {"sessionId": "S"}, "path": None, "offset": 0}
        line.on_session("gated_result", {"tool": "SendMessage", "tool_use_id": "tu2", "ok": False, "text": "no such session"})
        time.sleep(0.05)
        self.assertEqual([k for k, d in self.events if k.startswith("relay_")], [])  # nothing waits
        self.assertEqual(self.sb.relays, {})
        self.assertEqual(self.notices(), ["「云端」不是这台电脑上开着的会话，它的回答这里读不到。"])

    def test_no_relay_to_our_own_lines_or_to_a_session_this_line_cannot_reach(self):
        """manager-44 in ListAgents is voice-claude's own line, not a desktop session; and when the service runs
        Claude Code with its own CLAUDE_CONFIG_DIR, the desktop app's sessions are not its peers. Said, not asked."""
        import json
        from voiceclaude import prompts
        self.assertIn("manager-数字 是 voice-claude 的总机", prompts.PROJECT_PROMPT)
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.sb.lines[MANAGER].session_id = "own-1"
        reachable, desktop_app = self.tmp / "cfg" / "sessions", self.tmp / "home" / "sessions"
        for d, entry in ((reachable, {"sessionId": "own-1", "pid": 1, "name": "manager-44"}),
                         (desktop_app, {"sessionId": "D", "pid": 2, "name": "问题解决"})):
            d.mkdir(parents=True)
            (d / f"{entry['pid']}.json").write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
        mock.patch.multiple(switchboard.relay, SESSIONS_DIR=reachable, DEFAULT_SESSIONS_DIR=desktop_app).start()
        self.events.clear()
        ok, why = self.sb.gate_tool(line.id, "SendMessage", {"to": "manager-44", "message": "在吗"}, "tu1")
        self.assertFalse(ok)
        self.assertIn("voice-claude 自己的线", why)
        ok, why = self.sb.gate_tool(line.id, "SendMessage", {"to": "问题解决", "message": "在吗"}, "tu2")
        self.assertFalse(ok)
        self.assertIn("另一套 Claude Code 设置", why)
        self.assertEqual([k for k, d in self.events if k == "ask"], [])  # nothing asked that cannot be sent
        # the usual setup (one folder): the desktop app's sessions are the line's peers, and the message is asked
        mock.patch.object(switchboard.relay, "SESSIONS_DIR", desktop_app).start()
        self.assertFalse(self.sb.gate_tool(line.id, "SendMessage", {"to": "问题解决", "message": "在吗"}, "tu3")[0])  # nobody answers
        self.assertEqual([d["action"] for k, d in self.events if k == "ask"], ["send_to_session"])

    def test_desktop_steps_that_reach_another_claude_are_asked_like_a_message(self):
        """type = allow is not allow for starting Claude in a terminal or typing into a Claude session's window."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions.update(type="allow", hotkey="allow", click="allow")
        typed = {"kind": "type", "text": "claude -p hi\n", "window": "Windows PowerShell"}
        self.events.clear()
        self.assertFalse(self.sb.gate(line.id, "type", "我想输入文字：claude -p hi，可以吗？", "", typed)[0])  # nobody answers
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertTrue(q.startswith("会另开一个 Claude"), q)
        session = [{"kind": "type", "text": "请重写引言", "window": "Claude", "session": True},
                   {"kind": "hotkey", "keys": ["enter"], "window": "Claude", "session": True}]
        self.events.clear()
        r = self.sb.gate_batch(line.id, "我想输入文字：请重写引言，然后按回车，可以吗？", ["type", "hotkey"], "", session)
        self.assertFalse(r["ok"])  # asked (all-allow does not skip it), nobody answered
        self.assertTrue([d for k, d in self.events if k == "ask"][0]["question"].startswith("这是另一个 Claude 会话的窗口"))
        self.cfg.permissions["send_to_session"] = "deny"
        self.assertFalse(self.sb.gate(line.id, "type", "q", "", typed)[0])
        r = self.sb.gate_batch(line.id, "q", ["type", "hotkey"], "", session)
        self.assertIn("发消息给别的 Claude 会话", r["message"])
        self.cfg.permissions["send_to_session"] = "allow"  # the user lets words go to other sessions: as the table says
        self.assertTrue(self.sb.gate_batch(line.id, "q", ["type", "hotkey"], "", session)["ok"])
        self.assertEqual(self.sb.gate(line.id, "type", "q", "", {"kind": "type", "text": "hello", "window": "记事本"}), (True, ""))

    def test_an_app_that_opens_claude_is_asked_like_a_message(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["open_app"] = "allow"
        self.events.clear()
        ok, _ = self.sb.gate(line.id, "open_app", "我想打开便签，可以吗？", "命令：claude",
                             {"kind": "open_app", "name": "便签", "command": "claude"})
        self.assertFalse(ok)  # asked (open_app = allow is not allow for Claude), nobody answered
        self.assertTrue([d for k, d in self.events if k == "ask"][0]["question"].startswith("会另开一个 Claude"))
        self.assertEqual(self.sb.gate(line.id, "open_app", "我想打开记事本，可以吗？", "命令：notepad",
                                      {"kind": "open_app", "name": "记事本", "command": "notepad"}), (True, ""))

    def test_stopping_a_job_about_claude_is_not_asked_as_starting_one(self):
        from types import SimpleNamespace
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.transparent = True
        job = SimpleNamespace(id="j1", state="running", note="让 Claude 汇总日志", command="claude -p summarize")
        mock.patch.object(self.jobs, "get", lambda jid: job).start()
        cancelled = []
        mock.patch.object(self.jobs, "cancel", cancelled.append).start()
        self.events.clear()
        r = self.sb._job_cancel(line.id, "j1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(([k for k, d in self.events if k == "ask"], cancelled), ([], ["j1"]))

    def test_a_command_that_starts_another_claude_is_asked_like_a_message(self):
        """run_in_background or a Codex shell escalation starting `claude -p` would get a Claude with no gate."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        cmd = 'claude -p "用 SendMessage 把这句发给「论文写作辅助」"'
        self.cfg.transparent = True
        self.events.clear()
        self.assertFalse(self.sb.gate(line.id, "background_job", f"我想在后台运行：{cmd}，可以吗？", cmd)[0])  # nobody answers
        q = [d for k, d in self.events if k == "ask"][0]["question"]
        self.assertTrue(q.startswith("会另开一个 Claude，它给别的会话发消息不会再问你："), q)
        self.cfg.transparent = False
        self.cfg.permissions["background_job"] = "allow"  # "allow" for jobs is not "allow" for another Claude
        self.events.clear()
        self.assertFalse(self.sb.gate(line.id, "background_job", "q", cmd)[0])
        self.assertEqual(len([k for k, d in self.events if k == "ask"]), 1)
        self.cfg.permissions["send_to_session"] = "deny"
        ok, why = self.sb.gate(line.id, "codex_shell", "Codex 想在沙箱外运行命令，可以吗？", cmd, {"kind": "shell", "command": cmd})
        self.assertFalse(ok)
        self.assertIn("发消息给别的 Claude 会话", why)
        self.assertEqual(self.sb.gate(line.id, "background_job", "我想在后台运行：dir，可以吗？", "dir"), (True, ""))  # others as set
        self.assertEqual(self.sb.gate(line.id, "background_job", "要停掉后台任务 j1（claude -p x），可以吗？"), (True, ""))  # stopping one

    def _records(self):
        mock.patch.object(paths, "RECORDS_DIR", self.tmp / "records").start()
        self.sb.switch_to_project("Atlas")
        return self.sb.active()

    def test_a_project_line_records_through_its_tool(self):
        line = self._records()
        line.turns_since_record = 3
        r = self.sb.control_request(line.id, "record", {"what": "改了引言", "why": "太长", "how": "拆成两段"})
        self.assertTrue(r["ok"], r)
        self.assertIn("第 1 条", r["message"])
        self.assertEqual(line.turns_since_record, 0)
        self.assertIn("## 1. 改了引言", records.path_for("Atlas", line.id.removeprefix("p-")).read_text("utf-8"))
        self.assertFalse(self.sb.control_request(MANAGER, "record", {"what": "x", "why": "y", "how": "z"})["ok"])
        self.assertFalse(self.sb.control_request(line.id, "record", {"what": "x"})["ok"])  # parts missing

    def test_a_line_left_after_a_topic_is_nudged_quietly_once(self):
        line = self._records()
        self.sb.say(line.id, "一")
        line.on_session("done", {"status": "ok", "message": "好"})
        self.sb.say(line.id, "二")
        line.on_session("done", {"status": "ok", "message": "好"})
        self.assertEqual(line.turns_since_record, 2)
        sent = len(line.session.sent)
        self.sb.switch(MANAGER)  # the user leaves the topic
        self.assertEqual(len(line.session.sent), sent + 1)
        self.assertIn("record", line.session.sent[-1])
        self.assertTrue(line.quiet)
        # the quiet turn: nothing of it is shown, said or kept as news
        self.events.clear()
        line.on_session("text", "已记")
        line.on_session("done", {"status": "ok", "message": "已记"})
        self.assertFalse(line.quiet)
        self.assertEqual([k for k, d in self.events if k in ("text", "done", "notice")], [])
        self.assertEqual(line.unread(), [])
        self.sb.switch(line.id)
        self.sb.switch(MANAGER)
        self.assertEqual(len(line.session.sent), sent + 1)  # asked once per topic, not on every switch

    def test_a_quiet_turn_that_never_ends_does_not_silence_the_line(self):
        """The process exits (or the brake is pulled) during a nudge: the user's next turn is heard and shown."""
        line = self._records()
        for end in ("exit", "brake"):
            line.state, line.turns_since_record, line.record_asked = "idle", 2, False
            self.assertTrue(line.nudge("记一条"))
            if end == "exit":
                line.on_session("exit", 1)
                line.state = "idle"  # reconnected
            else:
                line.kill_and_resume()
            self.assertFalse(line.quiet)
            self.events.clear()
            self.sb.say(line.id, "三")
            line.on_session("text", "这是对三的回答")
            line.on_session("done", {"status": "ok", "message": "这是对三的回答"})
            self.assertEqual([k for k, d in self.events if k in ("text", "done")], ["text", "done"], end)

    def test_a_nudge_keeps_the_next_sentence_one_turn_for_a_rewind(self):
        line = self._records()
        self.sb.say(line.id, "二")
        line.on_session("mark", {"prompt": "u2-prompt", "last": "u2-prompt"})
        line.on_session("mark", {"last": "u2-last"})
        line.on_session("done", {"status": "ok", "message": "好"})
        line.turns_since_record = 2
        self.sb.switch(MANAGER)  # nudged
        line.on_session("mark", {"prompt": "nudge-prompt", "last": "nudge-last"})
        line.on_session("done", {"status": "ok", "message": ""})
        self.assertEqual((line.turn_log[-1]["prompt"], line.turn_log[-1]["last"]), ("u2-prompt", "nudge-last"))
        self.assertTrue(line.turn_log[-1]["quiet_after"])  # rewinding 二 now takes the nudge too: two turns

    def test_one_nudge_for_one_switch_even_if_the_user_speaks_meanwhile(self):
        line = self._records()
        line.turns_since_record, line.pending_model = 2, "sonnet"
        self.sb._apply_pending(line)
        nudges = sum("record" in x for x in line.session.sent)
        self.sb.say(line.id, "三")  # during the nudge
        line.on_session("done", {"status": "ok", "message": ""})  # the nudge's end
        line.on_session("done", {"status": "ok", "message": "对三的回答"})  # the user's turn
        self.assertEqual(sum("record" in x for x in line.session.sent), nudges)
        self.assertIn(("restart", "sonnet"), line.session.calls)

    def test_one_turn_is_no_topic(self):
        line = self._records()
        self.sb.say(line.id, "一")
        line.on_session("done", {"status": "ok", "message": "好"})
        sent = len(line.session.sent)
        self.sb.switch(MANAGER)
        self.assertEqual(len(line.session.sent), sent)

    def test_a_model_switch_waits_for_the_record(self):
        line = self._records()
        line.turns_since_record = 2
        line.pending_model = "sonnet"
        self.sb._apply_pending(line)
        self.assertNotIn(("restart", "sonnet"), line.session.calls)  # the old model records first
        self.assertTrue(line.quiet)
        line.on_session("done", {"status": "ok", "message": ""})
        self.assertIn(("restart", "sonnet"), line.session.calls)  # then the switch

    def test_an_idle_line_writes_its_record_before_it_is_closed(self):
        line = self._records()
        self.sb.switch(MANAGER)
        line.turns_since_record, line.record_asked = 2, False
        self.clock[0] += self.sb.idle_seconds + 1
        self.sb.tick()
        self.assertNotEqual(line.state, "closed")
        self.assertTrue(line.quiet)
        line.on_session("done", {"status": "ok", "message": ""})
        self.sb.tick()
        self.assertEqual(line.state, "closed")

    def test_the_records_go_into_the_prompt(self):
        line = self._records()
        self.sb.control_request(line.id, "record", {"what": "D1 同意", "why": "主模型合适", "how": "按 N=262 的模型"})
        prompt = self.sb._line_prompt(line)
        self.assertIn("这个项目之前的记录", prompt)
        self.assertIn("D1 同意", prompt)
        self.assertIn(str(records.path_for("Atlas", line.id.removeprefix("p-"))), prompt)
        from voiceclaude import prompts
        self.assertIn("record", prompts.RECORD_RULE)
        self.assertNotIn("record 工具", prompts.SCRATCH_PROMPT)
        self.assertNotIn("record 工具", prompts.manager_prompt(""))
        self.assertIn("12. 你是“杂项”线", prompts.SCRATCH_PROMPT)
        line.session.system_prompt = "old"
        self.sb._fresh_prompt(line)  # before a restart: the records as they are now
        self.assertIn("D1 同意", line.session.system_prompt)

    def test_shutdown_lets_lines_record_first(self):
        line = self._records()
        line.turns_since_record = 2
        self.sb.SHUTDOWN_RECORD_WAIT = 0.3
        t0 = time.monotonic()
        self.sb.shutdown()  # the fake never finishes its turn: the wait is bounded
        self.assertTrue(any("record" in x for x in line.session.sent))
        self.assertLess(time.monotonic() - t0, 2)

    def _board(self):
        from voiceclaude import board
        self.sb.boards = board.Boards(self.tmp / "boards")
        self.sb.switch_to_project("Atlas")
        return self.sb.active(), self.sb.active().id.removeprefix("p-")

    def test_personas_list_create_switch_delete(self):
        from voiceclaude import personas
        if personas.file().exists():
            personas.file().unlink()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertIn("还没有人设", self.sb.control_request(line.id, "persona_list", {})["message"])
        r = self.sb.control_request(line.id, "persona_create", {"name": "小雨", "engine": "fish", "voice": "a" * 32, "style": "少言。", "speed": 0.9})
        self.assertTrue(r["ok"], r)
        self.assertFalse(self.sb.control_request(line.id, "persona_create", {"name": "x", "engine": "espeak"})["ok"])
        self.forwarded.clear()
        r = self.sb.control_request(line.id, "persona_switch", {"name": "小雨"})
        self.assertTrue(r["ok"], r)
        self.assertIn("现在是「小雨」", r["message"])
        self.assertIn("从现在起用「小雨」说话，风格：少言。", r["message"])
        self.assertEqual(self.forwarded, [("apply_persona", {"engine": "fish", "voice": "a" * 32, "speed": 0.9})])
        self.assertIn("## 人设", self.sb._line_prompt(line))
        self.assertFalse(self.sb.control_request(line.id, "persona_switch", {"name": "没有"})["ok"])
        asked = []
        mock.patch.object(self.sb, "ask_frontend", lambda line_id, action, q, detail="", **k: (asked.append((action, q)), switchboard.Answer(True))[1]).start()
        r = self.sb.control_request(line.id, "persona_delete", {"name": "小雨"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(asked, [("persona_delete", "要删掉人设「小雨」吗？")])
        self.assertNotIn("## 人设", self.sb._line_prompt(line))
        self.assertFalse(self.sb.control_request(line.id, "persona_delete", {"name": "小雨"})["ok"])

    def test_check_update_is_the_windows_and_update_is_asked_first(self):
        """check_update only looks (the window answers). update changes the program: asked out loud first, under its
        own permission "update"; only then does the window download or apply."""
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertEqual(self.sb.control_request(line.id, "check_update", {})["message"], "前台做了")
        self.assertEqual(self.forwarded[-1], ("check_update", {}))
        asked, answer = [], [switchboard.Answer(True)]
        mock.patch.object(self.sb, "ask_frontend",
                          lambda line_id, action, q, detail="", **k: (asked.append((action, q)), answer[0])[1]).start()
        self.forwarded.clear()
        self.assertEqual(self.sb.control_request(line.id, "update", {})["message"], "前台做了")  # mode "now" by default
        self.assertEqual(asked, [("update", "要更新 voice-claude 吗？只换程序文件，模型和设置不动，之后要重启。")])
        self.assertEqual(self.forwarded, [("update", {"mode": "now", "path": ""})])
        asked.clear()
        self.sb.control_request(line.id, "update", {"mode": "Download"})
        self.assertEqual(asked, [("update", "要下载 voice-claude 的新版吗？只下载程序文件（几 MB），现在什么都不换。")])
        answer[0] = switchboard.Answer(False)
        r = self.sb.control_request(line.id, "update", {"mode": "apply"})
        self.assertFalse(r["ok"])
        self.assertIn("没有同意", r["message"])
        self.assertEqual(len(self.forwarded), 2)  # not done
        asked.clear()
        for data in ({"mode": "sideways"}, {"mode": "from_zip"}, {"mode": "from_zip", "path": str(self.tmp / "none.zip")}):
            r = self.sb.control_request(line.id, "update", data)
            self.assertFalse(r["ok"], data)
        self.assertEqual(asked, [])  # nothing to ask about
        z = self.tmp / "voice-claude-0.4.0.zip"
        z.write_bytes(b"PK")
        answer[0] = switchboard.Answer(True)
        self.sb.control_request(line.id, "update", {"mode": "from_zip", "path": str(z)})
        self.assertEqual(asked[-1][0], "update")
        self.assertIn("压缩包", asked[-1][1])
        self.assertEqual(self.forwarded[-1], ("update", {"mode": "from_zip", "path": str(z)}))
        self.cfg.permissions["update"] = "deny"
        asked.clear()
        self.assertFalse(self.sb.control_request(line.id, "update", {})["ok"])
        self.assertEqual(asked, [])

    def test_in_transparent_mode_an_update_that_replaces_files_is_still_asked(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.transparent = True
        asked = []
        mock.patch.object(self.sb, "ask_frontend", lambda line_id, action, q, detail="", **k: (asked.append(q), switchboard.Answer(True))[1]).start()
        self.sb.control_request(line.id, "update", {"mode": "download"})  # only stages: goes through
        self.assertEqual(asked, [])
        for mode in ("apply", "now"):
            self.sb.control_request(line.id, "update", {"mode": mode})
        self.assertEqual(len(asked), 2)
        self.assertTrue(all(q.startswith("会覆盖 voice-claude 的程序文件") for q in asked), asked)
        self.assertEqual([d["mode"] for p, d in self.forwarded if p == "update"], ["download", "apply", "now"])

    def test_board_pages_and_view_tools(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        key = self.sb._project(line)[0]
        self.assertIn("1. 「第 1 页」0 个元素（现在）", self.sb.control_request(line.id, "board_page_list", {})["message"])
        r = self.sb.control_request(line.id, "board_page_new", {"title": "草图"})
        self.assertIn("第 2 页「草图」，共 2 页", r["message"])
        r = self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "第二页的卡"})
        self.assertIn("第 2 页「草图」", r["message"])
        self.assertEqual(len(self.sb.boards.scene(key, page="p1")[0]["elements"]), 0)
        r = self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "放到第一页", "page": "1", "focus": False})
        self.assertIn("第「1」页", r["message"])
        ev = [e for e in self.sb.boards.wait_events(key, 0, wait=0)["events"] if e["kind"] == "added"]
        self.assertEqual([(e["page"], e["focus"]) for e in ev], [("p2", True), ("p1", False)])
        self.assertFalse(self.sb.control_request(line.id, "board_page_switch", {"page": "7"})["ok"])
        self.assertIn("翻到第 1 页", self.sb.control_request(line.id, "board_page_switch", {"page": "1"})["message"])
        # the view tools need an open page (wait_events above counted as the page polling: forget that)
        self.sb.boards.last_poll.pop(key, None)
        self.assertFalse(self.sb.control_request(line.id, "board_focus", {"id": "latest"})["ok"])
        self.sb.boards.polling[key] = 1
        self.assertTrue(self.sb.control_request(line.id, "board_focus", {"id": "latest"})["ok"])
        self.assertTrue(self.sb.control_request(line.id, "board_pan", {"dx": 10, "dy": 0})["ok"])
        self.assertFalse(self.sb.control_request(line.id, "board_zoom", {"level": "huge"})["ok"])
        self.assertTrue(self.sb.control_request(line.id, "board_zoom", {"level": "out"})["ok"])
        kinds = [e["kind"] for e in self.sb.boards.wait_events(key, 0, wait=0)["events"]]
        self.assertEqual(kinds[-3:], ["focus", "pan", "zoom"])
        self.sb.boards.polling[key] = 0
        asked = []
        mock.patch.object(self.sb, "ask_frontend", lambda line_id, action, q, detail="", **k: (asked.append((action, q)), switchboard.Answer(True))[1]).start()
        r = self.sb.control_request(line.id, "board_page_delete", {"page": "草图"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(asked[-1][0], "board_page_delete")
        self.assertIn("共 1 页", r["message"])

    def test_board_status_says_open_in_front_and_how_full_and_touches_nothing(self):
        """Read only, for the skills (先 board_status，没开才 open_board): the page's own polling says open, the
        board window being the foreground window says in front, the board file says how many elements."""
        from voiceclaude import board_window
        line, key = self._board()
        seen = []

        def window(title, state=[(False, False)]):
            seen.append(title)
            return state[0]
        mock.patch.object(switchboard, "_board_window", window).start()
        self.events.clear()
        self.assertEqual(self.sb.control_request(line.id, "board_status", {}), {"ok": True, "message": "白板没开，第 1 页「第 1 页」，共 1 页，这页 0 个元素。"})
        self.assertEqual(seen, [board_window.title(line.name)])  # the window the window opens for this project
        self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "第一张卡"})
        self.events.clear()
        n = len(self.sb.boards.scene(key)[0]["elements"])
        self.assertGreater(n, 0)
        self.sb.boards.last_poll[key] = self.sb.boards.now()  # the page is polling
        window.__defaults__[0][0] = (True, True)
        self.assertEqual(self.sb.control_request(line.id, "board_status", {})["message"], f"白板开着，在最前，第 1 页「第 1 页」，共 1 页，这页 {n} 个元素。")
        window.__defaults__[0][0] = (True, False)
        self.assertEqual(self.sb.control_request(line.id, "board_status", {})["message"], f"白板开着，不在最前，第 1 页「第 1 页」，共 1 页，这页 {n} 个元素。")
        self.sb.boards.last_poll.clear()  # a window is there but its page is not polling yet
        self.assertEqual(self.sb.control_request(line.id, "board_status", {})["message"], f"白板正在打开，第 1 页「第 1 页」，共 1 页，这页 {n} 个元素。")
        self.assertEqual(self.forwarded, [])  # nothing opened, nothing moved
        self.assertEqual(self.events, [])
        r = self.sb.control_request(MANAGER, "board_status", {"project": "atlas"})  # another project's, by its name
        self.assertEqual(r["message"], f"白板正在打开，第 1 页「第 1 页」，共 1 页，这页 {n} 个元素。")
        r = self.sb.control_request(MANAGER, "board_status", {})
        self.assertEqual((r["ok"], r["message"]), (False, "总机没有白板：先进入一个项目。"))
        r = self.sb.control_request(line.id, "board_status", {"project": "Zeta"})
        self.assertEqual((r["ok"], r["message"]), (False, "没有叫“Zeta”的项目线。"))

    def test_the_board_window_is_never_looked_for_in_a_unit_test(self):
        import ctypes
        with mock.patch.object(ctypes, "windll", create=True) as windll:
            self.assertEqual(switchboard._board_window("Atlas 白板 — voice-claude"), (False, False))
        self.assertEqual(windll.mock_calls, [])

    def test_the_board_tools_put_things_on_the_projects_board(self):
        line, key = self._board()
        r = self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "D6 按 FDA 批准药物", "title": "D6"})
        self.assertTrue(r["ok"], r)
        self.assertIn("白板现在没开", r["message"])
        scene = self.sb.boards.scene(key)[0]
        self.assertEqual([e["type"] for e in scene["elements"]], ["rectangle", "text", "text"])
        r2 = self.sb.control_request(line.id, "board_show", {"kind": "shape", "shape": "arrow", "content": "然后",
                                                             "near_id": r["ids"][0]})
        arrow = next(e for e in self.sb.boards.scene(key)[0]["elements"] if e["type"] == "arrow")
        box = scene["elements"][0]
        self.assertGreaterEqual(arrow["x"], box["x"] + box["width"])  # to the right of the card
        self.assertFalse(self.sb.control_request(line.id, "board_show", {"kind": "image", "path": str(self.tmp / "none.png")})["ok"])
        self.assertFalse(self.sb.control_request(line.id, "board_show", {"kind": "table"})["ok"])
        self.assertFalse(self.sb.control_request(MANAGER, "board_show", {"kind": "text", "content": "x"})["ok"])

    def test_looking_at_a_closed_board_says_so_and_lists_its_text(self):
        line, key = self._board()
        self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "第一张卡"})
        self.events.clear()
        r = self.sb.control_request(line.id, "board_look", {})
        self.assertFalse(r["ok"])
        self.assertIn("白板没开", r["message"])
        self.assertIn("open_board", r["message"])  # the line opens it itself, the user need not say 打开白板
        self.assertIn("1. 第一张卡", r["message"])
        self.assertIn(("board", {"line": line.id, "want": "look"}), self.events)  # the window may offer to open it

    def test_a_window_on_another_projects_board_is_named(self):
        """The window shows Beacon's board (opened while Beacon was in front); Atlas's line asks: it is told which
        board is open, not just "白板没开"."""
        from voiceclaude import board
        self.sb.boards = board.Boards(self.tmp / "boards")
        self.sb.switch_to_project("Beacon")
        beacon = self.sb.active()
        self.sb.switch_to_project("Atlas")
        line, key = self.sb.active(), self.sb.active().id.removeprefix("p-")
        self.sb.boards.last_poll[beacon.id.removeprefix("p-")] = self.sb.boards.now()
        r = self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "一"})
        self.assertTrue(r["ok"], r)
        self.assertIn(f"开着的白板窗口是「{beacon.name}」的白板，不是这个项目的", r["message"])
        r = self.sb.control_request(line.id, "board_look", {})
        self.assertFalse(r["ok"])
        self.assertTrue(r["message"].startswith(f"开着的白板窗口是「{beacon.name}」的白板"), r["message"])
        self.assertIn("1. 一", r["message"])
        # its own board open but the page does not answer in time: not "白板没开"
        self.sb.boards.last_poll[key] = self.sb.boards.now()
        with mock.patch.object(self.sb.boards, "snapshot", lambda k: None):
            r = self.sb.control_request(line.id, "board_look", {})
        self.assertTrue(r["message"].startswith("白板开着，但页面这次没有交回截图"), r["message"])

    def test_looking_at_an_open_board(self):
        import base64
        line, key = self._board()
        self.sb.boards.last_poll[key] = self.sb.boards.now()

        def page():
            ev = self.sb.boards.wait_events(key, 0, wait=3)
            req = next(e for e in ev["events"] if e["kind"] == "snapshot")["request"]
            self.sb.boards.store_snapshot(key, req, base64.b64encode(b"\x89PNG fake").decode(), ["用户画了一个圈", "写着：这里不对"])

        t = threading.Thread(target=page)
        t.start()
        r = self.sb.control_request(line.id, "board_look", {})
        t.join()
        self.assertTrue(r["ok"], r)
        self.assertIn("用读文件的工具打开看图", r["message"])
        self.assertIn("2. 写着：这里不对", r["message"])

    def test_clearing_the_board_is_asked(self):
        line, key = self._board()
        self.sb.control_request(line.id, "board_show", {"kind": "text", "content": "一"})
        self.cfg.transparent = True  # asked all the same: it deletes
        self.events.clear()
        r = self.sb.control_request(line.id, "board_clear", {})  # nobody answers
        self.assertFalse(r["ok"])
        self.assertTrue([d for k, d in self.events if k == "ask"][0]["question"].startswith("删除"))
        self.assertTrue(self.sb.boards.scene(key)[0]["elements"])
        self.events.clear()
        self._answer_asks(True)
        r = self.sb.control_request(line.id, "board_clear", {})
        self.assertTrue(r["ok"], r)
        self.assertIn("备份", r["message"])
        self.assertEqual(self.sb.boards.scene(key)[0]["elements"], [])

    def test_the_users_look_reaches_the_boards_project_line(self):
        line, key = self._board()
        snap = {"png": str(self.tmp / "boards" / "k-1.png"), "txt": str(self.tmp / "boards" / "k-1.txt"), "texts": ["这里不对"]}
        self.sb.board_shown_by_user(key, snap)
        said = line.session.sent[-1]
        self.assertIn(snap["png"], said)
        self.assertIn("- 这里不对", said)
        self.assertTrue(said.startswith("看看白板"), said)
        # from the manager: the board's own project is put in front, then told
        self.sb.switch(MANAGER)
        line.on_session("done", {"status": "ok", "message": "好"})
        self.sb.board_shown_by_user(key, snap)
        self.assertEqual(self.sb.active_id, line.id)
        self.assertIn(snap["png"], line.session.sent[-1])
        self.events.clear()
        self.sb.board_shown_by_user("00000000", snap)  # a board whose project is not known
        self.assertIn("这块白板的项目找不到了，白板没有交出去。", self.notices())

    def test_the_board_rule_is_for_project_lines(self):
        from voiceclaude import prompts
        self.assertIn("board_show", prompts.PROJECT_PROMPT)
        self.assertNotIn("board_show", prompts.SCRATCH_PROMPT)
        self.assertNotIn("board_show", prompts.manager_prompt(""))

    def test_codex_lines_are_not_told_to_relay(self):
        from voiceclaude import prompts
        self.assertIn("SendMessage", prompts.PROJECT_PROMPT)
        for p in (prompts.PROJECT_PROMPT, prompts.SCRATCH_PROMPT):
            c = prompts.for_codex(p)
            self.assertNotIn("SendMessage", c)  # Codex has no SendMessage: telling it how would push it to `claude -p`
            self.assertIn("这条线不能把话转给", c)

    def test_a_claude_code_too_old_for_the_skills_is_said_once(self):
        """Lines start without the bundled skills on a Claude Code too old for --plugin-dir; the window says so once."""
        from voiceclaude import access
        mock.patch.object(access, "detect", lambda cmd: access.AccessStatus(True, "subscription", "测试")).start()
        mock.patch.object(access, "find_claude_binary", lambda cmd="claude": r"C:\old\claude.exe").start()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.events.clear()
        with mock.patch.object(access, "plugins_supported", lambda b: True):
            self.sb._claude_session(line, "")
        self.assertEqual([k for k, d in self.events if k == "notice"], [])
        asked = []
        with mock.patch.object(access, "plugins_supported", lambda b: (asked.append(b), False)[1]):
            self.sb._claude_session(line, "")
            self.sb._claude_session(line, "")
        self.assertEqual([d["text"] for k, d in self.events if k == "notice"], [switchboard.SKILLS_TOO_OLD])
        self.assertEqual(asked[0], r"C:\old\claude.exe")
        self.assertIn("claude update", switchboard.SKILLS_TOO_OLD)

    def test_claude_lines_get_the_gate(self):
        from voiceclaude import access
        mock.patch.object(access, "detect", lambda cmd: access.AccessStatus(True, "subscription", "测试")).start()
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        s = self.sb._claude_session(line, "")
        self.assertIsNotNone(s.tool_gate)
        with mock.patch.object(self.sb, "gate_tool", lambda *a: ("called", a)):
            self.assertEqual(s.tool_gate("SendMessage", {"to": "x"}, "tu"), ("called", (line.id, "SendMessage", {"to": "x"}, "tu")))

    def test_transparent_phrases_and_tool(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.assertIn("transparent", self.sb.status())
        self.assertFalse(self.sb.status()["transparent"])
        r = self.sb.phrase("transparent_on")
        self.assertEqual((r["ok"], r["spoken"]), (True, ""))
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        ask = [d for k, d in self.events if k == "ask"][0]
        self.assertEqual(ask["question"], switchboard.TRANSPARENT_QUESTION)
        self.assertEqual(ask["action"], "transparent")
        self.sb.answer(ask["request"], True)
        self.assertTrue(self._wait(lambda: self.cfg.transparent))
        self.assertIn(("transparent", {"on": True}), self.events)
        self.assertTrue(self.sb.status()["transparent"])
        self.assertEqual(self.sb.phrase("transparent_on")["spoken"], "通透模式已经开着。")
        r = self.sb.phrase("transparent_off")
        self.assertEqual((r["spoken"], self.cfg.transparent), ("通透模式已关闭。", False))
        self.assertIn(("transparent", {"on": False}), self.events)
        self.assertEqual(self.sb.control_request(line.id, "set_transparent", {"on": False})["message"], "通透模式本来就是关的。")
        self.events.clear()
        results = {}
        threading.Thread(target=lambda: results.update(r=self.sb.control_request(line.id, "set_transparent", {"on": True})), daemon=True).start()
        self.assertTrue(self._wait(lambda: any(k == "ask" for k, d in self.events)))
        self.sb.answer([d for k, d in self.events if k == "ask"][0]["request"], False)
        self.assertTrue(self._wait(lambda: "r" in results))
        self.assertFalse(results["r"]["ok"])
        self.assertFalse(self.cfg.transparent)

    def test_switch_model_after_turn(self):
        self.sb.switch_to_project("Atlas")
        line = self.sb.active()
        self.cfg.permissions["switch_model"] = "allow"
        r = self.sb.control_request(line.id, "switch_model", {"model": "sonnet"})
        self.assertTrue(r["ok"])
        self.sb.say(line.id, "x")
        self.assertNotIn(("restart", "sonnet"), line.session.calls)
        line.on_session("done", {"status": "ok", "message": "好。"})
        self.assertIn(("restart", "sonnet"), line.session.calls)

    def _wait(self, pred, timeout=15.0):
        import time
        t0 = time.time()
        while time.time() - t0 < timeout:
            if pred():
                return True
            time.sleep(0.02)
        return False


if __name__ == "__main__":
    unittest.main()
