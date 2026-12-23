"""Tests for the Modern Desktop Workbench (direct chat CRUD, HTTP/SSE auth, approvals, and state sync)."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from voiceclaude import config, session_store, switchboard, workbench
from voiceclaude.jobs import Jobs


class FakeSession:
    def __init__(self, line, resume=""):
        self.line = line
        self.model = "deepseek-flash"
        self.turn_active = False

    def start(self):
        self.line.on_session("ready", {"session_id": f"s-{self.line.id}"})

    def send(self, text):
        self.turn_active = True
        self.line.on_session("text", f"回复：{text}")
        self.turn_active = False
        self.line.on_session("done", {"status": "ok", "message": f"回复：{text}"})

    def interrupt(self):
        self.turn_active = False

    def close(self):
        pass

    def kill(self):
        pass

    def restart(self, model=None, provider=None, fresh=False):
        if model:
            self.model = model


class WorkbenchChatCrudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        mock.patch.object(session_store.paths, "HOME_DIR", self.tmp).start()
        self.cfg = config.Config()
        self.cfg.working_directory = str(self.tmp)
        self.cfg.provider = "deepseek"
        self.jobs = Jobs(self.tmp / "jobs", self.tmp / "jobs.json", lambda j: None)
        self.events = []
        self.sb = switchboard.Switchboard(
            self.cfg, jobs=self.jobs,
            emit=lambda k, d: self.events.append((k, d)),
            forward=lambda p, d: {"ok": True},
            session_factory=lambda ln, resume: FakeSession(ln, resume),
            scan_projects=lambda: [],
        )

    def tearDown(self):
        mock.patch.stopall()

    def test_create_list_select_rename_delete_chats(self):
        c1 = self.sb.create_chat(title="写论文", cwd=str(self.tmp), provider="deepseek")
        self.assertTrue(c1["ok"])
        lid1 = c1["line"]
        self.assertEqual(self.sb.active_id, lid1)

        # Sending a message persists into unified SessionStore
        self.sb.say(lid1, "帮我列个提纲")
        c2 = self.sb.create_chat(title="修 Bug", cwd=str(self.tmp), provider="deepseek")
        lid2 = c2["line"]
        self.assertEqual(self.sb.active_id, lid2)

        listed = self.sb.list_chats()
        ids = [c["line"] for c in listed["chats"]]
        self.assertIn(lid1, ids)
        self.assertIn(lid2, ids)

        # Select back to c1 -> returns full persisted turn history
        sel = self.sb.select_chat(lid1)
        self.assertTrue(sel["ok"])
        self.assertEqual(self.sb.active_id, lid1)
        self.assertEqual(len(sel["turns"]), 1)
        self.assertEqual(sel["turns"][0]["user"], "帮我列个提纲")
        self.assertIn("回复：帮我列个提纲", sel["turns"][0]["assistant"])

        # Rename & delete
        self.assertTrue(self.sb.rename_chat(lid1, "论文终稿")["ok"])
        self.assertEqual(self.sb.lines[lid1].name, "论文终稿")
        self.assertTrue(self.sb.delete_chat(lid1)["ok"])
        ids_after = [c["line"] for c in self.sb.list_chats()["chats"]]
        self.assertNotIn(lid1, ids_after)


class WorkbenchHttpTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config()
        self.fake_client = mock.Mock()
        self.fake_client.connected = True
        self.fake_client.info = {"control_port": 0}
        self.fake_client.list_chats.return_value = {"ok": True, "active": "chat-1", "chats": [{"line": "chat-1", "title": "测试", "provider": "deepseek", "active": True}]}
        self.fake_client.select_chat.return_value = {"ok": True, "line": "chat-1", "chat": {"line": "chat-1", "title": "测试"}, "turns": []}
        self.fake_client.create_chat.return_value = {"ok": True, "line": "chat-2", "chat": {"line": "chat-2", "title": "新对话"}, "turns": []}
        self.fake_client.list_providers.return_value = {"ok": True, "default": "deepseek", "providers": []}

        self.ctrl = workbench.WorkbenchController(self.cfg, client_factory=lambda cb: self.fake_client, enable_voice=False)
        self.ctrl.ready = True
        self.ctrl.active_line = "chat-1"
        self.srv = workbench.make_http_server(self.ctrl)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.ctrl._closing = True
        self.srv.shutdown()
        self.srv.server_close()

    def _req(self, path: str, body=None, token=None):
        tok = self.ctrl.token if token is None else token
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"X-VC-Token": tok}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers,
                                     method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode("utf-8")

    def test_auth_and_endpoints(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req("/api/state", token="wrong")
        self.assertEqual(ctx.exception.code, 403)

        code, html = self._req(f"/?token={self.ctrl.token}")
        self.assertEqual(code, 200)
        self.assertIn(self.ctrl.token, html)
        self.assertIn("新建对话", html)

        code, raw = self._req("/api/state")
        st = json.loads(raw)
        self.assertEqual((code, st["ok"], st["active"]), (200, True, "chat-1"))

        code, raw = self._req("/api/chats/new", {"title": "新任务"})
        self.assertEqual(json.loads(raw)["line"], "chat-2")
        self.assertEqual(self.ctrl.active_line, "chat-2")

        code, raw = self._req("/api/voice/tts", {})
        self.assertFalse(json.loads(raw)["tts"])


if __name__ == "__main__":
    unittest.main()
