"""The window's attachments row: what you drop or paste waits above the text box and leaves with the next turn, as
paths after the text; × removes one; 看我剪贴板 is a window action said back. The window is built hidden; no daemon,
clipboard, microphone or model is used."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from voiceclaude import app as appmod, attachments, config


class AttachmentRowTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(config, "save", lambda *a, **k: None),
                        mock.patch.object(appmod.audio, "tone", lambda *a, **k: None)]
        for p in self.patches:
            p.start()
        try:
            self.app = appmod.App(config.Config())
            self.app._build_window()
        except tk.TclError as e:  # no display
            self.skipTest(f"no display: {e}")
        self.app.root.withdraw()
        a = self.app
        a.ready = True
        a.client = mock.Mock(connected=True, active="p-1")
        a.client.say.return_value = {"ok": True, "turn": "t1"}
        a.client.phrase.return_value = {"ok": True, "spoken": ""}
        a.speaker, a.player, a.answer_endpointer = mock.Mock(), mock.Mock(), mock.Mock()
        a.endpointer = mock.Mock(active=False)
        a.ANSWER_GRACE = 0.0
        self.tmp = tempfile.TemporaryDirectory()
        self.files = []
        for name in ("a.png", "b.md"):
            p = Path(self.tmp.name) / name
            p.write_bytes(b"x")
            self.files.append(str(p))

    def tearDown(self):
        self.tmp.cleanup()
        for p in self.patches:
            p.stop()
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def pump(self):
        self.app._drain_ui()
        self.app.root.update()

    def wait_for(self, cond, secs=15.0):
        t = time.time()
        while time.time() - t < secs:
            if cond():
                return True
            time.sleep(0.01)
        return False

    def chips(self) -> list[str]:
        row = self.app._attach_row
        return [c.winfo_children()[0].cget("text") for c in row.winfo_children()]

    def type_and_enter(self, text):
        box = self.app.typebox
        box._hint(False)
        box.text.insert("1.0", text)
        box.typed_at = box.began_at = time.monotonic()
        return box._enter(SimpleNamespace(state=0))

    def test_dropped_files_wait_in_the_row_and_leave_with_the_next_turn(self):
        a = self.app
        a._on_drop(self.files + [self.tmp.name, self.files[0]])  # a folder and a repeat are not taken
        self.pump()
        self.assertEqual(a.attachments, self.files)
        self.assertEqual(self.chips(), ["a.png", "b.md"])
        self.assertTrue(a._attach_row.winfo_manager(), "the row shows while something waits")
        self.type_and_enter("看看这两个")
        self.assertTrue(self.wait_for(lambda: a.client.say.called))
        sent = a.client.say.call_args[0][1]
        self.assertEqual(sent, "看看这两个\n" + attachments.HEADER + "\n" + "\n".join(self.files))
        self.pump()
        self.assertEqual(a.attachments, [])
        self.assertFalse(a._attach_row.winfo_manager(), "the row goes once the files went out")
        shown = a.textbox.get("1.0", "end")
        self.assertIn("附件：a.png、b.md", shown)
        self.assertNotIn(self.tmp.name, shown, "the transcript shows names, not paths")

    def test_the_cross_removes_one(self):
        a = self.app
        a._attach(self.files)
        self.pump()
        a._remove_attachment(self.files[0])
        self.pump()
        self.assertEqual(a.attachments, [self.files[1]])
        self.assertEqual(self.chips(), ["b.md"])

    def test_paste_with_files_attaches_and_stops_the_default_paste(self):
        a = self.app
        with mock.patch.object(attachments, "read_clipboard", return_value=(self.files[:1], "")):
            self.assertEqual(a._on_paste(SimpleNamespace(widget=a.typebox.text)), "break")
        self.pump()
        self.assertEqual(a.attachments, self.files[:1])
        self.assertIn("附上了一张图：a.png", a.textbox.get("1.0", "end"))

    def test_paste_with_text_is_left_to_tk(self):
        a = self.app
        with mock.patch.object(attachments, "read_clipboard", return_value=([], "一段话")):
            self.assertIsNone(a._on_paste(SimpleNamespace(widget=a.typebox.text)))
        self.assertEqual(a.attachments, [])

    def test_the_spoken_phrase_is_a_window_action_said_back(self):
        a = self.app
        with mock.patch.object(attachments, "read_clipboard", return_value=(self.files, "")):
            self.type_and_enter("看我剪贴板")
            self.pump()
        self.assertEqual(a.attachments, self.files)
        a.speaker.say.assert_called_with("附上了1 张图和1 个文件")
        a.client.say.assert_not_called()
        a.client.phrase.assert_not_called()
        with mock.patch.object(attachments, "read_clipboard", return_value=([], "")):
            self.type_and_enter("看我剪贴板")
            self.pump()
        a.speaker.say.assert_called_with("剪贴板里没有文件或图片")

    def test_the_clipboard_request(self):
        a = self.app
        with mock.patch.object(attachments, "read_clipboard", return_value=(self.files, "")):
            r = a._req_clipboard({})
        self.assertTrue(r["ok"])
        self.assertIn("2 个文件", r["message"])
        self.assertIn(self.files[1], r["message"])
        self.assertIn("用 Read 读", r["message"])
        with mock.patch.object(attachments, "read_clipboard", return_value=([], "hello")):
            self.assertIn("剪贴板里是文字：\nhello", a._req_clipboard({})["message"])
        with mock.patch.object(attachments, "read_clipboard", return_value=([], "")):
            self.assertIn("空的", a._req_clipboard({})["message"])


if __name__ == "__main__":
    unittest.main()
