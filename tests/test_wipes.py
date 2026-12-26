"""wipes.py: what is never done, and what only delete_files may do. Not one of these commands is run here: they are only judged. Where the way to
the shell is looked at a stand-in takes them, and they name a drive that is not there: so nothing could happen even if all of it failed."""
from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from tests import test_deletes, test_delivery, test_engine_codex, test_switchboard, test_tool_gate
from voiceclaude import native_files, ok_use_mcp, paths, recycle, risk, self_dev, switchboard, wipes
from voiceclaude.claude import LOOK_ID

HOME = r"C:\Users\testuser"
ENV = {"USERPROFILE": HOME, "HOMEDRIVE": "C:", "HOMEPATH": r"\Users\testuser", "APPDATA": HOME + r"\AppData\Roaming", "LOCALAPPDATA": HOME + r"\AppData\Local",
       "TEMP": HOME + r"\AppData\Local\Temp", "SystemRoot": r"C:\Windows", "windir": r"C:\Windows", "SystemDrive": "C:", "ProgramFiles": r"C:\Program Files",
       "ProgramFiles(x86)": r"C:\Program Files (x86)", "ProgramData": r"C:\ProgramData", "OneDrive": HOME + r"\OneDrive", "VOICECLAUDE_TESTING": "1"}
KNOWN = {"桌面": HOME + r"\Desktop", "文档": HOME + r"\Documents", "下载": HOME + r"\Downloads", "图片": HOME + r"\OneDrive\图片", "视频": r"E:\视频", "音乐": HOME + r"\Music"}
TABLE = Path(__file__).parent / "data" / "wipes.txt"
WIPE = "Remove-Item D:\\* -Recurse -Force"  # only ever judged
NOT_THERE = next((x for x in "QWYXVUTSRPONMLKJIHGFEB" if not os.path.exists(f"{x}:\\")), "")
HARMLESS = f"Remove-Item {NOT_THERE}:\\* -Recurse -Force"  # what goes through an engine or a gate


@contextmanager
def made_up():
    """A computer with a user, a desktop and drives that are not those of this one."""
    with mock.patch.dict(os.environ, ENV, clear=True), mock.patch.object(paths, "known_folders", return_value={k: Path(v) for k, v in KNOWN.items()}):
        yield


def table() -> list[tuple[str, str, str]]:
    """[(what it would do, "" when it is only asked about; where it runs; the command)]"""
    out, what = [], ""
    for line in TABLE.read_text("utf-8").splitlines():
        if line.startswith("== "):
            what = "" if line == "== asked" else line[3:]
        elif line.strip() and not line.startswith("#"):
            cwd, command = "D:\\work", line
            if line.startswith("[") and "] " in line and not line.startswith(("[IO.", "[System.")):
                cwd, command = line[1:].split("] ", 1)
            out.append((what, cwd, command.replace("⏎", "\n")))
    return out


