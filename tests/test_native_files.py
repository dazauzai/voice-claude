"""native_files.py: files come back byte for byte, keys are never touched, commands can be stopped."""
from __future__ import annotations

import _winapi
import base64
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import native_files as nf
from voiceclaude import paths, risk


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

    def test_each_place_keeps_its_own_line_ending(self):
        f = nf.decode(b"x\r\ny\r\nq\r\nx\ny\n")
        self.assertEqual(nf.replaced(f, "x\ny", "1\n2", every=True), "1\r\n2\r\nq\r\n1\n2\n")
        with self.assertRaises(ValueError):
            nf.replaced(f, "x\ny", "z")  # there twice, whatever the line endings
        f = nf.decode(b"a\nb\nc\nd\r\ne\r\n")  # most lines use \n, the ones in question do not
        self.assertEqual(nf.replaced(f, "d\ne", "d\nnew\ne"), "a\nb\nc\nd\r\nnew\r\ne\r\n")
        self.assertEqual(nf.replaced(f, "e", "e\nf"), "a\nb\nc\nd\r\ne\r\nf\r\n")
        self.assertEqual(nf.replaced(f, "b", r"\1 \g<0>"), "a\n\\1 \\g<0>\nc\nd\r\ne\r\n")

    def test_a_gbk_file_gets_no_characters_gbk_does_not_have(self):
        f = nf.decode("你好\r\n世界".encode("gbk"))
        with self.assertRaisesRegex(nf.NotText, "GBK.*😀 ñ"):
            f.encode(nf.replaced(f, "世界", "世界😀ñ"))
        self.assertEqual(f.encode(nf.replaced(f, "世界", "大家")), "你好\r\n大家".encode("gbk"))
        f = nf.decode("你好😀".encode("gb18030"))  # this one has them already
        self.assertEqual(f.encode(f.text + "ñ"), "你好😀ñ".encode("gb18030"))
        with self.assertRaisesRegex(nf.NotText, "UTF-8.*U\\+D83D"):
            nf.decode("你好".encode()).encode("你好\ud83d")

    def test_a_powershell_script_gets_a_bom_with_its_first_chinese(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.ps1"
            p.write_bytes(b"Write-Host hi\r\n")
            f = nf.read_text(p)
            self.assertEqual(f.encode(nf.replaced(f, "hi", "你好")), "\ufeffWrite-Host 你好\r\n".encode())
            self.assertEqual(nf.rewritten_bytes(f, "echo 你好\n"), "\ufeffecho 你好\r\n".encode())
            self.assertEqual(f.encode(nf.replaced(f, "hi", "hello")), b"Write-Host hello\r\n")
            p.write_bytes("# 你好\n".encode())  # its first line works without one: left as it is
            self.assertEqual(nf.read_text(p).encode("# 大家好\n"), "# 大家好\n".encode())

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

    def test_another_spelling_is_the_same_file(self):
        key = paths.HOME_DIR / "auth.json"
        drive, rest = str(key)[0], str(key)[3:]
        for p in ("\\\\?\\" + str(key), "\\\\.\\" + str(key), f"\\\\localhost\\{drive}$\\{rest}", f"{key}::$DATA", f"{key}.", str(key).upper()):
            self.assertTrue(nf.refuse_read(p), p)
            self.assertTrue(nf.refuse_write(p), p)

    def home(self) -> Path:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        h = Path(os.path.realpath(t.name))
        for n in (".aws/credentials", ".npmrc", ".docker/config.json", ".netrc", ".pgpass", ".pypirc", ".claude.json", ".ssh/id_work", ".ssh/config", ".codex/auth.json",
                  "notes.txt", "daemon.log"):
            (h / n).parent.mkdir(exist_ok=True)
            (h / n).write_text("x", "utf-8")
        for p in (mock.patch.dict(os.environ, {"USERPROFILE": str(h), "HOME": str(h)}), mock.patch.object(paths, "HOME_DIR", h / ".voice-claude"),
                  mock.patch.object(paths, "AUTH_FILE", h / ".voice-claude" / "auth.json")):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("CODEX_HOME", None)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        (h / ".voice-claude").mkdir()
        for n in ("auth.json", "state.json", "daemon.log"):
            (h / ".voice-claude" / n).write_text("x", "utf-8")
        return h

    def test_what_is_not_moved(self):
        """Nor a folder that has any of it inside: a program that looks for its keys would not find them any more."""
        h = self.home()
        for n in ("论文", "归档/2025"):
            (h / n).mkdir(parents=True)
        for p in (".ssh/id_work", ".ssh", ".aws", ".codex", ".voice-claude", ".voice-claude/state.json", ".claude.json", "."):
            self.assertTrue(nf.refuse_move(h / p), p)
        for p in ("notes.txt", "论文", "归档", "归档/2025", "还没有的", "daemon.log"):
            self.assertEqual(nf.refuse_move(h / p), "", p)
        self.assertEqual(nf.refuse_move(Path(paths.REPO_DIR)), nf.CORE)
        self.assertEqual(nf.refuse_move(Path(paths.REPO_DIR).parent), nf.CORE)
        self.assertEqual(nf.refuse_move(Path(paths.REPO_DIR) / "docs"), "")

    def test_a_command_does_not_get_at_the_keys(self):
        self.home()
        for c in ("gc ~\\.aws\\credentials", "type %USERPROFILE%\\.npmrc", "gc $env:USERPROFILE\\.docker\\config.json", "cat ~/.netrc", "gc ~\\.pgpass", "gc $HOME\\.pypirc",
                  "gc ~\\.claude.json", "cd ~\\.ssh; gc id_work", "gc ~\\.voice-claude\\au*.json", "gc ~\\.voice-claude\\*.json", "Get-ChildItem ~\\.voice-claude -Filter *.json | Get-Content",
                  "Copy-Item ~\\.voice-claude D:\\backup -Recurse", "Compress-Archive ~\\.ssh keys.zip", "git credential fill",
                  "python -c \"print(open(r'%USERPROFILE%\\.npmrc').read())\""):
            self.assertEqual(nf.refuse_command(c, "C:\\"), nf.KEYS_IN_COMMAND, c)
        for c in ("gc ~\\notes.txt", "dir ~\\.voice-claude", "Get-ChildItem ~", "gc ~\\.voice-claude\\daemon.log -Tail 20", "cd ~\\.ssh; gc config", "Test-Path ~\\.npmrc",
                  "robocopy ~\\docs D:\\backup"):
            self.assertEqual(nf.refuse_command(c, "C:\\"), "", c)

    def test_nobody_looks_into_a_shared_folder_before_the_question(self):
        """That alone calls at the other computer, with the user's name (and waits about five seconds when there is none)."""
        looked, far = [], lambda p: str(p).replace("/", "\\").startswith("\\\\203")

        def shut(name, f, *no):
            def g(p=".", *a, **k):
                if not far(p):
                    return f(p, *a, **k)
                looked.append((name, str(p)))
                if no:
                    return no[0]
                raise FileNotFoundError(2, "", str(p))
            return g
        nas = "\\\\203.0.113.7\\x"
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("x")
            with (mock.patch.multiple(os, **{n: shut(n, getattr(os, n)) for n in ("stat", "lstat", "scandir", "listdir", "open")}), mock.patch("builtins.open", shut("open", open)),
                  mock.patch.multiple(os.path, **{n: shut(n, getattr(os.path, n), False) for n in ("exists", "isfile", "isdir", "lexists", "islink")}),
                  mock.patch("os.path.realpath", shut("realpath", os.path.realpath, nas))):
                for c in (f"copy a.txt {nas}\\a.txt", f"Copy-Item a.txt {nas}", f"echo hi > {nas}\\a.txt", f"cd {nas}; copy /y a.txt b.txt", f"$d='{nas}'; Copy-Item a.txt $d", f"robocopy a {nas} /MIR",
                          f"type {nas}\\a.txt", f"Get-Content {nas}\\*.txt", f"Remove-Item {nas}\\a.txt", f"Remove-Item {nas} -Recurse", f"Expand-Archive {nas}\\a.zip . -Force", f"Expand-Archive a.zip {nas} -Force",
                          f"git -C {nas} checkout -- a.txt", f"cmd /c \"copy a.txt {nas}\"", f"Get-ChildItem *.txt | % {{ Copy-Item $_ {nas} }}", f"copy {nas}\\b.txt a.txt"):
                    risk.dangers(c, cwd=d)
                    self.assertEqual(nf.refuse_command(c, d), "", c)
                    self.assertEqual(looked, [], c)
                self.assertEqual(nf.refuse_command(f"type {nas}\\.netrc", d), nf.KEYS_IN_COMMAND)  # its name is enough
                self.assertEqual(looked, [])
                risk.dangers("copy a.txt b.txt", cwd=nas)  # a conversation whose own folder is there: that one is looked into
                self.assertTrue(looked)

    def test_a_command_does_not_change_the_program_or_its_data(self):
        h, repo = self.home(), Path(os.path.realpath(paths.REPO_DIR))
        d = h / ".voice-claude"
        for c in (f"'x' | sc '{d}\\state.json'", f"cd '{d}'; Add-Content state.json x", f"Rename-Item '{d}\\state.json' b", f"Move-Item '{d}\\state.json' D:\\b", f"Remove-Item '{d}' -Recurse",
                  f"Add-Content '\\\\?\\{d}\\state.json' x"):
            self.assertEqual(nf.refuse_command(c, "C:\\"), nf.OWN_DATA, c)
        for c in (f"'x' | sc '{repo}\\voiceclaude\\risk.py'", f"cd '{repo}'; Add-Content voiceclaude/risk.py x", f"cd '{repo}\\voiceclaude'; Move-Item risk.py risk2.py",
                  f"git -C '{repo}' checkout HEAD~1 voiceclaude/risk.py", f"git -C '{repo}' reset --hard", f"Remove-Item '{repo}' -Recurse", f"Move-Item '{repo}\\voiceclaude' D:\\x",
                  f"Copy-Item D:\\x\\risk.py '{repo}\\voiceclaude'"):
            self.assertEqual(nf.refuse_command(c, "C:\\"), nf.CORE, c)
        for c in (f"cd '{repo}'; del x.tmp", f"Get-ChildItem '{repo}' -Filter *.tmp | Remove-Item", f"gc '{repo}\\voiceclaude\\risk.py'", f"git -C '{repo}' status"):
            self.assertEqual(nf.refuse_command(c, "C:\\"), "", c)

    def test_outside(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(nf.outside(Path(d) / "x" / "a.txt", d))
            for sub in ("work", "elsewhere"):
                (Path(d) / sub).mkdir()
            _winapi.CreateJunction(str(Path(d) / "elsewhere"), str(Path(d) / "work" / "link"))
            with mock.patch("tempfile.gettempdir", lambda: r"C:\nowhere"):
                self.assertEqual([nf.outside(f"{p}\\work\\{x}", f"{d}\\work") for p in (d, "\\\\?\\" + d) for x in ("a.txt", "new\\a.txt", "link\\a.txt")], [False, False, True] * 2)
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
