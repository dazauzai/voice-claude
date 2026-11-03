import threading
import unittest
from unittest import mock

from voiceclaude import daemon


class ForwardWaitTests(unittest.TestCase):
    """A request the window serves is waited for long enough: an update downloads and copies files, a check asks
    GitHub twice at most; the rest answer at once."""

    def test_how_long_the_window_is_waited_for(self):
        waits = []

        class Event:
            def wait(self, timeout=None):
                waits.append(timeout)
                return False

            def set(self):
                pass

        server = daemon.DaemonServer.__new__(daemon.DaemonServer)
        server.frontend = mock.Mock(send=lambda msg: True)
        server.lock, server.replies = threading.Lock(), {}
        with mock.patch.object(daemon.threading, "Event", Event):
            for path in ("set_voice", "check_update", "update"):
                self.assertEqual(server.forward(path, {}), {"ok": False, "message": "语音端没有响应"})
        self.assertEqual(waits, [daemon.FORWARD_TIMEOUT, 40.0, 240.0])


if __name__ == "__main__":
    unittest.main()