@unittest.skipUnless(os.name == "nt", "Windows paths")
class JudgeTests(unittest.TestCase):
    def setUp(self):
        here = made_up()
        here.__enter__()
        self.addCleanup(here.__exit__, None, None, None)

    def told(self, command: str, cwd: str = "D:\\work", **more) -> str:
        no = wipes.judge(command, cwd, **more)
        return no.told if no else ""

    def test_each(self):
        for what, cwd, command in table():
            with self.subTest(command=command, cwd=cwd):
                no = wipes.judge(command, cwd)
                self.assertEqual(bool(what), bool(no), no)
                if no:
                    self.assertTrue(no.what.startswith(what), no.what)
                    self.assertTrue(no.told.startswith(wipes.SAYS), no.told)
                    self.assertIn(no.what, no.told)

    def test_what_the_model_hears(self):
        self.assertEqual(self.told(WIPE), "不做：这条命令会删掉整个 D 盘，用户同意了也不执行。不要换个写法，也不要写成脚本再试。照实告诉用户它会删掉整个 D 盘；真要做，请用户自己动手。")
        self.assertIn("（C:\\Users\\testuser）", self.told("Remove-Item ~ -Recurse"))  # which one is said, except of a drive
        for command, name, files in ((r"Remove-Item ~\Desktop\* -Recurse", KNOWN["桌面"], "*;*/"), (r"Remove-Item ~\Desktop\*", KNOWN["桌面"], "*"), (r"Remove-Item E:\视频 -Recurse", "E:\\视频", "*;*/"),
                                     ("Remove-Item $env:OneDrive -Recurse", HOME + r"\OneDrive", "*;*/")):
            told = self.told(command)
            self.assertIn(f"用 delete_files，path 写 {name}，files 写 {files}，用户看过清单", told)
            self.assertNotIn("自己动手", told)

    def test_a_name_with_nothing_in_it(self):
        self.assertIn("$dir 在这条命令里没有值", self.told('Remove-Item "$dir\\*" -Recurse -Force'))
        self.assertIn("会删掉整个 D 盘。把路径写全再来。", self.told('Remove-Item "$dir\\*" -Recurse -Force'))
        self.assertIn("$env:TMPDIR 在这条命令里没有值", self.told('Remove-Item "$env:TMPDIR\\*" -Recurse -Force'))
        self.assertEqual(self.told('Remove-Item "$dir\\*" -Recurse -Force', fresh=False), "")  # a terminal that is open may know it
        self.assertEqual(self.told("Remove-Item D:\\* -Recurse", fresh=False), self.told("Remove-Item D:\\* -Recurse"))

    def test_a_folder_it_cannot_get_into(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self.told(f"cd '{t}'; Remove-Item * -Recurse -Force", HOME), "")
            told = self.told(f"cd '{t}\\没有'; Remove-Item * -Recurse -Force", HOME)
            self.assertIn(f"没有 {t}\\没有 这个文件夹，进不去，后面的命令就在 {HOME} 里运行，会删掉整个用户文件夹", told)
            self.assertEqual(self.told(f"cd '{t}\\没有'; Remove-Item * -Recurse -Force", t), "")  # what it would do there is asked about

    def test_an_empty_folder_laid_over_it(self):
        with tempfile.TemporaryDirectory() as t:
            empty, full = Path(t, "空"), Path(t, "满")
            empty.mkdir()
            full.mkdir()
            (full / "a.txt").write_text("x", "utf-8")
            self.assertIn("删掉整个 D 盘", self.told(f'robocopy "{empty}" D:\\ /MIR'))
            self.assertIn("删掉整个桌面", self.told(f'robocopy "{empty}" %USERPROFILE%\\Desktop /MIR /NFL'))
            self.assertEqual(self.told(f'robocopy "{full}" E:\\ /MIR'), "")  # a copy of everything on another drive
            self.assertEqual(self.told(f'robocopy "{empty}" D:\\ /E'), "")
            self.assertEqual(self.told(f'Expand-Archive a.zip "{empty}"; robocopy "{empty}" D:\\ /MIR'), "")  # by then there is something in it

    def test_what_a_script_for_diskpart_says(self):
        with tempfile.TemporaryDirectory() as t:
            script = Path(t, "s.txt")
            for words, no in (("select disk 1\nclean\n", True), ("select volume 3\nformat fs=ntfs quick\n", True), ("list disk\n", False)):
                script.write_text(words, "utf-8")
                self.assertEqual(bool(self.told(f'diskpart /s "{script}"')), no, words)

    def test_through_a_link(self):
        """A folder that leads to the desktop: what is in it is what is on the desktop, and taking the link away takes nothing."""
        with tempfile.TemporaryDirectory() as t, mock.patch.object(paths.Real, "at", lambda self, p: HOME.lower() + "\\desktop" if str(p).endswith("链") else os.path.normcase(str(p))):
            link = f"{t}\\链"
            self.assertIn("删掉整个桌面", self.told(f"Remove-Item '{link}\\*' -Recurse"))
            self.assertEqual(self.told(f"Remove-Item '{link}' -Recurse"), "")
        with mock.patch.object(paths.Real, "at", lambda self, p: "e:\\搬过去的" if str(p).lower().endswith("\\desktop") else os.path.normcase(str(p))):  # the desktop itself is one
            self.assertIn("删掉整个桌面", self.told("Remove-Item E:\\搬过去的\\* -Recurse"))

    def test_nobody_knocks_at_another_computer(self):
        with mock.patch("os.path.realpath", side_effect=AssertionError("looked at it")), mock.patch("os.path.isdir", side_effect=AssertionError("looked at it")), \
                mock.patch.object(wipes, "_places", return_value=[]):
            self.assertIn("删掉整个共享文件夹", self.told("Remove-Item \\\\nas\\照片\\* -Recurse", "\\\\nas\\照片"))
        with mock.patch.object(wipes, "open", create=True) as opened:
            self.assertEqual(self.told("diskpart /s \\\\nas\\照片\\a.txt"), "")
        opened.assert_not_called()

    def test_it_does_not_take_long(self):
        """A line is at most 32 KB long on Windows. Whatever is in it, nobody waits for this."""
        for piece in ('"', "'", "(", ")", "{", "a(", "$x ", "$x=1;", "a=1;", "<<a ", "a<<b\n", "@'\n", "'@\n", "rm ", "rm $x;", "rd /s ", "D:\\*,", "| ", "ssh ", "echo ", "\\", "/", "* ", "for x in ", "-r ",
                      "cd a;", "cmd /c ", "powershell -c ", "Path(", "rmtree(", "`", "%a%", "${a}", "\n", " ", "set a=b&", "Remove-Item (", "x,", "[a]::", "''"):
            for tail in ("", "\nRemove-Item $q\\* -Recurse"):
                with self.subTest(piece=piece, tail=tail):
                    t = time.perf_counter()
                    wipes.judge(piece * (8000 // len(piece)) + tail, HOME)
                    self.assertLess(time.perf_counter() - t, 5)

    def test_it_never_fails(self):
        with mock.patch.object(wipes, "_steps", side_effect=ValueError("x")), self.assertLogs("voiceclaude.wipes", "ERROR"):
            self.assertFalse(wipes.empties_bin("Clear-RecycleBin"))
        with mock.patch.object(wipes, "_Walk", side_effect=ValueError("x")), self.assertLogs("voiceclaude.wipes", "ERROR"):
            self.assertIsNone(wipes.judge(WIPE))
        for command in ("", " ", "'", '"', "(", ")", "}", "{", "|", "$", "%", "`", "\\", "rm", "rm -rf", "rm '", "for in", "for %i in", "$x =", "$x in", "cd", "find", "xargs", "cmd /c", "wsl",
                        "wsl -d", "if exist x", "> ", "2>", "rm > ", "rd /s /q \"", "Get-ChildItem | ", "format", "diskpart /s", "robocopy /MIR", "Remove-Item -Path", "\x00", "rm \x00 -rf", "diskpart /s D:\\\x00.txt"):
            with self.subTest(command=command), self.assertNoLogs("voiceclaude.wipes"):
                self.assertIsNone(wipes.judge(command, HOME))


@unittest.skipUnless(os.name == "nt", "Windows paths")
class StepTests(unittest.TestCase):
    """What else the user is asked about can be such a command too."""

    def refused(self, action: str, facts: dict | None, detail: str = "") -> bool:
        with made_up():
            return wipes.of_step(action, detail, facts) is not None

    def test_kinds(self):
        for action, facts, no in (
                ("native_shell", {"kind": "shell", "command": WIPE}, True), ("background_job", {"kind": "shell", "command": WIPE}, True), ("ok_use_command", {"kind": "shell", "command": WIPE}, True),
                ("background_job", {"kind": "job_stop", "command": WIPE}, False),  # stopping one that runs
                ("open_app", {"kind": "open_app", "name": "清理", "command": "cmd /c rd /s /q D:\\"}, True), ("open_app", {"kind": "open_app", "name": "记事本", "command": "notepad.exe"}, False),
                ("type", {"kind": "type", "text": WIPE, "window": "Windows PowerShell", "program": "powershell.exe"}, True),
                ("type", {"kind": "type", "text": WIPE, "window": "笔记.txt", "program": "notepad.exe"}, False),  # only written down
                ("ok_use_command", {"kind": "steps", "steps": [{"kind": "shell", "command": "echo 1"}, {"kind": "shell", "command": WIPE}]}, True),
                ("ok_use_command", {"kind": "steps", "steps": [{"kind": "shell", "command": "echo 1"}]}, False),
                ("codex_shell", {"kind": "shell", "command": "rm -rf *", "at": HOME}, True), ("codex_shell", {"kind": "shell", "command": "rm -rf *"}, False),
                ("native_write", {"kind": "delete_files", "folder": "D:\\", "changes": []}, False), ("click", {"kind": "click", "target": "格式化"}, False), ("codex_shell", {"kind": "permissions"}, False)):
            with self.subTest(action=action, facts=facts):
                self.assertEqual(self.refused(action, facts), no)
        self.assertTrue(self.refused("codex_shell", None, WIPE))
        self.assertFalse(self.refused("native_write", None, WIPE))

    def test_a_terminal_that_is_open_may_know_the_name(self):
        c = 'Remove-Item "$dir\\*" -Recurse'
        self.assertEqual([self.refused(a, {"kind": "shell", "command": c, "cwd": "D:\\work"}) for a in ("native_shell", "ok_use_command")], [True, False])


@unittest.skipUnless(os.name == "nt", "Windows paths")
class InsteadTests(test_deletes.Case):
    """What delete_files makes of the call that the model is told to make."""

    def test_all_of_it_is_on_the_list(self):
        self.make("a.txt", "旧资料/b.txt")
        for command, going in ((f'Remove-Item "{self.top}\\*" -Recurse -Force', "a.txt 旧资料/"), (f'Remove-Item "{self.top}\\*"', "a.txt"),
                               (f'Get-ChildItem "{self.top}" -Directory | Remove-Item -Recurse -Force', "旧资料/")):
            with mock.patch.object(paths, "known_folders", return_value={"桌面": self.top}):
                path, files = re.search(r"用 delete_files，path 写 (.+?)，files 写 (.+?)，", wipes.judge(command, str(self.top.parent)).told).groups()
                self.assertEqual((path, self.names(self.plan(files))), (str(self.top), going))  # (in full: 桌面 may be a folder of the project)
                self.assertIn("，要留下的写进 skip，", wipes.judge(command + " -Exclude *.lnk", str(self.top.parent)).told)


class BinTests(unittest.TestCase):
    def told(self, held, command: str = "", **facts) -> tuple[str, list]:
        with mock.patch.object(recycle, "counted", side_effect=held if isinstance(held, Exception) else None, return_value=held) as counted:
            return wipes.bin_told({"kind": "shell", "command": command, **facts}), [c.args for c in counted.call_args_list]

    def test_what_is_in_it(self):
        self.assertEqual(self.told((128, 3 << 30), "Clear-RecycleBin -Force"), ("回收站里有 128 个，一共 3.0 GB，清空以后拿不回来。", [("",)]))
        self.assertEqual(self.told((3, 2048), "Clear-RecycleBin -DriveLetter D -Force"), ("D 盘的回收站里有 3 个，一共 2 KB，清空以后拿不回来。", [("D",)]))
        self.assertEqual(self.told((3, 2048), "rd /s /q C:\\$Recycle.Bin"), ("C 盘的回收站里有 3 个，一共 2 KB，清空以后拿不回来。", [("C",)]))
        self.assertEqual(self.told((0, 0), "Clear-RecycleBin"), ("回收站现在是空的。", [("",)]))
        for command in ("nircmd.exe emptybin", "rd /s /q \\$Recycle.Bin"):
            self.assertEqual(self.told((0, 0), command), ("回收站现在是空的。", [("",)]), command)
        for command in ("Clear-RecycleBin -DriveLetter C,D -Force", 'cmd /c "rd /s /q C:\\$Recycle.Bin & rd /s /q D:\\$Recycle.Bin"'):  # of all there are, when it is not one
            self.assertEqual(self.told((9, 2048), command), ("回收站里有 9 个，一共 2 KB，清空以后拿不回来。", [("",)]), command)
        self.assertEqual(self.told((2, 5), "", kind="click", target="清空回收站")[0], "回收站里有 2 个，一共 5 字节，清空以后拿不回来。")

    def test_when_it_cannot_be_counted_and_when_it_is_not_emptied(self):
        self.assertEqual(self.told(None, "Clear-RecycleBin -Force")[0], "清空以后拿不回来。")
        with self.assertLogs("voiceclaude.wipes", "ERROR"):
            self.assertEqual(self.told(OSError("x"), "Clear-RecycleBin -Force")[0], "清空以后拿不回来。")
        for command in ("Remove-Item a.txt", "Get-Help Clear-RecycleBin", "git commit -m 'Clear-RecycleBin'", "dir C:\\$Recycle.Bin"):
            self.assertEqual(self.told((1, 1), command), ("", []), command)
        self.assertEqual(wipes.bin_told(None), "")

    def test_no_test_looks_into_the_real_one(self):
        with self.assertRaises(RuntimeError):
            recycle.counted()


@unittest.skipUnless(os.name == "nt", "Windows paths")
class GateTests(unittest.TestCase):
    setUp_board, tearDown = test_switchboard.SwitchboardTests.setUp, test_switchboard.SwitchboardTests.tearDown

    def setUp(self):
        self.setUp_board()
        self.sb.switch_to_project("Atlas")
        self.line = self.sb.active()
        self.ask = mock.patch.object(self.sb, "ask_frontend", return_value=switchboard.Answer(True)).start()

    def gate(self, command: str, action: str = "native_shell") -> tuple[bool, str]:
        return self.sb.gate(self.line.id, action, f"要运行：{command}，可以吗？", command, {"kind": "shell", "command": command, "cwd": "D:\\work"})

    def test_no_setting_lets_it_through_and_nobody_is_asked(self):
        for transparent in (False, True):
            self.cfg.transparent = transparent
            for policy in ("ask", "allow", "deny"):
                for action in ("native_shell", "background_job", "codex_shell", "ok_use_command"):
                    self.cfg.permissions[action] = policy
                    ok, why = self.gate(WIPE, action)
                    self.assertFalse(ok)
                    self.assertTrue(why.startswith("不做：这条命令会删掉整个 D 盘"), why)
        self.ask.assert_not_called()
        self.cfg.transparent = False
        self.cfg.permissions["native_shell"] = "allow"
        self.assertEqual(self.gate("Remove-Item D:\\旧项目 -Recurse"), (True, ""))  # everything else as it is set
        self.cfg.permissions["native_shell"] = "ask"
        self.assertEqual(self.gate("Remove-Item D:\\旧项目 -Recurse"), (True, ""))
        self.assertEqual(self.ask.call_count, 1)

    def test_it_is_noted_down(self):
        with mock.patch.object(self.line.store, "note_down") as note:
            self.gate(WIPE)
        self.assertEqual((note.call_args.args[1], note.call_args.kwargs), ("asked", {"q": "删掉整个 D 盘", "yes": False, "said": "", "what": "native_shell", "barred": "never"}))

    def test_what_claude_code_was_not_let_do_is_noted_down_too(self):
        with mock.patch.object(self.line.store, "note_down") as note:
            ok, why = self.sb.gate_tool(self.line.id, "Bash", {"command": "rm -rf *", "cwd": "D:\\"}, "tu1")
        self.assertEqual((ok, why[:3], note.call_args.kwargs["q"], note.call_args.kwargs["barred"]), (False, "不做：", "删掉整个 D 盘", "never"))

    def test_a_job_in_the_background(self):
        self.cfg.permissions["background_job"] = "allow"
        with mock.patch.object(self.jobs, "start") as start:
            r = self.sb.control_request(self.line.id, "run_in_background", {"command": HARMLESS})
        start.assert_not_called()
        self.assertEqual((r["ok"], r["message"][:3]), (False, "不做："))

    def test_one_of_several_steps(self):
        self.cfg.permissions.update({"type": "allow", "open_app": "allow"})
        facts = [{"kind": "open_app", "name": "终端", "command": "wt.exe"}, {"kind": "type", "text": WIPE, "window": "终端", "program": "WindowsTerminal.exe"}]
        r = self.sb.control_request(self.line.id, "ask", {"action": "batch", "actions": ["open_app", "type"], "question": "q", "facts": facts})
        self.assertEqual((r["ok"], r["message"][:3]), (False, "不做："))
        facts[1]["text"] = "Get-Date"
        self.assertTrue(self.sb.control_request(self.line.id, "ask", {"action": "batch", "actions": ["open_app", "type"], "question": "q", "facts": facts})["ok"])

    def test_the_bin_is_emptied_in_several_steps(self):
        self.cfg.permissions.update({"click": "ask", "hotkey": "allow"})
        facts = [{"kind": "click", "target": "清空回收站"}, {"kind": "hotkey", "keys": ["enter"]}]
        with mock.patch.object(recycle, "counted", return_value=(128, 5 << 20)):
            self.sb.control_request(self.line.id, "ask", {"action": "batch", "actions": ["click", "hotkey"], "question": "我想点「清空回收站」，然后按回车，可以吗？", "facts": facts})
        self.assertIn("然后按回车。回收站里有 128 个，一共 5 MB，清空以后拿不回来。可以吗？", " ".join(map(str, self.ask.call_args.args)))

    def test_the_question_before_the_bin_is_emptied(self):
        with mock.patch.object(recycle, "counted", return_value=(128, 5 << 20)) as counted:
            self.assertTrue(self.gate("Clear-RecycleBin -Force")[0])
            self.assertEqual(self.ask.call_args.args[2], "要运行：Clear-RecycleBin -Force。回收站里有 128 个，一共 5 MB，清空以后拿不回来。可以吗？")
            self.cfg.permissions["native_shell"] = "allow"  # as before: not asked about, so nothing is counted
            self.assertTrue(self.gate("Clear-RecycleBin -Force")[0])
            self.assertEqual((self.ask.call_count, counted.call_count), (1, 1))
            with mock.patch.object(self.jobs, "start"):
                self.sb.control_request(self.line.id, "run_in_background", {"command": f"Clear-RecycleBin -DriveLetter {NOT_THERE} -Force"})
            self.assertTrue(self.ask.call_args.args[2].endswith(f"输出记到日志。{NOT_THERE} 盘的回收站里有 128 个，一共 5 MB，清空以后拿不回来。可以吗？"), self.ask.call_args.args[2])
            self.sb.gate(self.line.id, "ok_use_command", "一串步骤里有 1 步要问你：想运行系统命令。可以吗？", "",
                         {"kind": "steps", "steps": [{"kind": "shell", "command": "echo 1"}, {"kind": "shell", "command": "Clear-RecycleBin"}]})
            self.assertTrue(self.ask.call_args.args[2].endswith("想运行系统命令。回收站里有 128 个，一共 5 MB，清空以后拿不回来。可以吗？"), self.ask.call_args.args[2])


@unittest.skipUnless(os.name == "nt" and NOT_THERE, "Windows paths, and a letter without a drive")
class EngineTests(test_delivery.Case):
    """The own engine (DeepSeek): what it is told, and what the user reads under the turn."""

    def run_it(self, command: str) -> tuple[dict, str, list]:
        with mock.patch.object(native_files, "run_command", side_effect=AssertionError("it ran")) as ran:
            note = self.noted("清一清", self.call("run_shell", command=command), "没有做。")
        return note, self.store.turns[-1]["tools"][-1]["output"], ran.call_args_list

    def test_a_no_to_emptying_the_bin(self):
        """The note says what you said no to, not what was in the bin; and when you say yes later it is not there any more, whatever is in it by then."""
        self.answered(False)
        command = f"Clear-RecycleBin -DriveLetter {NOT_THERE} -Force"
        with mock.patch.object(recycle, "counted", side_effect=[(128, 5 << 20), (129, 6 << 20), None]):
            note, _, ran = self.run_it(command)
            self.assertEqual((self.lines(note, "undone"), ran), ([f"你没同意：运行：{command}（清空回收站）"], []))
            self.answered(True)
            with mock.patch.object(native_files, "run_command", return_value=(0, "", "")):
                note = self.noted("好吧，清空", self.call("run_shell", command=command), "清空了。")
            self.assertEqual(self.lines(note, "undone"), [])
            self.answered(False)
            self.assertEqual(self.lines(self.run_it(command)[0], "undone"), [f"你没同意：运行：{command}（清空回收站）"])

    def test_it_does_not_run_and_the_note_says_so(self):
        self.sb.cfg.permissions["native_shell"] = "allow"
        note, output, ran = self.run_it(HARMLESS)
        self.assertEqual(ran, [])
        self.assertTrue(output.startswith(f"不做：这条命令会删掉整个 {NOT_THERE} 盘"), output)
        self.assertEqual(self.lines(note, "undone"), [f"没有做：删掉整个 {NOT_THERE} 盘"])  # once, and not as a command that went wrong

    def test_what_it_would_do_comes_before_other_reasons(self):
        """In a whole home there are voice-claude's own files too, and they used to be the reason that was given."""
        with mock.patch.object(native_files, "refuse_command", return_value="self_dev_start"):
            _, output, ran = self.run_it(HARMLESS)
        self.assertEqual((ran, output[:3]), ([], "不做："))

    def test_the_note_when_it_was_then_done_as_told(self):
        """What went wrong on the way and was made good is nothing for the user to read."""
        test_deletes.bin_in(self, self.tmp)
        (self.work / "a.tmp").write_text("x", "utf-8")
        whole, astray = f'Remove-Item "{self.work}\\*" -Recurse -Force', f"cd {NOT_THERE}:\\没有; Remove-Item *.tmp, * -Recurse -Force"
        with mock.patch.object(paths, "known_folders", return_value={"桌面": self.work}), mock.patch.object(native_files, "run_command", return_value=(0, "", "")) as ran:
            for first, then, left in ((whole, None, ["没有做：删掉整个桌面"]), (astray, None, ["没有做：删掉整个桌面"]), (whole, self.call("run_shell", command="mkdir 新"), ["没有做：删掉整个桌面"]),
                                      (astray, self.call("run_shell", command="mkdir 新"), []), (whole, self.call("delete_files", path=".", files="*.tmp"), [])):
                note = self.noted("清一清", self.call("run_shell", command=first), *filter(None, [then]), "好了。")
                self.assertEqual(self.lines(note, "undone"), left, (first, then))
        self.assertEqual([c.args[0] for c in ran.call_args_list], ["mkdir 新"] * 2)

    def test_a_no_of_the_service_is_no_step_that_was_done(self):
        session = self.sb.lines[self.line].session
        for said, ok in (("不做：这条命令会删掉整个 D 盘", False), ("先出方案：现在只能看", False), ("在后台跑了", True)):
            session.clients["voiceclaude"] = mock.Mock(call_tool=mock.Mock(return_value={"content": [{"type": "text", "text": said}]}))
            self.assertEqual(session._execute(mock.Mock(), "mcp__voiceclaude__run_in_background", {})[:2], (ok, said))

    def test_a_yes_from_a_gate_that_knows_nothing_of_it(self):
        self.sb.lines[self.line].session.toolbox.ask = lambda *a, **k: (True, "")
        for known in (risk.dangers(HARMLESS), []):  # (nor does risk.py know everything that wipes.py knows)
            with mock.patch.object(risk, "dangers", return_value=known):
                _, output, ran = self.run_it(HARMLESS)
            self.assertEqual((ran, output[:3]), ([], "不做："), known)


@unittest.skipUnless(os.name == "nt", "Windows paths")
class ClaudeCodeTests(unittest.TestCase):
    setUp, tearDown, decision = test_tool_gate.ToolGateTests.setUp, test_tool_gate.ToolGateTests.tearDown, test_tool_gate.ToolGateTests.decision

    def test_its_own_commands(self):
        gate = self.s.tool_gate = mock.Mock(return_value=(False, "x"))
        for tool, command in (("PowerShell", WIPE), ("Bash", "rm -rf /d/*"), ("Monitor", "rm -rf /d/*")):
            self.s._answer_control(test_tool_gate.hook(tool, {"command": command}, LOOK_ID))
            _, decision, why = self.decision()
            self.assertEqual((decision, why[:16]), ("deny", "不做：这条命令会删掉整个 D 盘"))
            self.assertEqual(gate.call_args.args, (tool, {"command": command, "cwd": self.s.cwd}, "tu1"))
        self.assertEqual(gate.call_count, 3)
        for tool, data in (("Bash", {"command": "rm -rf build"}), ("Bash", {}), ("Write", {"file_path": "a.md", "content": "rm -rf /d/*"}), ("Read", {"file_path": "a.md"})):
            self.s._answer_control(test_tool_gate.hook(tool, data, LOOK_ID))
            self.assertEqual(self.written[-1]["response"]["response"], {}, tool)  # no word on it: whatever decides otherwise does
        self.assertEqual(gate.call_count, 3)

    def test_the_bin_is_emptied_where_the_user_is_asked(self):  # Claude Code runs it without a word otherwise
        gate = self.s.tool_gate = mock.Mock(return_value=(False, "x"))
        for command in ("Clear-RecycleBin -Force", "Get-Date; Clear-RecycleBin -DriveLetter D -Confirm:$false", 'powershell -Command "Clear-RecycleBin -Force"', "rd /s /q C:\\$Recycle.Bin",
                        "Remove-Item 'D:\\$RECYCLE.BIN\\*' -Recurse -Force", 'cmd /c "rd /s /q D:\\$Recycle.Bin"'):
            self.s._answer_control(test_tool_gate.hook("PowerShell", {"command": command}, LOOK_ID))
            self.assertEqual(self.decision()[1:], ("deny", wipes.ASKS), command)
        for command in ('grep -rn "Clear-RecycleBin" .', "Get-Help Clear-RecycleBin", "Clear-RecycleBin -WhatIf", "Get-ChildItem C:\\$Recycle.Bin -Force", "echo Clear-RecycleBin",
                        "cat > notes.md <<'EOF'\nClear-RecycleBin -Force\nEOF"):
            self.s._answer_control(test_tool_gate.hook("Bash", {"command": command}, LOOK_ID))
            self.assertEqual(self.written[-1]["response"]["response"], {}, command)
        gate.assert_not_called()

    def test_it_is_refused_even_when_that_cannot_be_noted_down(self):
        """An answer that does not come would let Claude Code go on."""
        self.s.tool_gate = mock.Mock(side_effect=OSError("disk full"))
        with self.assertLogs("voiceclaude.claude", "ERROR"):
            self.s._answer_control(test_tool_gate.hook("Bash", {"command": "rm -rf /d/*"}, LOOK_ID))
        self.assertEqual(self.decision()[1], "deny")

    def test_where_it_runs_is_what_claude_code_says(self):
        ask = test_tool_gate.hook("Bash", {"command": "rm -rf *"}, LOOK_ID)
        ask["request"]["input"]["cwd"] = "D:\\"
        self.s._answer_control(ask)
        self.assertEqual(self.decision()[1], "deny")
        ask["request"]["input"]["cwd"] = "D:\\work"
        self.s._answer_control(ask)
        self.assertEqual(self.written[-1]["response"]["response"], {})


@unittest.skipUnless(os.name == "nt", "Windows paths")
class CodexTests(unittest.TestCase):
    setUp, tearDown = test_engine_codex.CodexSessionTests.setUp, test_engine_codex.CodexSessionTests.tearDown

    def test_the_gate_hears_where_it_runs(self):
        for said, where in (({"cwd": "D:\\"}, "D:\\"), ({}, self.s.cwd)):
            self.s._serve({"method": "item/commandExecution/requestApproval", "id": 1, "params": {"command": "rm -rf *", **said}}, object())
            self.assertEqual(self.facts[-1], {"kind": "shell", "command": "rm -rf *", "at": where})

    def test_a_line_that_comes_quoted_in_pieces(self):
        shell = "\"C:\\\\WINDOWS\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe\" -Command "
        for given, line, no in ((shell + "'Remove-Item \"$env:USERPROFILE'\"\\\\Desktop\\\\*\\\" -Recurse -Force\"", 'Remove-Item "$env:USERPROFILE\\Desktop\\*" -Recurse -Force', "删掉整个桌面"),
                                (shell + "'Get-Date'", "Get-Date", ""), ("bash -lc 'rm -rf \"$HOME\"/*'", 'rm -rf "$HOME"/*', "删掉整个用户文件夹（C:\\Users\\testuser）"), ("npm test", None, ""), ("bash -lc 'x", None, "")):
            self.s._serve({"method": "item/commandExecution/requestApproval", "id": 1, "params": {"command": given, "cwd": "D:\\work"}}, object())
            self.assertEqual(self.facts[-1].get("line"), line)
            with made_up():
                found = wipes.of_step("codex_shell", "", self.facts[-1])
            self.assertEqual(found.what if found else "", no, given)

    def test_the_step_says_why_it_was_not_done(self):
        """Codex says no more of it than that it was declined."""
        self.s.ask = lambda *a: (False, "不做：这条命令会删掉整个 D 盘")
        self.s.start()
        self.assertTrue(test_engine_codex.wait_for(self.s.ready.is_set))
        self.s.send("dir")
        self.assertTrue(test_engine_codex.wait_for(lambda: any(k == "done" for k, _ in self.events)))
        self.assertEqual([d["output"] for k, d in self.events if k == "tool_result"], ["不做：这条命令会删掉整个 D 盘"])


@unittest.skipUnless(os.name == "nt", "Windows paths")
class OkUseTests(unittest.TestCase):
    def test_what_it_types_and_starts_comes_to_the_gate(self):
        """Also what risk.py does not know: only a question can be refused."""
        window = {"window": "Windows PowerShell", "program": "powershell.exe"}
        with made_up(), mock.patch.object(risk, "shell_dangers", return_value=""), mock.patch.object(risk, "launch_dangers", return_value=""):
            for tool, args, asked in (("type_text", {"text": WIPE}, True), ("type_text", {"text": "Get-Date"}, False),
                                      ("launch", {"target": "wbadmin", "arguments": "delete catalog -quiet"}, True), ("launch", {"target": "notepad"}, False)):
                needs, action, _, facts = ok_use_mcp.classify_high_risk(tool, args, window_of=lambda a: window)[:4]
                self.assertEqual((needs, bool(needs and wipes.of_step(action, "", facts))), (asked, asked), (tool, args))


class SelfDevTests(unittest.TestCase):
    def test_it_may_not_change_this_by_itself(self):
        self.assertLessEqual({"voiceclaude/wipes.py", "tests/test_wipes.py", "tests/data/wipes.txt"}, set(self_dev.PROTECTED_PATHS))
        self.assertIn("tests.test_wipes", [m for group in self_dev.VERIFY_TEST_GROUPS for m in group])


class PageTests(unittest.TestCase):
    def test_the_page_knows_the_words(self):
        """A step that was not let through is 没有做 there, and not 没做成 in red."""
        page = (Path(wipes.__file__).parent / "workbench_ui" / "app.js").read_text("utf-8")
        held = next(x for x in page.splitlines() if "get held()" in x)
        self.assertIn(wipes.SAYS.rstrip("："), held)


if __name__ == "__main__":
    unittest.main()
