"""The status overlay's text: one line each, cut with …, status and lines; the window keeps the last few lines for
it. No window is opened."""
import os
import tempfile
import unittest

os.environ.setdefault("VOICECLAUDE_HOME", tempfile.mkdtemp())
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import overlay  # noqa: E402


class OneLineTests(unittest.TestCase):
    def test_short_text_stays(self):
        self.assertEqual(overlay.one_line("在点「保存」"), "在点「保存」")

    def test_long_text_is_cut_with_an_ellipsis(self):
        out = overlay.one_line("一" * 80, 20)
        self.assertEqual(len(out), 20)
        self.assertTrue(out.endswith("…"))

    def test_newlines_become_spaces(self):
        self.assertEqual(overlay.one_line("第一行\n第二行"), "第一行 第二行")

    def test_the_end_of_what_you_say(self):
        self.assertEqual(overlay.last("帮我查一下"), "帮我查一下")
        self.assertEqual(overlay.last("一二三四五六", 4), "…四五六")


if __name__ == "__main__":
    unittest.main()
