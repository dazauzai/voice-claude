"""native_files.py: files come back byte for byte, keys are never touched, commands can be stopped."""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from voiceclaude import native_files as nf
from voiceclaude import paths


class TextTests(unittest.TestCase):
    def test_every_encoding_goes_back_unchanged(self):
        for raw in ("你好\r\n第二行\r\n".encode("gb18030"), "你好\n".encode("utf-8"), b"\xef\xbb\xbf" + "带 BOM\r\n".encode("utf-8"),
                    b"\xff\xfe" + "UTF-16\r\n".encode("utf-16-le"), b"plain\n", b""):
            f = nf.decode(raw)
            self.assertEqual(f.encode(f.text), raw)

    def test_binary_is_refused(self):
        for raw in (b"\x00\x01\x02\x03", b"MZ\x90\x00\x03\x00\x00\x00"):
            with self.assertRaises(nf.NotText):
                nf.decode(raw)

    def test_an_edit_keeps_line_endings_and_encoding(self):
        raw = "甲\r\n乙\r\n丙\r\n".encode("gb18030")
        f = nf.decode(raw)
        new = f.encode(nf.replaced(f, "甲\n乙", "甲\n新的一行\n乙"))  # the model writes \n
        self.assertEqual(new, "甲\r\n新的一行\r\n乙\r\n丙\r\n".encode("gb18030"))

    def test_an_edit_must_hit_exactly_one_place(self):
        f = nf.decode(b"a\nb\na\n")
        for old in ("", "zzz", "a"):
            with self.assertRaises(ValueError):
                nf.replaced(f, old, "x")
        self.assertEqual(nf.replaced(f, "a", "x", every=True), "x\nb\nx\n")

    def test_a_rewrite_keeps_the_files_ways(self):
        old = nf.decode("一\r\n二\r\n".encode("gb18030"))
        self.assertEqual(nf.rewritten_bytes(old, "三\n四\n"), "三\r\n四\r\n".encode("gb18030"))

    def test_new_scripts_run_on_windows(self):
        self.assertEqual(nf.new_file_bytes(Path("a.bat"), "echo 1\necho 2\n"), b"echo 1\r\necho 2\r\n")
        self.assertTrue(nf.new_file_bytes(Path("a.ps1"), "echo 你好\n").startswith(b"\xef\xbb\xbf"))
        self.assertEqual(nf.new_file_bytes(Path("a.py"), "x = 1\n"), b"x = 1\n")


class SecretTests(unittest.TestCase):
    def test_keys_are_neither_read_nor_written(self):
        home = Path.home()
        for p in (paths.HOME_DIR / "auth.json", home / ".ssh" / "id_rsa", home / ".codex" / "auth.json", home / ".aws" / "credentials"):
            self.assertTrue(nf.refuse_read(p), p)
            self.assertTrue(nf.refuse_write(p), p)

    def test_everyday_files_are(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(nf.refuse_read(Path(d) / "a.py"), "")
            self.assertEqual(nf.refuse_write(Path(d) / "a.py"), "")

    def test_voice_claudes_own_settings_are_not_written_directly(self):
        self.assertTrue(nf.refuse_write(paths.CONFIG_FILE))

    def test_a_command_on_the_key_file_is_refused(self):
        self.assertTrue(nf.refuse_command(f'type "{paths.HOME_DIR / "auth.json"}"'))
        self.assertEqual(nf.refuse_command("dir"), "")

    def test_outside(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(nf.outside(Path(d) / "x" / "a.txt", d))
        self.assertTrue(nf.outside(Path.home() / "Desktop" / "a.txt", r"C:\proj"))


class CommandTests(unittest.TestCase):
    def run_(self, cmd, timeout=30.0, shell="", stop=None):
        return nf.run_command(cmd, tempfile.gettempdir(), timeout, stop or threading.Event(), shell)

    def test_exit_code_and_chinese_output(self):
        self.assertEqual(self.run_("Write-Output '你好'"), (0, "你好", ""))
        code, out, ended = self.run_("echo 你好& exit /b 3", shell="cmd")
        self.assertEqual((code, out.strip(), ended), (3, "你好", ""))

    def test_it_can_be_stopped_with_everything_it_started(self):
        stop = threading.Event()
        threading.Timer(1.5, stop.set).start()
        t0 = time.monotonic()
        code, _, ended = self.run_(f'& "{sys.executable}" -c "import time; time.sleep(60)"', stop=stop)
        self.assertEqual(ended, "stopped")
        self.assertLess(time.monotonic() - t0, 10)

    def test_a_timeout_ends_it(self):
        self.assertEqual(self.run_("Start-Sleep 60", timeout=1.0)[2], "timeout")


class PictureTests(unittest.TestCase):
    def test_a_large_picture_is_made_smaller(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.png"
            Image.new("RGB", (4000, 1000), "red").save(p)
            url = nf.load_image(p)
            head, data = url.split(",", 1)
            self.assertTrue(head.startswith("data:image/"))
            self.assertEqual(max(Image.open(io.BytesIO(base64.b64decode(data))).size), nf.IMAGE_EDGE)


if __name__ == "__main__":
    unittest.main()
