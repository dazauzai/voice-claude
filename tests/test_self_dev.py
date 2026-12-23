"""Tests for safe self-modification (voiceclaude/self_dev.py) and immutable watchdog (scripts/watchdog.py)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import self_dev


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return r.stdout.strip()


class SelfDevTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        _git(self.repo, "init")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        (self.repo / "voiceclaude").mkdir()
        (self.repo / "tests").mkdir()
        (self.repo / "voiceclaude" / "__init__.py").write_text("", "utf-8")
        (self.repo / "voiceclaude" / "feature.py").write_text("VALUE = 1\n", "utf-8")
        (self.repo / "voiceclaude" / "risk.py").write_text("PROTECTED = True\n", "utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "initial")

        self.home = self.tmp / "home"
        mock.patch.object(self_dev.paths, "HOME_DIR", self.home).start()

    def tearDown(self):
        mock.patch.stopall()

    def test_start_verify_apply_and_rollback(self):
        st = self_dev.start("add feature", repo=self.repo)
        self.assertTrue(st["ok"], st)
        wt = Path(st["worktree"])
        self.assertTrue(wt.is_dir())
        safe_commit = st["safe_commit"]

        # Edit inside isolated worktree — live repo remains untouched until apply
        (wt / "voiceclaude" / "feature.py").write_text("VALUE = 2\n", "utf-8")
        self.assertEqual((self.repo / "voiceclaude" / "feature.py").read_text("utf-8"), "VALUE = 1\n")

        # Apply before verify must be refused
        refused = self_dev.apply(launch_watchdog=False)
        self.assertFalse(refused["ok"])
        self.assertIn("验收", refused["message"])

        # Syntax error fails verification
        (wt / "voiceclaude" / "feature.py").write_text("def broken(:\n", "utf-8")
        bad = self_dev.verify(run_tests=False)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["stage"], "py_compile")

        # Fix syntax -> verify passes
        (wt / "voiceclaude" / "feature.py").write_text("VALUE = 42\n", "utf-8")
        ok_v = self_dev.verify(run_tests=False)
        self.assertTrue(ok_v["ok"], ok_v)

        # Sneaking an edit after verify invalidates fingerprint
        (wt / "voiceclaude" / "feature.py").write_text("VALUE = 99\n", "utf-8")
        stale = self_dev.apply(launch_watchdog=False)
        self.assertFalse(stale["ok"])

        # Re-verify and apply cleanly
        self.assertTrue(self_dev.verify(run_tests=False)["ok"])
        ap = self_dev.apply(commit_message="self-dev: set VALUE=99", launch_watchdog=False)
        self.assertTrue(ap["ok"], ap)
        self.assertEqual((self.repo / "voiceclaude" / "feature.py").read_text("utf-8"), "VALUE = 99\n")

        # Rollback returns live repo to safe_commit
        rb = self_dev.rollback(repo=self.repo)
        self.assertTrue(rb["ok"], rb)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), safe_commit)
        self.assertEqual((self.repo / "voiceclaude" / "feature.py").read_text("utf-8"), "VALUE = 1\n")

    def test_protected_core_cannot_auto_apply(self):
        st = self_dev.start("touch risk", repo=self.repo)
        wt = Path(st["worktree"])
        (wt / "voiceclaude" / "risk.py").write_text("PROTECTED = False\n", "utf-8")
        v = self_dev.verify(run_tests=False)
        self.assertFalse(v["ok"])
        self.assertEqual(v["stage"], "protected")
        self.assertIn("voiceclaude/risk.py", v["protected"])

        ap = self_dev.apply(launch_watchdog=False)
        self.assertFalse(ap["ok"])
        self.assertIn("受保护内核", ap["message"])
        # Live protected file untouched
        self.assertEqual((self.repo / "voiceclaude" / "risk.py").read_text("utf-8"), "PROTECTED = True\n")

    def test_watchdog_rolls_back_on_crash_and_accepts_healthy_boot(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        import watchdog  # type: ignore

        safe_commit = _git(self.repo, "rev-parse", "HEAD")
        (self.repo / "voiceclaude" / "feature.py").write_text("VALUE = 999\n", "utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "bad self edit")

        health = self.home / "self-dev" / "health.json"
        notice = self.home / "self-dev" / "rollback-notice.json"
        launched = []

        class DeadProc:
            returncode = 1
            def poll(self):
                return 1

        rc = watchdog.run_watchdog(
            self.repo, safe_commit, health, notice, timeout=3.0,
            launch_fn=lambda: (launched.append(1), DeadProc())[1],
        )
        self.assertEqual(rc, 1)
        self.assertEqual(len(launched), 2)  # initial launch + rollback relaunch
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), safe_commit)
        self.assertTrue(notice.is_file())
        self.assertIn("自动回滚", self_dev.consume_rollback_notice())
        self.assertEqual(self_dev.consume_rollback_notice(), "")

        # Healthy boot returns 0 without rolling back
        class AliveProc:
            returncode = None
            def poll(self):
                return None

        def healthy_launch():
            self_dev.write_health_heartbeat("0.3.1")
            return AliveProc()

        rc2 = watchdog.run_watchdog(self.repo, safe_commit, health, notice, timeout=3.0, launch_fn=healthy_launch)
        self.assertEqual(rc2, 0)


if __name__ == "__main__":
    unittest.main()
