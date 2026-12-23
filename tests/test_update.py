"""Updating in place: what check() says for a release, for a repository without releases and when the source is
away; a staged zip applied over a program root replaces only the program files, backs them up and can be undone.
No network: the fetch is faked. No real root: a temporary one."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

os.environ["VOICECLAUDE_HOME"] = tempfile.mkdtemp()
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import settings_ops, update  # noqa: E402


def program_zip(version: str, extra: dict | None = None, top: str = "voice-claude-main/") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(top + "voiceclaude/__init__.py", f'__version__ = "{version}"\n')
        z.writestr(top + "voiceclaude/app.py", "# new app\n")
        z.writestr(top + "README.md", f"# v{version}\n")
        z.writestr(top + "requirements.txt", "numpy\n")
        for name, text in (extra or {}).items():
            z.writestr(top + name, text)
    return buf.getvalue()


class CheckTests(unittest.TestCase):
    def test_a_release_newer_than_this_one(self):
        rel = {"tag_name": "v99.0.0", "body": "big\nchanges", "zipball_url": "https://x/zip"}
        with mock.patch.object(update, "_get", lambda url, timeout=0: json.dumps(rel).encode()):
            info = update.check()
        self.assertEqual(info["latest"], "99.0.0")
        self.assertTrue(info["newer"])
        self.assertEqual(info["summary"], "big changes")
        self.assertEqual(info["url"], "https://x/zip")
        self.assertIn("有新版 99.0.0", update.words(info))

    def test_no_releases_reads_main(self):
        def get(url, timeout=0):
            if "releases" in url:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return b'__version__ = "0.0.1"\n'

        with mock.patch.object(update, "_get", get):
            info = update.check()
        self.assertEqual(info["source"], "main")
        self.assertEqual(info["latest"], "0.0.1")
        self.assertFalse(info["newer"])
        self.assertIn("已是最新", update.words(info))

    def test_source_away_is_an_error_in_words(self):
        def get(url, timeout=0):
            raise urllib.error.URLError("timed out")

        with mock.patch.object(update, "_get", get):
            info = update.check()
        self.assertIn("连不上", info["error"])
        self.assertIn("没成", update.words(info))


def away(url, timeout=0):
    raise urllib.error.URLError("timed out")


class SourceTests(unittest.TestCase):
    """GitHub out of reach: the version comes from jsDelivr or the Gitee mirror, the zip through a relay or the
    mirror, each tried in order; what a source hands over is checked."""

    def test_github_away_reads_the_version_from_jsdelivr(self):
        def get(url, timeout=0):
            if "jsdelivr" in url:
                return b'__version__ = "0.9.0"\n'
            raise urllib.error.URLError("timed out")

        with mock.patch.object(update, "_get", get):
            info = update.check(proxies=["https://gh-proxy.com/", "https://ghproxy.net/"], mirror="")
        self.assertEqual((info["latest"], info["source"], info["via"], info["newer"]), ("0.9.0", "main", "jsDelivr", True))
        self.assertEqual([n for n, _ in info["urls"]], ["GitHub", "gh-proxy.com", "ghproxy.net"])
        self.assertEqual(info["urls"][1][1], "https://gh-proxy.com/" + update.MAIN_ZIP.format(repo=update.REPO))
        self.assertIn("更新源：jsDelivr", update.words(info))

    def test_the_mirror_is_last_and_only_with_a_mirror(self):
        def get(url, timeout=0):
            if "gitee.com" in url:
                return b'__version__ = "0.9.0"\n'
            raise urllib.error.URLError("timed out")

        with mock.patch.object(update, "_get", get):
            info = update.check(proxies=[], mirror="someone/voice-claude")
            self.assertEqual(info["via"], "Gitee 镜像")
            self.assertEqual(info["urls"], [("GitHub", update.MAIN_ZIP.format(repo=update.REPO)),
                                            ("Gitee 镜像", "https://gitee.com/someone/voice-claude/repository/archive/main.zip")])
            self.assertIn("error", update.check(proxies=[], mirror=""))

    def test_every_source_away_names_them(self):
        with mock.patch.object(update, "_get", away):
            info = update.check(proxies=[], mirror="someone/voice-claude")
        self.assertIn("GitHub", info["error"])
        self.assertIn("jsDelivr", info["error"])
        self.assertIn("Gitee", info["error"])

    def test_a_release_with_a_checksum(self):
        rel = {"tag_name": "v0.9.0", "body": "x", "zipball_url": "https://api.github.com/zipball",
               "assets": [{"name": "voice-claude-0.9.0.zip", "browser_download_url": "https://github.com/dl/voice-claude-0.9.0.zip"},
                          {"name": "voice-claude-0.9.0.zip.sha256", "browser_download_url": "https://github.com/dl/voice-claude-0.9.0.zip.sha256"}]}

        def get(url, timeout=0):
            if url.endswith(".sha256"):
                return b"abc123  voice-claude-0.9.0.zip\n"
            return json.dumps(rel).encode()

        with mock.patch.object(update, "_get", get):
            info = update.check(proxies=["https://gh-proxy.com/"], mirror="someone/voice-claude")
        self.assertEqual((info["source"], info["sha256"], info["url"]), ("release", "abc123", "https://github.com/dl/voice-claude-0.9.0.zip"))
        self.assertEqual([n for n, _ in info["urls"]], ["GitHub", "gh-proxy.com"], "a mirror has no release zip")


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        p = mock.patch.object(update, "update_dir", lambda: self.tmp / "update")
        p.start()
        self.addCleanup(p.stop)

    def info(self, **more):
        return {"latest": "0.4.0", "urls": [("GitHub", "https://github.com/z.zip"), ("gh-proxy.com", "https://gh-proxy.com/https://github.com/z.zip"),
                                             ("Gitee 镜像", "https://gitee.com/m/z.zip")], **more}

    def test_falls_through_to_the_relay(self):
        def get(url, timeout=0):
            if url.startswith("https://gh-proxy.com/"):
                return program_zip("0.4.0")
            raise urllib.error.URLError("timed out")

        info = self.info()
        with mock.patch.object(update, "_get", get):
            root = update.download(info)
        self.assertEqual(update.staged_version(root), "0.4.0")
        self.assertEqual(info["via"], "gh-proxy.com")

    def test_a_stale_mirror_is_refused_and_every_reason_told(self):
        def get(url, timeout=0):
            if "gitee" in url:
                return program_zip("0.3.0")
            raise urllib.error.URLError("timed out")

        with mock.patch.object(update, "_get", get):
            with self.assertRaisesRegex(RuntimeError, "GitHub：timed out.*gh-proxy.com：timed out.*Gitee 镜像：包里是 0.3.0，不是 0.4.0"):
                update.download(self.info())

    def test_a_checksum_mismatch_is_refused(self):
        with mock.patch.object(update, "_get", lambda url, timeout=0: program_zip("0.4.0")):
            with self.assertRaisesRegex(RuntimeError, "校验和对不上"):
                update.download(self.info(sha256="0" * 64))
            import hashlib
            good = hashlib.sha256(program_zip("0.4.0")).hexdigest()
            self.assertEqual(update.staged_version(update.download(self.info(sha256=good))), "0.4.0")


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "voiceclaude").mkdir()
        (self.root / "voiceclaude" / "__init__.py").write_text('__version__ = "0.3.0"\n', "utf-8")
        (self.root / "voiceclaude" / "old_module.py").write_text("# stale\n", "utf-8")
        (self.root / "README.md").write_text("# old\n", "utf-8")
        (self.root / "requirements.txt").write_text("numpy\n", "utf-8")
        (self.root / ".venv").mkdir()
        (self.root / ".venv" / "keep").write_text("x", "utf-8")
        (self.root / "models").mkdir()
        (self.root / "models" / "big.onnx").write_text("m", "utf-8")
        (self.root / "config.toml").write_text("mine = 1\n", "utf-8")

    def test_download_stages_and_apply_replaces_program_files_only(self):
        with mock.patch.object(update, "_get", lambda url, timeout=0: program_zip("0.4.0")):
            staged = update.download({"url": "https://x/zip", "latest": "0.4.0"})
        self.assertEqual(update.staged_version(staged), "0.4.0")
        r = update.apply(staged, self.root)
        self.assertEqual(r["version"], "0.4.0")
        self.assertFalse(r["requirements_changed"])
        self.assertEqual((self.root / "README.md").read_text("utf-8"), "# v0.4.0\n")
        self.assertIn("0.4.0", (self.root / "voiceclaude" / "__init__.py").read_text("utf-8"))
        self.assertFalse((self.root / "voiceclaude" / "old_module.py").exists(), "a stale module must not shadow new code")
        self.assertEqual((self.root / ".venv" / "keep").read_text("utf-8"), "x")
        self.assertTrue((self.root / "models" / "big.onnx").exists())
        self.assertEqual((self.root / "config.toml").read_text("utf-8"), "mine = 1\n")
        # undo puts the old program back
        update.undo(r["backup"], self.root)
        self.assertEqual((self.root / "README.md").read_text("utf-8"), "# old\n")
        self.assertTrue((self.root / "voiceclaude" / "old_module.py").exists())

    def test_the_way_back_without_knowing_the_backup(self):
        """The settings button, the phrase and update(mode="undo") all go through undo_latest()."""
        with mock.patch.object(update, "update_dir", lambda: self.root / "nothing-here"):
            self.assertIsNone(update.latest_backup())
            with self.assertRaises(FileNotFoundError):
                update.undo_latest(self.root)
        staged = update.from_zip(self._zip_file(program_zip("0.4.0")))
        update.apply(staged, self.root)
        self.assertEqual((self.root / "README.md").read_text("utf-8"), "# v0.4.0\n")
        self.assertEqual(update.latest_backup().name, f"backup-{update.__version__}")
        self.assertEqual(update.undo_latest(self.root), update.__version__)
        self.assertEqual((self.root / "README.md").read_text("utf-8"), "# old\n")

    def test_requirements_change_is_reported(self):
        staged = update.from_zip(self._zip_file(program_zip("0.5.0", {"requirements.txt": "numpy\nnewdep\n"})))
        r = update.apply(staged, self.root)
        self.assertTrue(r["requirements_changed"])
        for exe, how in ((self.root / "none", "再双击 install.bat 修复安装"), (Path(__file__), "再双击 voice-claude.exe 修复安装")):
            with mock.patch.object(settings_ops.update, "apply", lambda staged: r), mock.patch.object(settings_ops.paths, "LAUNCHER_PYTHON", exe):
                said = settings_ops.SettingsOps._update(mock.Mock(), "apply")
            self.assertEqual(said, {"ok": True, "message": "更新到 0.5.0 了，依赖也有变化：退出 voice-claude，" + how})

    def test_a_zip_that_is_not_the_program_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x/readme.txt", "no")
        with self.assertRaisesRegex(ValueError, "不是 voice-claude"):
            update.from_zip(self._zip_file(buf.getvalue()))

    def test_the_one_asked_for_last_is_applied(self):
        """Going back to an older version: its zip, after a newer one had been downloaded."""
        with mock.patch.object(update, "_get", lambda url, timeout=0: program_zip("0.6.0", top="b/")):
            update.download({"url": "u", "latest": "0.6.0"})
        self.assertEqual(update.staged_version(update.latest_staged()), "0.6.0")
        update.from_zip(self._zip_file(program_zip("0.4.0", top="a/")))
        self.assertEqual(update.staged_version(update.latest_staged()), "0.4.0")
        with self.assertRaises(zipfile.BadZipFile):
            update.from_zip(self._zip_file(b"half a zip"))
        with mock.patch.object(update, "_get", lambda url, timeout=0: program_zip("0.5.0")), self.assertRaisesRegex(RuntimeError, "包里是 0.5.0，不是 0.6.0"):
            update.download({"url": "u", "latest": "0.6.0"})
        self.assertEqual(update.staged_version(update.latest_staged()), "0.4.0")  # still there after those
        self.assertEqual(len(list((update.update_dir() / "staged").iterdir())), 1)

    def _zip_file(self, data: bytes) -> Path:
        p = Path(tempfile.mkdtemp()) / "prog.zip"
        p.write_bytes(data)
        return p


if __name__ == "__main__":
    unittest.main()
