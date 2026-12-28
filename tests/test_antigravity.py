"""An in-memory ACP peer. No browser, Google account, real files or quota."""
import json
import os
import queue
import threading
import unittest
from unittest import mock

from voiceclaude import access, config, depths, engine_antigravity as ag, jobs, native_api, paths, switchboard, workbench
from voiceclaude.switchboard import Answer, Switchboard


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

    def test_models_and_thought_level_switching(self):
        cfg = config.Config()
        p = access.provider_for("antigravity", cfg)
        self.assertIn("gemini-4-neon", p.models.values())
        self.assertIn("gemini-4-carbon", p.models.values())
        self.assertEqual(depths.levels("acp", "antigravity", "gemini-4-neon", cfg), ("low", "medium", "high", "xhigh"))
        self.assertEqual(depths.levels("acp", "antigravity", "gemini-4-carbon", cfg), ("low", "medium", "high"))
        self.assertEqual(depths.levels("acp", "antigravity", "gemini-pro-orchestrator", cfg), ())
        self.assertEqual(depths.levels("native", "gemini", "gemini-3.8-flash", cfg), ("off", "low", "medium", "high"))
        self.assertEqual(native_api.request_options("gemini", "gemini-3.8-flash", "medium", True), {"reasoning_effort": "medium"})
        self.assertEqual(native_api.request_options("gemini", "gemini-3.8-flash", "off", False), {"reasoning_effort": "none"})

        class ThoughtPeer(Peer):
            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    result = {"protocolVersion": 1}
                elif method in ("session/new", "session/load"):
                    result = {"sessionId": "s1", "configOptions": [
                        {"id": "model", "currentValue": "gemini-4-neon",
                         "options": [{"value": "gemini-4-neon", "name": "Gemini Neon"},
                                     {"value": "gemini-4-carbon", "name": "Gemini Carbon"}]},
                        {"id": "thought_level", "currentValue": "high",
                         "options": [{"value": k, "name": k} for k in ("low", "medium", "high", "xhigh")]},
                    ]}
                elif method == "session/prompt":
                    self.update("agent_thought_chunk", content={"text": "先想一下"})
                    self.update("agent_message_chunk", content={"text": "答好了"})
                    result = {"stopReason": "end_turn"}
                elif not method:
                    return
                else:
                    result = {}
                self.lines.put(json.dumps({"id": m["id"], "result": result}))

        s = ag.AntigravitySession(cfg, "规则", self.event, exe="agy.exe", transport_factory=ThoughtPeer,
                                  line_id="chat1", model="gemini-4-neon", effort="low")
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        peer = s.transport
        opts = [m["params"] for m in peer.sent if m.get("method") == "session/set_config_option"]
        self.assertEqual(opts, [{"sessionId": "s1", "configId": "thought_level", "value": "low"}])

        # Live effort update before next prompt without restarting
        s.effort = "xhigh"
        s.send("第二句")
        self.assertTrue(self.done.wait(3))
        opts = [m["params"] for m in peer.sent if m.get("method") == "session/set_config_option"]
        self.assertEqual(opts[-1], {"sessionId": "s1", "configId": "thought_level", "value": "xhigh"})
        self.assertTrue(any(k == "thought" and d.get("text") == "先想一下" for k, d in self.events))

    def test_gated_permissions_respect_bypass_transparent_and_mcp(self):
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp())
        for name in ("HOME_DIR", "MANAGER_DIR", "MANAGER_LOG_DIR", "SCRATCH_DIR", "JOBS_DIR", "LINES_DIR"):
            mock.patch.object(paths, name, tmp / name.lower()).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(paths, "LINES_FILE", tmp / "lines.json").start()
        mock.patch.object(paths, "USAGE_FILE", tmp / "usage.json").start()
        mock.patch.object(paths, "PROJECTS_FILE", tmp / "projects.toml").start()
        mock.patch.object(paths, "AUTH_FILE", tmp / "auth.json").start()
        mock.patch.object(switchboard, "config_save", lambda *a, **k: None).start()

        cfg = config.Config()
        j = jobs.Jobs(tmp / "jobs", tmp / "jobs.json", lambda x: None, poll_seconds=0.5)
        self.addCleanup(j.close)
        j.load()
        asked = []

        class StubSession:
            def __init__(self, line, resume):
                self.model, self.provider = "gemini-4-neon", "antigravity"
            def start(self): pass
            def send(self, text): pass
            def interrupt(self): pass
            def close(self): pass
            def kill(self): pass
            def restart(self, *a, **k): pass

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: None, forward=lambda p, d: {"ok": True},
                         session_factory=StubSession, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(True, "agy_login", "ok", claude="agy.exe", provider=pid),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        lid = sb.create_chat(title="测试", cwd=str(tmp), provider="antigravity")["line"]
        mock.patch.object(sb, "ask_frontend", lambda l, a, q, d="", **k: (asked.append((a, q)), Answer(False))[1]).start()

        s, peer = self.connect(gated=True, ask=lambda a, q, d, f=None: sb.gate(lid, a, q, d, f))
        s.turn_id, s.turn_active = object(), True

        def perm(tool_call):
            m = {"id": 99, "method": "session/request_permission", "params": {
                "sessionId": "s1", "toolCall": tool_call,
                "options": [{"kind": k, "optionId": k} for k in ("allow_once", "reject_once")]}}
            s._permission(m, peer, s.turn_id)
            return peer.sent[-1]["result"]["outcome"]["optionId"]

        # 1. Voice-claude's own MCP server is auto-allowed (gates itself)
        self.assertEqual(perm({"title": "call_mcp_tool", "rawInput": {"ServerName": "voiceclaude", "ToolName": "get_settings"}}), "allow_once")
        self.assertEqual(asked, [])

        # 2. Normal mode (neither bypass nor transparent): shell asks and respects denial
        self.assertEqual(perm({"kind": "execute", "title": "run_command", "rawInput": {"CommandLine": "dir"}}), "reject_once")
        self.assertEqual(len(asked), 1)

        # 3. Transparent mode: safe command and read pass without asking; rm -rf still asks
        cfg.transparent = True
        self.assertEqual(perm({"kind": "execute", "title": "run_command", "rawInput": {"CommandLine": "dir"}}), "allow_once")
        self.assertEqual(perm({"kind": "read", "title": "read_file", "rawInput": {"Path": str(tmp / "a.txt")}}), "allow_once")
        self.assertEqual(len(asked), 1)
        self.assertEqual(perm({"kind": "execute", "title": "run_command", "rawInput": {"CommandLine": "rm -rf build"}}), "reject_once")
        self.assertEqual(len(asked), 2)

        # 4. Bypass mode: safe shell, read, and file update pass; delete still asks; deny still blocks
        cfg.transparent = False
        sb.set_bypass(lid, True)
        self.assertEqual(perm({"kind": "execute", "title": "run_command", "rawInput": {"CommandLine": "python -V"}}), "allow_once")
        self.assertEqual(perm({"kind": "edit", "title": "edit_file", "rawInput": {"Path": str(tmp / "a.txt")}}), "allow_once")
        self.assertEqual(len(asked), 2)
        self.assertEqual(perm({"kind": "delete", "title": "delete_file", "rawInput": {"Path": str(tmp / "a.txt")}}), "reject_once")
        self.assertEqual(len(asked), 3)
        cfg.permissions["native_shell"] = "deny"
        self.assertEqual(perm({"kind": "execute", "title": "run_command", "rawInput": {"CommandLine": "python -V"}}), "reject_once")

        # 5. set_bypass MCP control_request asks to enable and disables immediately
        sb.set_bypass(lid, False)
        mock.patch.object(sb, "ask_frontend", lambda l, a, q, d="", **k: Answer(True)).start()
        r = sb.control_request(lid, "set_bypass", {"on": True})
        self.assertTrue(r["ok"])
        self.assertTrue(sb._bypass(lid))
        self.assertIn("Bypass 开着", sb.control_request(lid, "get_permissions", {})["message"])
        r2 = sb.control_request(lid, "set_bypass", {"on": False})
        self.assertTrue(r2["ok"])
        self.assertFalse(sb._bypass(lid))

    def test_workbench_suppresses_background_done_notice(self):
        c = workbench.WorkbenchController(config.Config(), enable_voice=False)
        self.addCleanup(c.client.close)
        seen = []
        c._note = lambda s: seen.append(s)
        c._on_daemon("notice", {"text": "别的对话问你：要不要继续？", "background_done": True})
        self.assertEqual(seen, [])
        c._on_daemon("notice", {"text": "普通提示"})
        self.assertEqual(seen, ["普通提示"])
