"""Quitting with the standby (守卫) running: asked once, or decided by what you chose to remember. No window."""
import os
import tempfile
import unittest

os.environ.setdefault("VOICECLAUDE_HOME", tempfile.mkdtemp())
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude.app import standby_choice  # noqa: E402


class StandbyChoiceTests(unittest.TestCase):
    def test_remembered_choices_do_not_ask(self):
        asked = []
        self.assertEqual(standby_choice("keep", lambda: asked.append(1)), ("keep", None))
        self.assertEqual(standby_choice("stop", lambda: asked.append(1)), ("stop", None))
        self.assertEqual(asked, [])

    def test_ask_without_remember(self):
        self.assertEqual(standby_choice("ask", lambda: ("stop", False)), ("stop", None))
        self.assertEqual(standby_choice("ask", lambda: ("keep", False)), ("keep", None))

    def test_ask_with_remember_returns_the_value_to_write(self):
        self.assertEqual(standby_choice("ask", lambda: ("stop", True)), ("stop", "stop"))
        self.assertEqual(standby_choice("ask", lambda: ("keep", True)), ("keep", "keep"))

    def test_closing_the_question_means_no_quit(self):
        self.assertEqual(standby_choice("ask", lambda: None), (None, None))

    def test_unknown_preference_asks(self):
        self.assertEqual(standby_choice("", lambda: ("keep", False)), ("keep", None))


if __name__ == "__main__":
    unittest.main()
