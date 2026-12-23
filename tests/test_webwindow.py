"""The start of the web windows: what is missing for them, no search for a proxy, no variable left behind. pywebview
itself is never imported."""
import os
import unittest
from unittest import mock

from voiceclaude import webwindow


class Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, f):
        self.handlers.append(f)
        return self


class FakeWebview:
    """start() as pywebview's: it blocks until the window closes, and the page is loaded in between."""

    def __init__(self, window, fail=False):
        self.window, self.fail, self.seen = window, fail, []

    def start(self, **kw):
        self.kw = kw
        self.seen.append(os.environ.get(webwindow.ARGS_VAR))
        if self.fail:
            raise RuntimeError("no runtime")
        for f in self.window.events.loaded.handlers:
            f()
        self.seen.append(os.environ.get(webwindow.ARGS_VAR))


class MissingTests(unittest.TestCase):
    def test_what_is_missing_and_how_to_get_it(self):
        for runtime, package, said in ((False, True, webwindow.WEBVIEW2_SETUP), (True, False, "修复安装"), (True, True, "")):
            with mock.patch.object(webwindow, "_webview2_there", return_value=runtime), \
                    mock.patch.object(webwindow.importlib.util, "find_spec", return_value=package or None):
                why = webwindow.missing()
            self.assertEqual((bool(why), said in why), (bool(said), True), why)

    def test_the_runtime_is_looked_up_without_an_error(self):
        self.assertIn(webwindow._webview2_there(), (True, False))


class StartTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop(webwindow.ARGS_VAR, None)
        self.window = mock.Mock()
        self.window.events.loaded = Event()

    def test_the_browser_is_told_not_to_look_for_a_proxy_and_nothing_stays_behind(self):
        w = FakeWebview(self.window)
        webwindow.start(w, self.window, gui="edgechromium")
        self.assertEqual(w.seen, ["--no-proxy-server", None])  # gone as soon as the page is there
        self.assertEqual(w.kw, {"gui": "edgechromium"})

    def test_what_the_user_set_is_kept(self):
        os.environ[webwindow.ARGS_VAR] = "--disable-gpu"
        w = FakeWebview(self.window)
        webwindow.start(w, self.window)
        self.assertEqual(w.seen, ["--disable-gpu --no-proxy-server", "--disable-gpu"])

    def test_a_window_that_does_not_open_leaves_nothing_behind_either(self):
        with self.assertRaises(RuntimeError):
            webwindow.start(FakeWebview(self.window, fail=True), self.window)
        self.assertNotIn(webwindow.ARGS_VAR, os.environ)

    def test_the_first_colour_is_the_page_s(self):
        self.assertEqual((webwindow.background("light"), webwindow.background("dark")), (webwindow.LIGHT, webwindow.DARK))
        for dark, want in ((True, webwindow.DARK), (False, webwindow.LIGHT)):
            with mock.patch.object(webwindow, "windows_dark", return_value=dark):
                self.assertEqual(webwindow.background("auto"), want)
        css = (webwindow.__file__.replace("webwindow.py", "") + "workbench_ui/app.css")
        with open(css, encoding="utf-8") as f:
            page = f.read()
        self.assertIn(f"--bg: {webwindow.LIGHT};", page)
        self.assertIn(f"--bg: {webwindow.DARK};", page)


if __name__ == "__main__":
    unittest.main()
