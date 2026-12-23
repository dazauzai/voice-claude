"""The whiteboard window process: the page's URL from daemon.json, its command line, and that nothing real starts
under the test runner. pywebview is never imported here."""
import unittest
from unittest import mock

from voiceclaude import board_window, standby, webwindow


class BoardWindowTests(unittest.TestCase):
    def setUp(self):
        board_window._spawned.clear()  # one test's board must not count as coming up in the next
        p = mock.patch.object(webwindow, "missing", return_value="")
        self.missing = p.start()
        self.addCleanup(p.stop)

    def test_what_is_missing_for_it_is_told(self):
        self.missing.return_value = "电脑上没有 Edge WebView2"
        with mock.patch.object(standby, "_spawn") as spawn:
            for _ in range(2):  # the second one is not "still coming up"
                with self.assertRaisesRegex(RuntimeError, "没有 Edge WebView2"):
                    board_window.open_board("p-1", "论文")
        spawn.assert_not_called()

    def test_the_page_url_carries_the_project_and_the_token(self):
        url = board_window.page_url({"control_port": 50757, "board_token": "abc123"}, "p-4857fd7d", "日常")
        self.assertEqual(url, "http://127.0.0.1:50757/board/?project=p-4857fd7d&token=abc123&name=%E6%97%A5%E5%B8%B8")

    def test_the_window_is_its_own_process(self):
        cmd = board_window.command("p-1", "论文")
        self.assertEqual(cmd[1:], ["-X", "utf8", "-m", "voiceclaude.board_window", "--project", "p-1", "--name", "论文"])
        self.assertTrue(cmd[0].lower().endswith(("pythonw.exe", "python.exe")))

    def test_opening_spawns_that_command(self):
        with mock.patch.object(standby, "_spawn") as spawn:
            board_window.open_board("p-1", "论文")
        spawn.assert_called_once_with(board_window.command("p-1", "论文"))

    def test_a_board_already_open_comes_to_the_front_instead_of_a_second_window(self):
        with mock.patch.object(board_window, "bring_up", return_value=True) as up, mock.patch.object(standby, "_spawn") as spawn:
            board_window.open_board("p-1", "论文")
        up.assert_called_once_with("论文 白板 — voice-claude")
        spawn.assert_not_called()

    def test_the_window_title_is_what_the_desktop_tools_take_for_ours(self):
        from voiceclaude import desktop
        for name in ("论文", ""):
            self.assertRegex(board_window.title(name), desktop.VOICE_TITLE)

    def test_nothing_real_under_tests(self):
        with self.assertRaises(RuntimeError):
            board_window.main()
        with self.assertRaises(RuntimeError):
            board_window.open_board("p-1")  # _spawn refuses under the test runner


class CloseTests(unittest.TestCase):
    def test_board_titles_are_recognised(self):
        self.assertTrue(board_window.is_board_title(board_window.title("日常")))
        self.assertTrue(board_window.is_board_title(board_window.title()))
        self.assertFalse(board_window.is_board_title("voice-claude"))
        self.assertFalse(board_window.is_board_title("白板 — notepad"))

    def test_close_all_does_nothing_under_tests(self):
        self.assertEqual(board_window.close_all(), 0)


class OneBoardTests(unittest.TestCase):
    """One board per project: the phrase and the tool both go through open_board, which never starts a second
    process for a project whose board is open or still coming up."""

    def setUp(self):
        board_window._spawned.clear()
        self.spawned = []
        patches = [mock.patch.object(board_window, "bring_up", lambda t: False), mock.patch.object(webwindow, "missing", lambda: ""),
                   mock.patch.object(standby, "_spawn", lambda cmd: self.spawned.append(cmd))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_twice_in_a_row_starts_one_process(self):
        self.assertEqual(board_window.open_board("p-1", "日常"), board_window.OPENED)
        self.assertEqual(board_window.open_board("p-1", "日常"), board_window.COMING)
        self.assertEqual(board_window.open_board("p-1"), board_window.COMING)
        self.assertEqual(len(self.spawned), 1)

    def test_an_open_board_comes_to_the_front_and_nothing_starts(self):
        with mock.patch.object(board_window, "bring_up", lambda t: True):
            self.assertEqual(board_window.open_board("p-1", "日常"), board_window.FRONT)
        self.assertEqual(self.spawned, [])

    def test_another_project_gets_its_own(self):
        board_window.open_board("p-1", "日常")
        board_window.open_board("p-2", "论文")
        self.assertEqual(len(self.spawned), 2)

    def test_after_the_grace_a_vanished_board_is_started_again(self):
        board_window.open_board("p-1", "日常")
        board_window._spawned["p-1"] -= board_window.SPAWN_GRACE + 1
        self.assertEqual(board_window.open_board("p-1", "日常"), board_window.OPENED)
        self.assertEqual(len(self.spawned), 2)


if __name__ == "__main__":
    unittest.main()
