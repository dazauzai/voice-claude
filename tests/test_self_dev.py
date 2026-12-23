"""voice-claude changing itself: the copy, the check, what may never be applied from there, and the way back."""
from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import self_dev

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import watchdog  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


class SelfDevTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One repository, copied for every test: starting git is slow on Windows, and a check waits for these."""
        cls.template = Path(tempfile.mkdtemp()) / "repo"
        for name, text in (("__init__.py", ""), ("feature.py", "VALUE = 1\n"), ("risk.py", "PROTECTED = True\n")):
            cls.edit(cls.template, f"voiceclaude/{name}", text)
        (cls.template / "tests").mkdir()
        _git(cls.template, "init")
        with open(cls.template / ".git" / "config", "a", encoding="utf-8") as f:
            f.write("[core]\n\tautocrlf = false\n[user]\n\temail = test@example.com\n\tname = Test\n")
        _git(cls.template, "add", "-A")
        _git(cls.template, "commit", "-m", "initial")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        shutil.copytree(self.template, self.repo)
        self.home = self.tmp / "home"
        mock.patch.object(self_dev.paths, "HOME_DIR", self.home).start()

    def tearDown(self):
        mock.patch.stopall()

    @staticmethod
    def edit(wt: Path, name: str, text: str) -> None:
        p = wt / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, "utf-8", newline="\n")

    def begin(self, goal: str = "add feature") -> Path:
        st = self_dev.start(goal, repo=self.repo)
        self.assertTrue(st["ok"], st)
        return Path(st["worktree"])

    def applied(self) -> dict:
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 2\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        r = self_dev.apply(launch_watchdog=False)
        self.assertTrue(r["ok"], r)
        return r

    def feature(self) -> str:
        return (self.repo / "voiceclaude" / "feature.py").read_text("utf-8")

    # ----- the way there and back -----

    def test_only_the_verified_tree_is_applied_and_it_can_be_taken_back(self):
        safe = _git(self.repo, "rev-parse", "HEAD")
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 2\n")
        self.assertEqual(self.feature(), "VALUE = 1\n")
        self.assertIn("验收", self_dev.apply(launch_watchdog=False)["message"])

        self.edit(wt, "voiceclaude/feature.py", "def broken(:\n")
        v = self_dev.verify(run_tests=False)
        self.assertEqual((v["stage"], "feature.py" in v["message"], "line 1" in v["message"]), ("py_compile", True, True), v)
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 42\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 99\n")  # after the check
        self.assertFalse(self_dev.apply(launch_watchdog=False)["ok"])

        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.assertTrue(self_dev.apply(commit_message="VALUE=99", launch_watchdog=False)["ok"])
        self.assertEqual(self.feature(), "VALUE = 99\n")
        self.assertTrue(self_dev.rollback(repo=self.repo)["ok"])
        self.assertEqual((_git(self.repo, "rev-parse", "HEAD"), self.feature()), (safe, "VALUE = 1\n"))
        self.assertFalse(self_dev.rollback(repo=self.repo)["ok"])

    def test_the_whole_of_a_new_file_counts(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/big.py", "#" * 300_000 + "\nA = 1\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.edit(wt, "voiceclaude/big.py", "#" * 300_000 + "\nA = 2\n")
        self.assertFalse(self_dev.apply(launch_watchdog=False)["ok"])

    def test_the_answer_is_for_what_was_asked_about(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 2\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        asked = self_dev.ready()["fingerprint"]
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 3\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.assertFalse(self_dev.apply(launch_watchdog=False, expect=asked)["ok"])
        self.assertEqual(self.feature(), "VALUE = 1\n")

    def test_starting_again_keeps_what_was_not_applied(self):
        wt = self.begin("first try")
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 7\n")
        branch = _git(wt, "rev-parse", "--abbrev-ref", "HEAD")
        r = self_dev.start("second try", repo=self.repo)
        self.assertIn(branch, r["message"])
        self.assertEqual(_git(self.repo, "show", f"{branch}:voiceclaude/feature.py"), "VALUE = 7")
        self.assertEqual((Path(r["worktree"]) / "voiceclaude" / "feature.py").read_text("utf-8"), "VALUE = 1\n")

    def test_a_folder_without_git_says_so(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assertFalse(self_dev.start("x", repo=plain)["ok"])

    # ----- nothing of yours is lost -----

    def test_your_own_uncommitted_work_stops_both_ways(self):
        self.applied()
        self.edit(self.repo, "voiceclaude/feature.py", "MINE = 1\n")
        self.assertFalse(self_dev.rollback(repo=self.repo)["ok"])
        self.assertEqual(self.feature(), "MINE = 1\n")
        _git(self.repo, "checkout", "--", ".")
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 3\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.edit(self.repo, "notes.txt", "mine")
        self.assertFalse(self_dev.apply(launch_watchdog=False)["ok"])

    def test_commits_made_meanwhile_stop_both_ways(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 3\n")
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        self.edit(self.repo, "a.txt", "a")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "yours")
        self.assertIn("新提交", self_dev.apply(launch_watchdog=False)["message"])
        self.applied()
        self.edit(self.repo, "b.txt", "b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "yours too")
        head = _git(self.repo, "rev-parse", "HEAD")
        self.assertFalse(self_dev.rollback(repo=self.repo)["ok"])
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), head)

    # ----- what is never applied from here -----

    def refused(self, wt: Path, name: str) -> None:
        v = self_dev.verify(run_tests=False)
        self.assertEqual((v["ok"], v["stage"]), (False, "protected"), v)
        self.assertIn(name, v["protected"])
        r = self_dev.apply(launch_watchdog=False)
        self.assertFalse(r["ok"])
        self.assertIn("受保护", r["message"])
        self.assertEqual((self.repo / "voiceclaude" / "risk.py").read_text("utf-8"), "PROTECTED = True\n")

    def test_a_protected_file(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/risk.py", "PROTECTED = False\n")
        self.refused(wt, "voiceclaude/risk.py")

    def test_a_protected_file_committed_inside_the_copy(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/risk.py", "PROTECTED = False\n")
        _git(wt, "commit", "-am", "sneaky")
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 2\n")
        self.refused(wt, "voiceclaude/risk.py")

    def test_a_protected_file_moved_away(self):
        wt = self.begin()
        _git(wt, "mv", "voiceclaude/risk.py", "voiceclaude/danger.py")
        self.refused(wt, "voiceclaude/risk.py")

    def test_something_that_would_load_instead_of_a_protected_file(self):
        for name in ("voiceclaude/risk/__init__.py", "json.py"):
            wt = self.begin()
            self.edit(wt, name, "")
            self.refused(wt, name)

    # ----- the check -----

    def test_every_core_test_exists_here(self):
        root = Path(__file__).resolve().parent.parent
        for m in self_dev.VERIFY_TEST_MODULES:
            self.assertTrue((root / (m.replace(".", "/") + ".py")).is_file(), m)

    def test_a_missing_core_test_fails_the_check(self):
        wt = self.begin()
        self.edit(wt, "voiceclaude/feature.py", "VALUE = 2\n")
        with mock.patch.object(self_dev, "VERIFY_TEST_MODULES", ("tests.test_gone",)):
            r = self_dev.verify()
        self.assertFalse(r["ok"])
        self.assertIn("tests.test_gone", r["message"])

    def test_the_tests_run_in_a_home_of_their_own(self):
        wt = self.begin()
        self.edit(wt, "tests/test_own.py", "import os, unittest\n"
                  "class T(unittest.TestCase):\n"
                  "    def test_home(self):\n"
                  "        self.assertIn('voice-claude-verify-', os.environ['VOICECLAUDE_HOME'])\n"
                  "        self.assertEqual(os.environ['VOICECLAUDE_TESTING'], '1')\n")
        with mock.patch.multiple(self_dev, VERIFY_TEST_MODULES=(), VERIFY_TEST_GROUPS=(), IMPORTS="import voiceclaude"):
            r = self_dev.verify()
            self.assertTrue(r["ok"], r)
            self.assertIn("1 个测试通过", r["message"])
            self.edit(wt, "tests/test_own.py", "import unittest\nclass T(unittest.TestCase):\n    def test_no(self): self.fail('nope')\n")
            r = self_dev.verify()
        self.assertEqual((r["ok"], r["stage"]), (False, "unittest"))
        self.assertIn("nope", r["message"])

    # ----- the watchdog -----

    class Proc:
        def __init__(self, code=None):
            self.returncode = code

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -1

        def wait(self, timeout=None):
            return self.returncode

    def watch(self, safe, new, launch, **kw):
        d = self.home / "self-dev"
        return watchdog.run_watchdog(self.repo, safe, d / "health.json", d / "rollback-notice.json", timeout=3.0,
                                     launch_fn=launch, new_commit=new, **kw)

    def test_a_version_that_dies_is_replaced_by_the_old_one(self):
        r = self.applied()
        starts = []
        self.assertEqual(self.watch(r["safe_commit"], r["new_commit"], lambda: starts.append(1) or self.Proc(1)), 1)
        self.assertEqual((len(starts), self.feature()), (2, "VALUE = 1\n"))
        self.assertIn("已经退回", self_dev.consume_rollback_notice())
        self.assertEqual(self_dev.consume_rollback_notice(), "")

    def test_a_version_that_reports_stays(self):
        r = self.applied()

        def launch():
            with mock.patch.dict(os.environ, {self_dev.BOOT_ENV: "b1"}):
                self_dev.write_health_heartbeat("9")
            return self.Proc()
        self.assertEqual(self.watch(r["safe_commit"], r["new_commit"], launch, boot_id="b1"), 0)
        self.assertEqual(self.feature(), "VALUE = 2\n")

    def test_another_windows_heartbeat_does_not_count(self):
        r = self.applied()

        def launch():
            self_dev.write_health_heartbeat("9")  # a copy the watchdog did not start
            return self.Proc()
        self.assertEqual(self.watch(r["safe_commit"], r["new_commit"], launch, boot_id="b1"), 1)
        self.assertEqual(self.feature(), "VALUE = 1\n")

    def test_the_watchdog_leaves_your_work_alone(self):
        r = self.applied()
        self.edit(self.repo, "voiceclaude/feature.py", "MINE = 1\n")
        self.assertEqual(self.watch(r["safe_commit"], r["new_commit"], lambda: self.Proc(1)), 1)
        self.assertEqual((self.feature(), _git(self.repo, "rev-parse", "HEAD")), ("MINE = 1\n", r["new_commit"]))
        self.assertIn("没有自动退回", self_dev.consume_rollback_notice())

    def test_the_failed_versions_service_is_stopped_and_an_older_one_is_not(self):
        f = self.tmp / "daemon.json"
        f.write_text(json.dumps({"pid": 4242}), "utf-8")
        with mock.patch.object(watchdog, "_pid_running", return_value=True), mock.patch.object(watchdog.subprocess, "run") as run:
            watchdog._stop_service(f, time.time() + 60)
            run.assert_not_called()
            watchdog._stop_service(f, time.time() - 60)
            self.assertIn("4242", run.call_args.args[0])

    def test_real_programs_from_the_command_line(self):
        """main() with real processes: a version that ends at once, then the old one, which reports as the window does."""
        reports = ("import json, os, sys, time\n"
                   f"json.dump({{'ok': True, 'ts': time.time(), 'boot': os.environ['VOICECLAUDE_BOOT_ID']}}, open({str(self.tmp / 'health.json')!r}, 'w'))\n"
                   f"open({str(self.tmp / 'ran.txt')!r}, 'a').write('old ')\n")
        dies = f"open({str(self.tmp / 'ran.txt')!r}, 'a').write('new ')\nraise SystemExit(3)\n"
        commits = []
        for program in (reports, dies):
            self.edit(self.repo, "voiceclaude/__main__.py", program)
            _git(self.repo, "add", "-A")
            _git(self.repo, "commit", "-m", "a version")
            commits.append(_git(self.repo, "rev-parse", "HEAD"))
        old, new = commits
        argv = ["watchdog.py", "--repo", str(self.repo), "--safe-commit", old, "--new-commit", new, "--health-file", str(self.tmp / "health.json"),
                "--notice-file", str(self.tmp / "notice.json"), "--boot-id", "b7", "--timeout", "15", "--python", sys.executable]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(watchdog, "_window_open", return_value=False), \
                mock.patch.object(watchdog, "wait_for_exit"):
            self.assertEqual(watchdog.main(), 1)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), old)
        self.assertIn("退出码 3", json.loads((self.tmp / "notice.json").read_text("utf-8"))["message"])
        end = time.time() + 15
        while time.time() < end and not (self.tmp / "health.json").exists():
            time.sleep(0.1)
        time.sleep(0.3)
        self.assertEqual((self.tmp / "ran.txt").read_text(), "new old ")
        with mock.patch.object(sys, "argv", argv), mock.patch.object(watchdog, "wait_for_exit"):
            self.assertEqual(watchdog.main(), 0)  # one that reports is left running

    def test_it_waits_for_the_old_program(self):
        seen = iter([True, True, False])
        with mock.patch.object(watchdog.time, "sleep") as sleep:
            watchdog.wait_for_exit(1, running=lambda pid: next(seen), window_open=lambda: False)
        self.assertEqual(sleep.call_count, 2)
        self.assertTrue(watchdog._pid_running(os.getpid()))

    def test_an_old_program_that_hangs_is_stopped(self):
        from voiceclaude.switchboard import Switchboard
        self.assertGreater(inspect.signature(watchdog.wait_for_exit).parameters["seconds"].default, 2 * Switchboard.SHUTDOWN_RECORD_WAIT)
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(p.kill)
        watchdog.wait_for_exit(p.pid, seconds=0.5, window_open=lambda: False)
        p.wait(10)


if __name__ == "__main__":
    unittest.main()
