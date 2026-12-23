"""Attachments: files you drop, paste or take from the clipboard go to the line as paths with what you say; a
clipboard picture is written once to ~/.voice-claude/clips/. No real clipboard, window procedure or display is used
here; the window tests (test_ui_attachments) drive the row above the text box."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import attachments, paths, switchboard, text as textmod
from voiceclaude.app_requests import REQUEST_PATHS


class MessageTests(unittest.TestCase):
    def test_paths_follow_the_text_one_per_line(self):
        out = attachments.with_attachments("看看这张图", [r"C:\x\a.png", r"C:\x\b.md"])
        self.assertEqual(out, "看看这张图\n" + attachments.HEADER + "\nC:\\x\\a.png\nC:\\x\\b.md")
        self.assertEqual(attachments.split(out), ("看看这张图", ["C:\\x\\a.png", "C:\\x\\b.md"]))
        for old in attachments.OLD_HEADERS:  # what was said before the words changed
            self.assertEqual(attachments.split(f"看\n{old}\nC:\\a.png"), ("看", ["C:\\a.png"]))

    def test_nothing_attached_leaves_the_text_alone(self):
        self.assertEqual(attachments.with_attachments("你好", []), "你好")

    def test_the_transcript_line_names_files_only(self):
        self.assertEqual(attachments.describe([r"C:\long\path\a.png", r"D:\b.txt"]), "附件：a.png、b.txt")

    def test_what_is_said_back(self):
        self.assertEqual(attachments.spoken_summary([r"C:\a.png"]), "附上了一张图：a.png")
        self.assertEqual(attachments.spoken_summary([r"C:\a.txt"]), "附上了一个文件：a.txt")
        self.assertEqual(attachments.spoken_summary([r"C:\a.png", r"C:\b.jpg", r"C:\c.md"]), "附上了2 张图和1 个文件".replace("了2", "了2"))


class CleanTests(unittest.TestCase):
    def test_only_existing_files_deduplicated_no_folders(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.txt"
            f.write_text("x")
            got = attachments.clean([str(f), f'"{f}"', d, str(Path(d) / "missing.txt"), "   "])
            self.assertEqual(got, [str(f)])

    def test_at_most_max_files(self):
        with tempfile.TemporaryDirectory() as d:
            files = []
            for i in range(attachments.MAX_FILES + 3):
                p = Path(d) / f"{i}.txt"
                p.write_text("x")
                files.append(str(p))
            self.assertEqual(len(attachments.clean(files)), attachments.MAX_FILES)


class ClipboardTests(unittest.TestCase):
    def test_files_copied_in_explorer(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.pdf"
            f.write_bytes(b"%PDF")
            files, text = attachments.read_clipboard(grab=lambda: [str(f), str(Path(d) / "gone.pdf")])
        self.assertEqual((files, text), ([str(f)], ""))

    def test_a_picture_is_saved_once_under_clips(self):
        saved = []

        class Img:
            def save(self, target, fmt):
                saved.append((Path(target), fmt))
                Path(target).write_bytes(b"png")

        with tempfile.TemporaryDirectory() as home, mock.patch.object(paths, "CLIPS_DIR", Path(home) / "clips"):
            files, text = attachments.read_clipboard(grab=lambda: Img())
            self.assertEqual(text, "")
            self.assertEqual(len(files), 1)
            self.assertEqual(Path(files[0]).parent, Path(home) / "clips")
            self.assertTrue(Path(files[0]).name.startswith("clip-") and files[0].endswith(".png"))
            self.assertEqual(saved[0][1], "PNG")
            files2, _ = attachments.read_clipboard(grab=lambda: Img())
            self.assertNotEqual(files2, files, "a second paste in the same second gets its own file")

    def test_text_or_nothing(self):
        with mock.patch.object(attachments, "clipboard_text", return_value="一段话"):
            self.assertEqual(attachments.read_clipboard(grab=lambda: None), ([], "一段话"))
        with mock.patch.object(attachments, "clipboard_text", return_value=""):
            self.assertEqual(attachments.read_clipboard(grab=lambda: None), ([], ""))

    def test_a_clipboard_held_by_another_program(self):
        def grab():
            raise OSError("busy")
        with mock.patch.object(attachments, "clipboard_text", return_value=""):
            self.assertEqual(attachments.read_clipboard(grab=grab), ([], ""))


class InterfaceTests(unittest.TestCase):
    """The standardised interfaces: a spoken phrase, a tool, a request path the window answers."""

    def test_the_phrase(self):
        for t in ["看我剪贴板", "好，看看我的剪贴板", "把刚复制的发给它", "帮我把剪贴板发过去"]:
            self.assertEqual(textmod.fixed_phrase(t), "attach_clipboard", t)
        self.assertIsNone(textmod.fixed_phrase("剪贴板是什么"))

    def test_the_tool_is_answered_by_the_window(self):
        from voiceclaude import mcp_server
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(tools.get("clipboard"), [])
        self.assertIn("clipboard", switchboard.FRONTEND_PATHS)
        self.assertEqual(REQUEST_PATHS.get("clipboard"), "_req_clipboard")
        self.assertNotIn("attach_clipboard", switchboard.PHRASES, "the window handles the phrase itself")


if __name__ == "__main__":
    unittest.main()
