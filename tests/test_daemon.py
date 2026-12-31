import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from types import SimpleNamespace

from voiceclaude import access, alarm, config, daemon, jobs, paths, standby
from voiceclaude.client import DaemonClient
from voiceclaude.projects import Project

from tests.test_switchboard import FakeSession


def wait_for(pred, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


class JobEscapeTests(unittest.TestCase):
    def test_in_job_is_a_bool(self):
        self.assertIn(daemon.in_job(), (True, False))

    def test_schtasks_command_and_sequence(self):
        """The scheduled task gets our launcher plus a file with every VOICECLAUDE_* variable (a scheduled task
        starts with the logon environment, so VOICECLAUDE_START_WITH etc. would otherwise be lost); never secrets."""
        calls = []

        class R:
            returncode, stdout, stderr = 0, "", ""

        kwargs = []

        def fake_run(argv, **kw):
            calls.append(argv)
            kwargs.append(kw)
            return R()
        tmp = Path(tempfile.mkdtemp())
        env = {"VOICECLAUDE_HOME": str(tmp), "VOICECLAUDE_START_WITH": "自检项目", "VOICECLAUDE_NO_HOTKEY": "1",
               "ANTHROPIC_API_KEY": "not-a-real-key", "CODEX_HOME": str(tmp / "codex-home"), "CLAUDE_CONFIG_DIR": str(tmp / "claude")}
        with mock.patch.dict("os.environ", env), mock.patch.object(paths, "LAUNCH_ENV_FILE", tmp / "launch-env.json"), \
                mock.patch.object(paths, "TASK_XML_FILE", tmp / "daemon-task.xml"), mock.patch.object(paths, "HOME_DIR", tmp):
            self.assertTrue(daemon.spawn_via_schtasks(["--no-relaunch"], run=fake_run))
        self.assertEqual([c[:2] for c in calls], [["schtasks", "/create"], ["schtasks", "/run"]])
        self.assertEqual((kwargs[0]["encoding"], kwargs[0]["errors"]), ("oem", "replace"))  # GBK on a Chinese Windows
        create = calls[0]
        self.assertEqual(create[create.index("/xml") + 1], str(tmp / "daemon-task.xml"))
        self.assertIn("/f", create)
        xml = (tmp / "daemon-task.xml").read_text("utf-16")
        for needle in ("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", "<DisallowStartIfOnBatteries>false",
                       "<StopIfGoingOnBatteries>false", "<MultipleInstancesPolicy>IgnoreNew", "<Triggers />",
                       "run_daemon.py", "--env-file", "--no-relaunch</Arguments>"):
            self.assertIn(needle, xml)
        self.assertNotIn("not-a-real-key", xml)
        saved = json.loads((tmp / "launch-env.json").read_text("utf-8"))
        self.assertEqual(saved["VOICECLAUDE_START_WITH"], "自检项目")
        self.assertEqual(saved["VOICECLAUDE_HOME"], str(tmp))
        self.assertEqual(saved["VOICECLAUDE_NO_HOTKEY"], "1")
        self.assertEqual((saved["CODEX_HOME"], saved["CLAUDE_CONFIG_DIR"]), (str(tmp / "codex-home"), str(tmp / "claude")))
        self.assertNotIn("ANTHROPIC_API_KEY", saved)
        self.assertNotIn("PATH", saved)
        create = calls[0]
        name = create[create.index("/tn") + 1]
        self.assertTrue(name.startswith(daemon.TASK_NAME + "-") and len(name) == len(daemon.TASK_NAME) + 9, name)
        self.assertNotEqual(name, daemon.TASK_NAME)  # a throwaway home never touches the user's own task
        self.assertEqual(calls[1][calls[1].index("/tn") + 1], name)  # /run uses the same name
        with mock.patch.object(paths, "HOME_DIR", Path.home() / ".voice-claude"):
            self.assertEqual(daemon.task_name(), daemon.TASK_NAME)
        self.assertIn("/f", create)

    def test_remove_task_deletes_only_a_throwaway_homes_task(self):
        import subprocess
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        with mock.patch.object(paths, "HOME_DIR", Path(tempfile.mkdtemp())):
            name = daemon.task_name()
            self.assertTrue(daemon.remove_task(run=run))
        self.assertTrue(name.startswith("voice-claude-daemon-"))
        self.assertEqual(calls, [["schtasks", "/query", "/tn", name], ["schtasks", "/delete", "/tn", name, "/f"]])
        calls.clear()
        with mock.patch.object(paths, "HOME_DIR", Path.home() / ".voice-claude"):
            self.assertFalse(daemon.remove_task(run=run))  # the user's own task: never
        self.assertEqual(calls, [])
        with mock.patch.object(paths, "HOME_DIR", Path(tempfile.mkdtemp())):
            self.assertFalse(daemon.remove_task())  # the real schtasks: refused under the test runner

    def test_schtasks_xml_refused_falls_back_to_sc_once(self):
        """Some machines may refuse /create /xml: then the old /sc once registration is used, with a warning."""
        calls = []

        class R:
            stdout, stderr = "", ""

            def __init__(self, rc):
                self.returncode = rc

        def fake_run(argv, **kw):
            calls.append(argv)
            return R(1 if "/xml" in argv else 0)
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.dict("os.environ", {"VOICECLAUDE_HOME": str(tmp)}), \
                mock.patch.object(paths, "LAUNCH_ENV_FILE", tmp / "launch-env.json"), \
                mock.patch.object(paths, "TASK_XML_FILE", tmp / "daemon-task.xml"), \
                self.assertLogs(daemon.log, level="WARNING") as logs:
            self.assertTrue(daemon.spawn_via_schtasks(["--no-relaunch"], run=fake_run))
        self.assertEqual([c[:2] for c in calls], [["schtasks", "/create"], ["schtasks", "/create"], ["schtasks", "/run"]])
        once = calls[1]
        self.assertEqual(once[once.index("/sc") + 1], "once")
        tr = once[once.index("/tr") + 1]
        self.assertIn("run_daemon.py", tr)
        self.assertIn("--env-file", tr)
        self.assertTrue(tr.endswith("--no-relaunch"))
        self.assertTrue(any("72 hours" in line for line in logs.output))

    def test_in_host_job_asks_about_the_venv_launcher(self):
        """Under the venv redirector we are always in the launcher's own job; what matters is the launcher's."""
        with mock.patch.object(daemon, "venv_launcher_pid", return_value=4242), \
                mock.patch.object(daemon, "_pid_in_job", return_value=False), \
                mock.patch.object(daemon, "in_job", return_value=True):
            self.assertFalse(daemon.in_host_job())
            self.assertEqual(daemon.describe_job(), "only in the venv launcher's own job (harmless)")
        with mock.patch.object(daemon, "venv_launcher_pid", return_value=4242), \
                mock.patch.object(daemon, "_pid_in_job", return_value=True), \
                mock.patch.object(daemon, "in_job", return_value=True):
            self.assertTrue(daemon.in_host_job())
            self.assertIn("Task Scheduler", daemon.describe_job(relaunched=True))
        with mock.patch.object(daemon, "venv_launcher_pid", return_value=None), \
                mock.patch.object(daemon, "in_job", return_value=False):
            self.assertFalse(daemon.in_host_job())
            self.assertEqual(daemon.describe_job(), "not in any job")

    def test_venv_launcher_is_our_parent(self):
        base = getattr(sys, "_base_executable", None)
        if not base or os.path.normcase(base) == os.path.normcase(sys.executable):
            self.skipTest("not running under the venv redirector")
        self.assertEqual(daemon.venv_launcher_pid(), os.getppid())
        self.assertTrue(daemon.in_job())  # the launcher's own job: silent breakaway, kill on close
        self.assertIn(daemon._pid_in_job(os.getppid()), (True, False))

    def test_launcher_restores_the_environment(self):
        """scripts/run_daemon.py --env-file puts VOICECLAUDE_HOME back before the daemon looks for daemon.json.
        --status only reads that file, so this starts nothing."""
        import subprocess
        tmp = Path(tempfile.mkdtemp())
        (tmp / "daemon.json").write_text(json.dumps({"pid": os.getpid(), "port": 1, "started": "t"}), "utf-8")
        (tmp / "launch-env.json").write_text(json.dumps({"VOICECLAUDE_HOME": str(tmp)}), "utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("VOICECLAUDE_")}
        r = subprocess.run([sys.executable, "-X", "utf8", str(daemon.LAUNCHER), "--env-file", str(tmp / "launch-env.json"),
                            "--status"], capture_output=True, text=True, encoding="utf-8", env=env,
                           creationflags=0x08000000, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"pid {os.getpid()}", r.stdout)

    def test_schtasks_failure_is_reported(self):
        class R:
            returncode, stdout, stderr = 1, "", "denied"
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(paths, "HOME_DIR", tmp), mock.patch.object(paths, "LAUNCH_ENV_FILE", tmp / "launch-env.json"),                 mock.patch.object(paths, "TASK_XML_FILE", tmp / "daemon-task.xml"):  # never the user's own files
            self.assertFalse(daemon.spawn_via_schtasks([], run=lambda *a, **k: R()))


class TickerTests(unittest.TestCase):
    def test_the_clock_goes_on_whatever_goes_wrong(self):
        sb, stopped, waits = mock.Mock(), threading.Event(), []

        def sleeps(seconds):
            waits.append(seconds)
            return len(waits) > 4
        stopped.wait = sleeps
        sb.tasks.tick.side_effect = sb.tick.side_effect = RuntimeError("no")
        sb.tasks.wait.side_effect = [7.0, RuntimeError("no"), 0.5, 12.0]
        with mock.patch.object(daemon, "IDLE_EVERY", 0.0), self.assertLogs("voiceclaude.daemon", "ERROR"):
            daemon.ticker(sb, stopped)
        self.assertEqual((waits, sb.tasks.tick.call_count, sb.tick.call_count), ([5.0, 7.0, 30.0, 0.5, 12.0], 4, 4))
        sb.tick.reset_mock()
        waits.clear()
        sb.tasks.tick.side_effect, sb.tasks.wait.side_effect = None, [1.0] * 4
        daemon.ticker(sb, stopped)  # what is idle is looked at twice a minute, however often the tasks are
        sb.tick.assert_not_called()

    def test_a_clock_that_is_wrong_for_a_while(self):
        """Moved by more than a day, it is believed when it has stayed so for ten minutes. A computer that slept over the weekend is no such thing."""
        day = 86400.0
        for name, moves, held in (("three days ahead for a minute", {3: 3 * day, 5: -3 * day}, [3, 4]), ("a month behind, and it stays so", {3: -30 * day}, list(range(3, 24))),
                                  ("an hour is no matter", {3: 3600.0}, []), ("it slept", {}, [])):
            t, ticks, n = {"real": 1.8e9, "steady": 50.0}, [], [-1]

            def sleeps(seconds):
                n[0] += 1
                t["real"] += 30 + moves.get(n[0], 0.0) + (3 * day if name == "it slept" and n[0] == 3 else 0.0)
                t["steady"] += 30 + (3 * day if name == "it slept" and n[0] == 3 else 0.0)
                return n[0] >= 30
            sb, stopped = mock.Mock(), mock.Mock(wait=sleeps)
            sb.tasks.tick.side_effect = lambda: ticks.append(n[0])
            with self.subTest(name), mock.patch.object(daemon, "time", mock.Mock(time=lambda: t["real"], monotonic=lambda: t["steady"])):
                daemon.ticker(sb, stopped)
                self.assertEqual([k for k in range(30) if k not in ticks], held)


class OnlyOneTests(unittest.TestCase):
    """One service for a data folder: with two of them every 定时任务 would be done twice."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vct-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.info: dict | None = None
        for p in (mock.patch.object(paths, "HOME_DIR", Path(tmp.name)), mock.patch.object(paths, "DAEMON_INFO", Path(tmp.name) / "daemon.json")):
            p.start()
            self.addCleanup(p.stop)

    def later(self, fn, seconds: float = 0.15) -> None:
        t = threading.Timer(seconds, fn)
        t.start()
        self.addCleanup(t.join)

    @unittest.skipUnless(os.name == "nt", "Windows mutexes")
    def test_the_second_one_leaves(self):
        alone, me = daemon.only_one()
        self.assertTrue(alone and me)
        with mock.patch.object(daemon, "read_info", lambda: self.info):
            self.later(lambda: setattr(self, "info", {"port": 1}))  # the first one is up
            self.assertEqual(daemon.only_one(poll=0.01), (False, None))
            self.info = None
            self.later(lambda: standby.let_go(me))  # it is ending (you quit, and open the window again at once): this one takes over
            alone, me2 = daemon.only_one(poll=0.01)
            self.assertTrue(alone and me2)
            with self.assertLogs(daemon.log, "WARNING"):  # it neither comes up nor goes: better two than none
                self.assertEqual(daemon.only_one(wait=0.05, poll=0.01), (True, None))
            standby.let_go(me2)
            self.info = {"port": 1}  # one of an older version, which knows nothing of this
            self.assertEqual(daemon.only_one(), (False, None))
            self.info = None
            alone, me = daemon.only_one(wait=0)  # and nothing was left held by that
            self.assertTrue(alone and me)
            standby.let_go(me)

    @unittest.skipUnless(os.name == "nt", "Windows processes")
    def test_a_file_that_was_left_behind(self):
        """Windows shuts down without a word to the service, and its number is given to another program after the next login."""
        me, server = os.getpid(), SimpleNamespace(port=5, token="t", sb=None)
        daemon.write_info(server, 6)
        info = json.loads(paths.DAEMON_INFO.read_text("utf-8"))
        self.assertEqual((info["pid"], info["born"], daemon.read_info()), (me, jobs.born(me), info))
        for born, there in ((info["born"] + 10_000_000, False), (0, True), (None, True)):  # another one with our number; not known; an older version
            paths.DAEMON_INFO.write_text(json.dumps({**info, "born": born}), "utf-8")
            self.assertEqual(daemon.read_info() is not None, there, born)
        paths.DAEMON_INFO.write_text(json.dumps(info), "utf-8")
        with mock.patch.object(daemon, "born", return_value=0):  # Windows does not say
            self.assertIsNotNone(daemon.read_info())

    def main(self, only_one, **kw):
        """The service's own process, with everything it does taken away."""
        server = SimpleNamespace(port=1, token="", stopped=threading.Event(), serve_forever=lambda: None, on_lost=None)
        server.stopped.set()
        with mock.patch.object(paths, "ensure"), mock.patch.object(daemon.logging, "FileHandler"), mock.patch.object(daemon.logging, "basicConfig"), \
                mock.patch.object(daemon, "read_info", lambda: None), mock.patch.object(daemon, "in_host_job", lambda: False), mock.patch.object(daemon, "describe_job", lambda **k: ""), \
                mock.patch.object(daemon, "only_one", return_value=only_one), mock.patch.object(standby, "let_go") as let_go, mock.patch.object(config, "load", config.Config), \
                mock.patch.object(daemon, "write_info"), mock.patch.object(daemon, "wait_finished"), \
                mock.patch.object(daemon, "build", return_value=(server, mock.Mock(), None, SimpleNamespace(port=2)), **kw) as build:
            try:
                return daemon.main([]), build.called, server, let_go
            finally:
                self.let_go = let_go.call_args_list

    def test_its_process(self):
        code, built, server, let_go = self.main((True, 77))
        self.assertEqual((code, built, let_go.call_args_list), (0, True, [mock.call(77)]))
        with mock.patch.object(alarm, "start") as start:
            server.on_lost()  # the window has crashed
        self.assertAlmostEqual(start.call_args.args[0], time.time(), delta=5)
        with self.assertLogs(daemon.log, "WARNING"):
            self.assertEqual(self.main((False, None))[:2], (1, False))
        with self.assertRaises(RuntimeError):
            self.main((True, 78), side_effect=RuntimeError("no port"))
        self.assertEqual(self.let_go, [mock.call(78)])


class DaemonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name in ("HOME_DIR", "MANAGER_DIR", "MANAGER_LOG_DIR", "SCRATCH_DIR", "JOBS_DIR", "LINES_DIR"):
            mock.patch.object(paths, name, self.tmp / name.lower()).start()
        for name in ("LINES_FILE", "PROJECTS_FILE", "JOBS_FILE", "DAEMON_INFO", "DAEMON_LOG", "AUTH_FILE", "TASKS_FILE"):
            mock.patch.object(paths, name, self.tmp / name.lower()).start()
        mock.patch("voiceclaude.switchboard.config_save", lambda *a, **k: None).start()
        mock.patch.object(access, "check_reach", lambda pid, cfg=None: (True, "")).start()  # no network in tests
        (self.tmp / "atlas").mkdir()
        projects = [Project(key="atlas", name="Atlas", display_name="Atlas", cwd=str(self.tmp / "atlas"))]
        cfg = config.Config()
        self.server, self.sb, self.jobs, self.control = daemon.build(cfg, session_factory=FakeSession,
                                                                      detect_access=lambda cmd: access.AccessStatus(True, "subscription", "测试"),
                                                                      scan_projects=lambda: list(projects), ask_timeout=0.5, patience=0.5)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.sb.start()
        mock.patch.object(daemon, "read_info", lambda: {"port": self.server.port, "token": self.server.token, "pid": 1}).start()
        mock.patch.object(daemon, "spawn_detached", lambda: None).start()
        self.events = []

    def tearDown(self):
        self.server.shutdown()
        # a shutdown a test started runs on its own thread: let it finish while the temporary paths are still in
        # place, or its last writes and the daemon.json removal land in the user's real ~/.voice-claude
        self.assertTrue(self.server.finished.wait(15), "the service did not finish shutting down")
        mock.patch.stopall()

    def client(self):
        def on_event(k, d):
            self.events.append((k, d))
            if k == "ask" and d.get("action") == "switch_to":  # the manager asks before every hand-off
                threading.Thread(target=lambda: c.answer(d["request"], True), daemon=True).start()
        c = DaemonClient(on_event)
        c.connect()
        return c

    def test_hello_and_status(self):
        c = self.client()
        self.assertEqual(c.active, "manager")
        self.assertEqual(self.sb.frontend_pid, os.getpid())  # the window's process: the desktop tools never type into it
        self.assertEqual(self.sb.control_request("manager", "frontend_pid", {})["pid"], os.getpid())
        u = c.usage()  # the usage view's command, end to end
        self.assertEqual((u["ok"], set(u["limits"])), (True, {"claude", "deepseek", "kimi", "openai", "gemini", "antigravity"}))
        self.assertEqual({l["line"] for l in c.info["lines"]}, {"manager"})
        s = c.status()
        self.assertTrue(s["ok"])
        self.assertEqual(s["active"], "manager")
        c.close()

    def test_what_you_click_while_a_task_works_in_front(self):
        """What a 定时任务 may not do alone, you may: the settings page does not go through the model's tools."""
        c = self.client()
        with mock.patch.object(self.sb.tasks, "alone", lambda line: True), mock.patch.object(self.sb, "_persona_switch", lambda name: {"ok": True, "message": name}):
            self.assertEqual(c.persona_switch("小雨")["message"], "小雨")
            self.assertFalse(self.sb.control_request("manager", "persona_switch", {"name": "小雨"})["ok"])
        c.close()

    def test_the_window_opens_whatever_is_wrong_with_the_tasks(self):
        with mock.patch.object(self.sb.tasks, "cards", side_effect=KeyError("due")), self.assertLogs("voiceclaude.daemon", "ERROR"):
            c = self.client()
            self.assertTrue(c.status()["ok"])
            self.assertTrue(wait_for(lambda: any(k == "tasks_changed" for k, _ in list(self.events))))
            c.close()

    def test_providers_round_trip(self):
        c = self.client()
        p = c.list_providers()
        self.assertTrue(p["ok"])
        self.assertEqual((p["default"], [x["id"] for x in p["providers"]]), ("claude", ["claude", "deepseek", "kimi", "openai", "gemini", "antigravity"]))
        self.assertTrue(p["providers"][0]["ok"] and p["providers"][0]["is_default"])
        self.assertFalse(c.switch_provider("gemini")["ok"])
        self.assertFalse(c.set_provider_key("deepseek", "abc")["ok"])  # bad shape, nothing saved
        self.assertFalse(c.login_provider("kimi")["ok"])  # key-only vendor
        self.assertFalse(c.logout_provider("deepseek")["ok"])
        self.assertEqual(c.status()["access"]["provider"], "claude")
        c.close()

    def test_a_failing_command_never_logs_the_key(self):
        c = self.client()
        with mock.patch.object(self.sb, "set_provider_key", side_effect=OSError("disk full")), \
                self.assertLogs(daemon.log, level="ERROR") as logs:
            r = c.set_provider_key("deepseek", "sk-SECRETKEY-0123456789abcdef")
        self.assertFalse(r["ok"])
        self.assertIn("出错了", r["message"])
        self.assertNotIn("SECRETKEY", "\n".join(logs.output))
        self.assertIn("set_provider_key", "\n".join(logs.output))
        c.close()

    def test_bad_token_rejected(self):
        sock = socket.create_connection(("127.0.0.1", self.server.port))
        f = sock.makefile("rw", encoding="utf-8", newline="\n")
        f.write(json.dumps({"hello": "wrong"}) + "\n")
        f.flush()
        self.assertFalse(json.loads(f.readline())["ok"])
        self.assertEqual(f.readline(), "")  # closed
        sock.close()
        with self.assertRaises(ConnectionError):
            DaemonClient(lambda k, d: None).connect_to(self.server.port, "wrong")

    def test_events_and_switch(self):
        c = self.client()
        r = self.sb.control_request("manager", "switch_to", {"project": "Atlas"})  # what the manager's tool does
        self.assertTrue(r["ok"])
        self.assertTrue(wait_for(lambda: c.active == r["line"]))
        self.assertTrue(wait_for(lambda: any(k == "notice" and d["text"] == "接到Atlas项目" for k, d in list(self.events))))
        line = self.sb.lines[r["line"]]
        c.say(c.active, "你好")
        self.assertEqual(line.session.sent, ["你好"])
        line.on_session("text", "在呢。")
        line.on_session("done", {"status": "ok", "message": "在呢。"})
        self.assertTrue(wait_for(lambda: any(k == "done" and d["line"] == line.id for k, d in self.events)))
        self.assertTrue(any(k == "text" and d["text"] == "在呢。" for k, d in self.events))
        c.close()

    def test_half_an_emoji_does_not_cut_the_connection(self):
        """A window title cut in the middle of one gets into tool output, answers and questions."""
        c = self.client()
        self.sb.emit("notice", {"text": "窗口 \ud83d"})
        self.assertTrue(wait_for(lambda: any(k == "notice" and d["text"] == "窗口 ?" for k, d in list(self.events))))
        self.assertEqual(c.rename_chat("nowhere", "名 \ud83d")["ok"], False)
        self.assertTrue(c.connected)
        c.close()

    def test_request_reply_roundtrip(self):
        c = self.client()

        def handler(kind, data):
            self.events.append((kind, data))
            if kind == "request":
                c.reply(data["request"], {"ok": True, "message": f"字号已改成 {data['data']['size']}"})
        c.on_event = handler
        r = self.sb.control_request("manager", "set_font_size", {"size": 15})
        self.assertEqual(r, {"ok": True, "message": "字号已改成 15"})
        c.close()
        r = self.sb.control_request("manager", "set_font_size", {"size": 15})  # no front end any more
        self.assertFalse(r["ok"])

    def test_words_that_waited_in_a_window_that_is_gone(self):
        c = self.client()
        line = self.sb.lines["manager"]
        line.session.words_for = ""
        c.words_wait("manager", "t1")
        self.assertTrue(wait_for(lambda: line.session.words_for == "t1"))
        c.close()
        self.assertTrue(wait_for(lambda: line.session.words_for == ""))  # the work is not to stop for them

    def test_ask_roundtrip_and_timeout(self):
        c = self.client()

        def handler(kind, data):
            self.events.append((kind, data))
            if kind == "ask":
                c.answer(data["request"], yes="可以" in data["question"] or data.get("action") == "switch_to")
        c.on_event = handler
        r = self.sb.control_request("manager", "switch_to", {"project": "Atlas"})
        line = r["line"]
        self.assertTrue(wait_for(lambda: c.active == line))
        ok = self.sb.control_request(line, "ask", {"action": "open_app", "question": "我想打开记事本，可以吗？"})
        self.assertTrue(ok["ok"])
        c.close()
        self.assertTrue(wait_for(lambda: self.server.frontend is None))
        no = self.sb.control_request(line, "ask", {"action": "open_app", "question": "再开一个，可以吗？"})
        self.assertFalse(no["ok"])  # nobody there to answer -> refused after the (short test) timeout

    def test_a_question_waits_for_the_next_window(self):
        self.sb.patience = 20
        c1 = self.client()
        out = []
        threading.Thread(target=lambda: out.append(self.sb.control_request("manager", "ask_user", {"question": "叫什么？", "options": ["甲", "乙"]})),
                         daemon=True).start()
        self.assertTrue(wait_for(lambda: any(k == "ask" for k, _ in self.events)))
        first = dict(self.events[[k for k, _ in self.events].index("ask")][1])
        c1.close()
        got = []  # of the second window alone: the first may still be handing on what it had
        c2 = DaemonClient(lambda k, d: got.append((k, d)))
        c2.connect()
        self.assertTrue(wait_for(lambda: any(k == "ask" for k, _ in got)))
        again = next(d for k, d in got if k == "ask")
        self.assertEqual((again["request"], again["options"], again["again"]), (first["request"], ["甲", "乙"], True))
        c2.answer(again["request"], True, "", picked=[1])
        self.assertTrue(wait_for(lambda: out))
        self.assertIn("「乙」", out[0]["message"])
        c2.close()

    def test_reconnect_keeps_lines(self):
        c1 = self.client()
        r = self.sb.control_request("manager", "switch_to", {"project": "Atlas"})
        self.assertTrue(wait_for(lambda: c1.active == r["line"]))
        c1.say(c1.active, "开始干活")
        c1.close()
        line = self.sb.lines[r["line"]]
        self.assertEqual(line.state, "working")
        c2 = self.client()
        self.assertEqual(c2.active, r["line"])
        self.assertIn(r["line"], {l["line"] for l in c2.info["lines"]})
        self.assertEqual(line.session.sent, ["开始干活"])
        c2.close()

    def test_reopening_during_shutdown_waits_for_the_next_service_only(self):
        c = DaemonClient(lambda k, d: None)
        old, new = {"port": 1, "token": "old"}, {"port": 2, "token": "new"}
        with mock.patch.object(daemon, "read_info", side_effect=[old, None, None, new]), \
                mock.patch.object(daemon, "spawn_detached") as spawn, \
                mock.patch.object(c, "connect_to", side_effect=[ConnectionRefusedError(), {"ok": True}]) as hello:
            self.assertTrue(c.connect(timeout=3)["ok"])
            spawn.assert_called_once_with()
            self.assertEqual(hello.call_args_list, [mock.call(1, "old"), mock.call(2, "new")])
        with mock.patch.object(c, "connect_to", side_effect=ConnectionError("already open")) as hello:
            with self.assertRaisesRegex(ConnectionError, "already open"):
                c.connect()
            hello.assert_called_once()

    def test_second_frontend_replaces_first(self):
        c1 = self.client()
        c2 = self.client()
        self.assertTrue(wait_for(lambda: any(k == "bye" for k, d in self.events)))
        self.assertTrue(c2.status()["ok"])
        with self.assertRaises((ConnectionError, TimeoutError)):
            c1.status()
        c2.close()

    def test_a_window_that_is_lost_leaves_an_alarm(self):
        """A 定时任务 needs a window for what it says: only when the last one is gone while the service goes on."""
        self.server.on_lost = lost = mock.Mock()
        c1 = self.client()
        c2 = self.client()  # takes over
        self.assertTrue(wait_for(lambda: any(k == "bye" for k, d in self.events)))
        time.sleep(0.1)
        lost.assert_not_called()
        c2.close()  # it crashed
        self.assertTrue(wait_for(lambda: lost.called))
        self.client()
        self.server.shutdown()
        self.assertTrue(self.server.finished.wait(15))
        time.sleep(0.1)
        lost.assert_called_once_with()
        c1.close()

    def test_a_window_that_goes_after_the_service(self):
        """It leaves the alarm behind itself, with what the service has told it; a second one from here would win over that."""
        self.server.on_lost = lost = mock.Mock()
        c = self.client()
        self.server.shutdown()
        self.assertTrue(self.server.finished.wait(15))
        c.close()
        self.assertTrue(wait_for(lambda: self.server.frontend is None), "the service has not seen it go")
        time.sleep(0.05)
        lost.assert_not_called()

    def test_the_alarms_window_leaves_the_service_to_yours(self):
        """You open one while the alarm's is still loading its models: it must not throw yours out."""
        mine = self.client()
        its = DaemonClient(lambda k, d: None)
        its.by_alarm = True
        with self.assertRaisesRegex(ConnectionError, "已经开着一个窗口了"):
            its.connect()
        self.assertTrue(mine.status()["ok"])
        self.assertEqual([k for k, d in self.events if k == "bye"], [])
        mine.close()
        self.assertTrue(wait_for(lambda: self.server.frontend is None))
        its.connect()  # nobody is there: it has it
        self.assertTrue(its.status()["ok"])
        self.client()  # and yours takes it over
        self.assertTrue(wait_for(lambda: not its.connected))
        its.close()

    def test_the_window_takes_over_where_the_service_ended(self):
        """Told at once: the records that are written at the end take longer than a window waits."""
        c = self.client()
        with mock.patch.object(self.sb.tasks, "end", lambda: 1234.5), mock.patch.object(self.sb, "SHUTDOWN_RECORD_WAIT", 0):
            r = c.shutdown(jobs="keep")
            self.assertEqual((r["ok"], r["done_until"]), (True, 1234.5))
            self.assertTrue(wait_for(lambda: any(k == "bye" for k, d in self.events)))
        self.assertEqual([d.get("done_until") for k, d in self.events if k == "bye"], [1234.5])

    def test_a_shutdown_that_asks_first_ends_nothing(self):
        c = self.client()
        with mock.patch.object(self.sb, "request_shutdown", return_value={"ok": True, "shutdown": False, "spoken": "先问一下"}):
            r = c.shutdown(jobs="ask")
        self.assertEqual((r["ok"], "done_until" in r, self.sb.tasks.ending), (True, False, False))
        c.close()

    def test_the_switch_of_the_tasks(self):
        c = self.client()
        with mock.patch.object(alarm, "register") as register, mock.patch.object(alarm, "not_registered", lambda: "开机启动项不在了"):
            self.assertEqual({k: c.tasks()[k] for k in ("tasks", "closed", "startup")}, {"tasks": [], "closed": False, "startup": ""})
            self.assertTrue(c.task("", "closed_on")["ok"])
            register.assert_called_once_with(True)
            self.assertEqual((c.tasks()["closed"], c.tasks()["startup"]), (True, "开机启动项不在了。电脑重启以后，要先打开一次 voice-claude 才会做。"))
            self.assertTrue(wait_for(lambda: [d["closed"] for k, d in self.events if k == "tasks_changed"][-1:] == [True]))
        c.close()

    def test_phrase_and_shutdown(self):
        c = self.client()
        self.assertEqual(c.phrase("background_status")["spoken"], "后台没有东西。")
        r = c.phrase("shutdown_daemon")
        self.assertTrue(r["ok"])
        self.assertTrue(wait_for(lambda: any(k == "bye" for k, d in self.events)))
        self.assertTrue(wait_for(lambda: self.server.stopped.is_set()))
        self.assertFalse(paths.DAEMON_INFO.exists())
        self.assertTrue(wait_for(lambda: not c.connected))
        time.sleep(0.3)
        self.assertEqual([d["reason"] for k, d in self.events if k == "bye"], ["后台服务已关闭"])  # one bye, the service's

    def test_main_waits_for_shutdown_to_finish(self):
        """What main() does after stopped: wait_finished() must not return before daemon.json is gone and the
        service said its own bye (the process used to exit the same millisecond `stopped` was set)."""
        c = self.client()
        daemon.write_info(self.server, self.control.port)
        self.assertTrue(paths.DAEMON_INFO.exists())
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.assertTrue(daemon.wait_finished(self.server, 10))
        self.assertFalse(paths.DAEMON_INFO.exists())
        self.assertTrue(wait_for(lambda: any(k == "bye" and d.get("reason") == "后台服务已关闭" for k, d in self.events)))

    def test_shutdown_keeps_or_stops_jobs_as_told(self):
        c = self.client()
        self.assertFalse(c.shutdown(jobs="maybe")["ok"])
        job = self.jobs.start("ping -n 30 127.0.0.1 >nul", str(self.tmp), "manager", "慢活")
        try:
            r = c.shutdown(jobs="keep")
            self.assertTrue(r["ok"], r)
            self.assertIn("留着跑", r["message"])
            self.assertTrue(wait_for(lambda: self.server.stopped.is_set()))
            self.assertEqual(self.jobs.get(job.id).state, "running")  # not touched
        finally:
            self.jobs.cancel(job.id)

    def test_shutdown_stop_cancels_jobs_first(self):
        c = self.client()
        job = self.jobs.start("ping -n 30 127.0.0.1 >nul", str(self.tmp), "manager", "慢活")
        r = c.shutdown(jobs="stop")
        self.assertTrue(r["ok"], r)
        self.assertIn("停掉 1 个", r["message"])
        self.assertEqual(self.jobs.get(job.id).state, "cancelled")
        self.assertTrue(wait_for(lambda: self.server.stopped.is_set()))
        self.assertTrue(any(k == "notice" and "停掉" in d.get("text", "") for k, d in self.events))


if __name__ == "__main__":
    unittest.main()
