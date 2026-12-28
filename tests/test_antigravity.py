"""An in-memory ACP peer. No browser, Google account, real files or quota."""
import json
import os
import queue
import threading
import unittest
from unittest import mock

from voiceclaude import access, config, engine_antigravity as ag, switchboard


class Peer:
    def __init__(self, args, cwd, env):
        self.args, self.env = args, env
        self.sent, self.lines = [], queue.Queue()
        self.closed = False
        self.prompt = threading.Event()
        self.wait = False

    def readline(self):
        return self.lines.get()

    def poll(self):
        return 0 if self.closed else None

    def close(self):
        self.closed = True
        self.lines.put(None)

    def update(self, kind, **kw):
        self.lines.put(json.dumps({"method": "session/update", "params": {
            "sessionId": "s1", "update": {"sessionUpdate": kind, **kw}}}))

    def send(self, line):
        m = json.loads(line)
        self.sent.append(m)
        method = m.get("method")
        result = {}
        if method == "initialize":
            result = {"protocolVersion": 1}
        elif method in ("session/new", "session/load"):
            if method == "session/load":
                self.update("agent_message_chunk", content={"text": "重放"})
            result = {"sessionId": "s1", "configOptions": [{"id": "model", "currentValue": "other",
                      "options": [{"value": "other"}, {"value": "g-fast", "name": "Gemini Flash"}]}]}
        elif method == "session/prompt":
            self.prompt.set()
            if self.wait:
                self.pending = m["id"]
                return
            self.update("tool_call", toolCallId="t", title="查找", rawInput={})
            self.update("tool_call_update", toolCallId="t", status="completed")
            self.update("agent_message_chunk", content={"text": "收到"})
            result = {"stopReason": "end_turn"}
        elif method == "session/cancel":
            m["id"] = self.pending
            result = {"stopReason": "cancelled"}
        elif not method:
            return
        self.lines.put(json.dumps({"id": m["id"], "result": result}))


class ACPTests(unittest.TestCase):
    def setUp(self):
        self.events, self.done = [], threading.Event()

    def event(self, what, data):
        self.events.append((what, data))
        if what == "done":
            self.done.set()

    def connect(self, **kw):
        s = ag.AntigravitySession(config.Config(), "规则", self.event, exe="agy.exe", transport_factory=Peer,
                                  line_id="chat1", servers={"desk": {"command": "python", "args": ["a.py"]}}, **kw)
        self.addCleanup(s.close)
        s.port = 42
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        return s, s.transport

    def test_stream_and_account_model(self):
        with mock.patch.dict(os.environ, GEMINI_API_KEY="ignored", GOOGLE_API_KEY="ignored"):
            s, peer = self.connect()
        self.assertFalse({"GEMINI_API_KEY", "GOOGLE_API_KEY"} & set(peer.env))
        self.assertEqual(peer.args, ["agy.exe", "acp", "--process-per-session", "--sandbox"])
        self.assertEqual(s.model, "g-fast")
        s.send("你好")
        self.assertTrue(self.done.wait(3))
        self.assertEqual([k for k, v in self.events], ["ready", "tool", "tool_result", "text", "done"])
        self.assertEqual(self.events[-1][1]["message"], "收到")
        self.assertTrue(all(m["jsonrpc"] == "2.0" for m in peer.sent))
        rpc = {m["method"]: m["params"] for m in peer.sent}
        self.assertEqual(rpc["session/set_config_option"]["value"], "g-fast")
        self.assertEqual(rpc["session/set_mode"]["modeId"], "default")
        self.assertIn({"name": "VOICECLAUDE_LINE", "value": "chat1"}, rpc["session/new"]["mcpServers"][0]["env"])
        self.assertEqual([p["text"] for p in rpc["session/prompt"]["prompt"]], ["规则", "你好"])

    def test_load_cancel_and_ignore_replay(self):
        s, peer = self.connect(resume="s1", looks_only=lambda: True)
        peer.wait = True
        s.send("只看")
        self.assertTrue(peer.prompt.wait(3))
        s.interrupt()
        self.assertTrue(self.done.wait(3))
        self.assertEqual(peer.sent[1]["method"], "session/load")
        self.assertEqual(peer.sent[-3]["params"]["modeId"], "plan")
        self.assertEqual(self.events[-1][1]["status"], "interrupted")
        self.assertEqual([k for k, v in self.events], ["ready", "done"])

    def test_no_silent_approval_or_permission_carryover(self):
        ask = mock.Mock(return_value=True)
        s, peer = self.connect(ask=ask)
        s.turn_id, s.turn_active = object(), True
        m = {"id": 32, "method": "session/request_permission", "params": {"sessionId": "s1", "toolCall": {"title": "编辑"},
             "options": [{"kind": k, "optionId": k} for k in ("allow_always", "allow_once", "reject_once")]}}
        def answer():
            s._permission(m, peer, s.turn_id)
            return peer.sent[-1]["result"]["outcome"]
        self.assertEqual(answer()["optionId"], "allow_once")
        ask.return_value = False
        self.assertEqual(answer()["optionId"], "reject_once")
        ask.side_effect = lambda *_: setattr(s, "turn_id", object()) or True
        self.assertEqual(answer(), {"outcome": "cancelled"})
        s.looks_only = lambda: True
        self.assertEqual(answer(), {"outcome": "cancelled"})
        self.assertEqual(ask.call_count, 3)

    def test_login_only_and_no_other_model(self):
        self.assertEqual(switchboard.normalize_provider("Gemini 订阅"), "antigravity")
        self.assertFalse(access.set_provider_key("antigravity", "sk-" + "a"*32)[0])
        self.assertFalse(access.clear_provider_key("antigravity")[0])
        self.assertEqual(access.provider_for("antigravity").as_dict()["fields"], [])
        with mock.patch.object(ag, "login_status", return_value=("agy.exe", True, "ok")):
            self.assertEqual(access.detect_provider("antigravity").method, "agy_login")
        with self.assertRaises(RuntimeError):
            ag.gemini_model({"models": {"currentModelId": "other"}}, "")
