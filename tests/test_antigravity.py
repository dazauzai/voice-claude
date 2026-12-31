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

    def test_hot_model_switch_without_restarting_process(self):
        created = []

        class HotPeer(Peer):
            def __init__(self, args, cwd, env):
                super().__init__(args, cwd, env)
                created.append(self)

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
                elif method == "session/set_config_option":
                    if m["params"]["configId"] == "model" and m["params"]["value"] == "gemini-4-carbon":
                        result = {"configOptions": [
                            {"id": "model", "currentValue": "gemini-4-carbon", "options": [{"value": "gemini-4-carbon"}]},
                            {"id": "thought_level", "currentValue": "medium",
                             "options": [{"value": k, "name": k} for k in ("low", "medium", "high")]},
                        ]}
                    else:
                        result = {}
                elif not method:
                    return
                else:
                    result = {}
                self.lines.put(json.dumps({"id": m["id"], "result": result}))

        s = ag.AntigravitySession(config.Config(), "规则", self.event, exe="agy.exe", transport_factory=HotPeer,
                                  line_id="chat1", model="gemini-4-neon", effort="xhigh")
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        self.assertEqual(len(created), 1)
        peer = created[0]
        # Hot-switch to carbon: must reuse the exact same transport, update model and adapt xhigh -> high
        s.restart("gemini-4-carbon")
        self.assertEqual(len(created), 1)
        self.assertFalse(peer.closed)
        self.assertEqual(s.model, "gemini-4-carbon")
        self.assertEqual(s._applied_effort, "high")
        opts = [m["params"] for m in peer.sent if m.get("method") == "session/set_config_option"]
        self.assertEqual(opts[-2], {"sessionId": "s1", "configId": "model", "value": "gemini-4-carbon"})
        self.assertEqual(opts[-1], {"sessionId": "s1", "configId": "thought_level", "value": "high"})

    def test_atomic_provider_and_model_switch_during_record_nudge_and_no_double_start(self):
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
        started = []

        class TrackSession:
            def __init__(self, line, resume):
                self.line = line
                self.provider = line.provider
                self.model = line.store.meta()["model"] or access.provider_for(line.provider, cfg).model
                line.engine = "acp" if line.provider == "antigravity" else "native"
                self.sent = []
                self.ready = threading.Event()
                self.ready.set()
                started.append((line.provider, self.model))

            def start(self):
                self.line.on_session("ready", {"session_id": "s-" + self.provider})

            def send(self, text, **kw):
                self.sent.append(text)

            def interrupt(self): pass
            def close(self): pass
            def kill(self): pass

            def restart(self, model=None, provider=None, fresh=False):
                if provider:
                    self.provider = provider
                if model:
                    self.model = model

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: None, forward=lambda p, d: {"ok": True},
                         session_factory=TrackSession, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(
                             True, "agy_login" if pid == "antigravity" else f"{pid}_key", "ok",
                             claude="agy.exe" if pid == "antigravity" else "native",
                             provider=pid, provider_name=access.provider_for(pid, cfg).name,
                             model=access.provider_for(pid, cfg).model),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        lid = sb.create_chat(title="测试", cwd=str(tmp), provider="antigravity")["line"]
        line = sb.lines[lid]
        # Simulate 2 turns so switching triggers a quiet record nudge first (exact bug from screenshot!)
        line.turns_since_record = 2
        started.clear()
        r = sb.switch_provider("deepseek", lid, model="deepseek-v4-pro")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r.get("pending"))
        self.assertTrue(line.quiet)
        # Subsequent choose_model while pending_provider=deepseek must validate against deepseek, not antigravity
        self.assertTrue(sb.choose_model(lid, "deepseek-flash")["ok"])
        # Finish the quiet record nudge -> should launch deepseek ONCE directly with deepseek-flash
        line.on_session("done", {"status": "ok", "message": ""})
        self.assertEqual(line.provider, "deepseek")
        self.assertEqual(line.session.model, "deepseek-flash")
        self.assertEqual(started, [("deepseek", "deepseek-flash")])

        # select_chat with with_turns=False skips duplicate turn payload
        sel = sb.select_chat(lid, with_turns=False)
        self.assertTrue(sel["ok"])
        self.assertNotIn("turns", sel)

        # Line.nudge must not block if session.ready is not set
        line.turns_since_record, line.record_asked = 3, False
        line.session.ready.clear()
        self.assertFalse(line.nudge("记一条"))

    def test_acp_rewind_restarts_fresh_and_preserves_earlier_context(self):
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
        emitted, restarts = [], []

        class RewindSession:
            def __init__(self, line, resume):
                self.line = line
                self.provider, self.model = "antigravity", "gemini-4-neon"
                line.engine = "acp"
                self.sent = []
                self.session_id = "s-init"
                self.ready = threading.Event()
                self.ready.set()

            def start(self):
                self.line.on_session("ready", {"session_id": self.session_id})

            def send(self, text, **kw):
                self.sent.append(text)

            def interrupt(self): pass
            def close(self): pass
            def kill(self): pass

            def restart(self, model=None, provider=None, fresh=False):
                restarts.append(fresh)
                if fresh:
                    self.session_id = f"s-fresh-{len(restarts)}"
                    self.line.on_session("ready", {"session_id": self.session_id})

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: emitted.append((k, d)), forward=lambda p, d: {"ok": True},
                         session_factory=RewindSession, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(
                             True, "agy_login", "ok", claude="agy.exe", provider=pid,
                             provider_name=access.provider_for(pid, cfg).name, model="gemini-4-neon"),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        lid = sb.create_chat(title="", cwd=str(tmp), provider="antigravity")["line"]
        line = sb.lines[lid]

        def turn(user_text, reply_text):
            r = sb.say(lid, user_text)
            self.assertTrue(r["ok"], r)
            line.on_session("text", reply_text)
            line.on_session("done", {"status": "ok", "message": reply_text})
            return r["turn"]

        t1 = turn("第一句背景", "收到第一句")
        t2 = turn("第二句要撤回", "答第二句")
        turn("第三句一起撤", "答第三句")

        r = sb.rewind(lid, turn=t2)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["text"], "第二句要撤回")
        self.assertEqual([t["id"] for t in line.store.turns], [t1])
        self.assertEqual(restarts, [True])
        self.assertEqual(line.session_id, "s-fresh-1")
        self.assertIn("第一句背景", line.pending_note)
        self.assertNotIn("第二句要撤回", line.pending_note)
        self.assertTrue(any(k == "rewound" and d.get("turn") == t2 for k, d in emitted))

        # Next message hands off turn 1 context into the fresh ACP session
        turn("改过的第二句", "答改过的第二句")
        last_sent = line.session.sent[-1]
        self.assertIn("第一句背景", last_sent)
        self.assertIn("改过的第二句", last_sent)
        self.assertNotIn("第三句一起撤", last_sent)

        # Rewinding the very first turn leaves an empty store and no handoff note
        r0 = sb.rewind(lid, turn=t1)
        self.assertTrue(r0["ok"], r0)
        self.assertEqual(r0["text"], "第一句背景")
        self.assertEqual(line.store.turns, [])
        self.assertEqual(line.pending_note, "")
        self.assertEqual(restarts, [True, True])
        self.assertEqual(line.session_id, "s-fresh-2")

        # Direct rewind_to on AntigravitySession restarts cleanly with fresh=True
        s, _ = self.connect()
        with mock.patch.object(s, "restart") as mr:
            s.rewind_to()
        mr.assert_called_once_with(fresh=True)

    def test_cancel_pending_provider_clears_pending_model_and_codex_edit_bypass_and_refresh_cache(self):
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
        restarts = []

        class Stub:
            def __init__(self, line, resume):
                self.line, self.provider, self.model = line, line.provider, "gemini-4-neon"
                line.engine = "acp"
                self.ready = threading.Event()
                self.ready.set()
            def start(self): self.line.on_session("ready", {"session_id": "s1"})
            def send(self, text, **kw): pass
            def interrupt(self): pass
            def close(self): pass
            def kill(self): pass
            def restart(self, model=None, provider=None, fresh=False):
                restarts.append((model, provider, fresh))

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: None, forward=lambda p, d: {"ok": True},
                         session_factory=Stub, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(
                             True, "agy_login" if pid == "antigravity" else f"{pid}_key", "ok",
                             claude="agy.exe" if pid == "antigravity" else "native",
                             provider=pid, provider_name=access.provider_for(pid, cfg).name,
                             model=access.provider_for(pid, cfg).model),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        lid = sb.create_chat(title="测试", cwd=str(tmp), provider="antigravity")["line"]
        line = sb.lines[lid]

        # 1. Queue switch to deepseek/deepseek-flash during record nudge, then cancel back to antigravity
        line.turns_since_record = 2
        self.assertTrue(sb.switch_provider("deepseek", lid, model="deepseek-flash")["ok"])
        self.assertEqual((line.pending_provider, line.pending_model), ("deepseek", "deepseek-flash"))
        self.assertTrue(sb.switch_provider("antigravity", lid)["ok"])
        self.assertIsNone(line.pending_provider)
        self.assertIsNone(line.pending_model)
        line.on_session("done", {"status": "ok", "message": ""})
        self.assertEqual(restarts, [])

        # 2. Bypass allows codex_edit updates on existing files, but still blocks delete
        asked = []
        mock.patch.object(sb, "ask_frontend", lambda l, a, q, d="", **k: (asked.append(a), Answer(False))[1]).start()
        sb.set_bypass(lid, True)
        ok, _ = sb.gate(lid, "codex_edit", "改文件", "", {"kind": "file_change", "changes": [{"path": str(tmp / "a.txt"), "kind": "update"}]})
        self.assertTrue(ok)
        self.assertEqual(asked, [])
        ok_del, _ = sb.gate(lid, "codex_edit", "删文件", "", {"kind": "file_change", "changes": [{"path": str(tmp / "a.txt"), "kind": "delete"}]})
        self.assertFalse(ok_del)
        self.assertEqual(len(asked), 1)

        # 3. list_providers(force=True) invalidates cached status
        with mock.patch.object(access, "invalidate_status_caches") as inv:
            sb.list_providers(force=False)
            inv.assert_not_called()
            sb.list_providers(force=True)
            inv.assert_called_once()

    def test_godebug_env_defaults_and_preserves_overrides(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GODEBUG", None)
            env = ag.environment()
            self.assertIn("http2client=0", env["GODEBUG"])
            self.assertIn("tlsmlkem=0", env["GODEBUG"])
        with mock.patch.dict(os.environ, {"GODEBUG": "http2client=1,x509sha1=1"}, clear=False):
            env = ag.environment()
            self.assertIn("http2client=1", env["GODEBUG"])
            self.assertNotIn("http2client=0", env["GODEBUG"])
            self.assertIn("tlsmlkem=0", env["GODEBUG"])
            self.assertIn("x509sha1=1", env["GODEBUG"])

    def test_quiet_nudge_uses_low_effort_and_restores_xhigh(self):
        class QuietPeer(Peer):
            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    result = {"protocolVersion": 1}
                elif method in ("session/new", "session/load"):
                    result = {"sessionId": "s1", "configOptions": [
                        {"id": "model", "currentValue": "gemini-4-neon", "options": [{"value": "gemini-4-neon"}]},
                        {"id": "thought_level", "currentValue": "xhigh",
                         "options": [{"value": k, "name": k} for k in ("low", "medium", "high", "xhigh")]},
                    ]}
                elif method == "session/prompt":
                    self.update("agent_message_chunk", content={"text": "ok"})
                    result = {"stopReason": "end_turn"}
                elif not method:
                    return
                else:
                    result = {}
                self.lines.put(json.dumps({"id": m["id"], "result": result}))

        s = ag.AntigravitySession(config.Config(), "规则", self.event, exe="agy.exe", transport_factory=QuietPeer,
                                  line_id="chat1", model="gemini-4-neon", effort="xhigh")
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        peer = s.transport

        # Quiet nudge drops thought_level to low
        s.send("记一条", quiet=True)
        self.assertTrue(self.done.wait(3))
        self.done.clear()
        opts = [m["params"]["value"] for m in peer.sent if m.get("method") == "session/set_config_option"]
        self.assertEqual(opts, ["low"])

        # Subsequent normal turn restores xhigh
        s.send("正常问题")
        self.assertTrue(self.done.wait(3))
        opts = [m["params"]["value"] for m in peer.sent if m.get("method") == "session/set_config_option"]
        self.assertEqual(opts, ["low", "xhigh"])

    def test_retry_loop_breaker_aborts_repeated_toolless_restarts_and_resets_on_tool_call(self):
        class RetryPeer(Peer):
            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    result = {"protocolVersion": 1}
                elif method in ("session/new", "session/load"):
                    result = {"sessionId": "s1", "configOptions": [
                        {"id": "model", "currentValue": "gemini-4-neon", "options": [{"value": "gemini-4-neon"}]}]}
                elif method == "session/prompt":
                    self.pending = m["id"]
                    self.prompt.set()
                    return
                elif method == "session/cancel":
                    self.lines.put(json.dumps({"id": self.pending, "result": {"stopReason": "cancelled"}}))
                    return
                elif not method:
                    return
                else:
                    result = {}
                self.lines.put(json.dumps({"id": m["id"], "result": result}))

        s = ag.AntigravitySession(config.Config(), "规则", self.event, exe="agy.exe", transport_factory=RetryPeer,
                                  line_id="chat1", model="gemini-4-neon")
        s.WATCHDOG_POLL = 0.05
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        peer = s.transport

        s.send("设计引物")
        self.assertTrue(peer.prompt.wait(3))
        # Normal cycle with tool call must NOT trigger retry breaker
        peer.update("agent_thought_chunk", content={"text": "step 1 thought"})
        peer.update("agent_message_chunk", content={"text": "已完成第一步，接下来调用工具检查序列并继续处理。"})
        peer.update("tool_call", toolCallId="tc1", title="run_command", rawInput={})
        peer.update("tool_call_update", toolCallId="tc1", status="completed")
        # A first thought after a progress report is normal, even if a tool has not run.
        peer.update("agent_thought_chunk", content={"text": "attempt 1 thought"})
        step = "已完成第二步，接下来进入第三步执行大脚本生成。"
        peer.update("agent_message_chunk", content={"text": step})
        peer.update("agent_thought_chunk", content={"text": "next"})
        peer.update("agent_message_chunk", content={"text": step + "先核对输入。"})
        peer.update("agent_thought_chunk", content={"text": "next again"})
        peer.update("tool_call", toolCallId="tc2", title="check", rawInput={})
        peer.update("tool_call_update", toolCallId="tc2", status="completed")
        # Even identical reports separated by a tool are legitimate.
        peer.update("agent_message_chunk", content={"text": step + "先核对输入。"})
        peer.update("agent_thought_chunk", content={"text": "still working"})
        peer.update("agent_message_chunk", content={"text": step})
        peer.update("agent_message_chunk", content={"text": "先核对输入。"})
        peer.update("agent_thought_chunk", content={"text": "replay"})
        self.assertTrue(self.done.wait(3))
        self.assertIn("still working", [d["text"] for k, d in self.events if k == "thought"])
        done_ev = [d for k, d in self.events if k == "done"][-1]
        self.assertEqual(done_ev["status"], "error")
        self.assertIn("中断重试", done_ev["message"])
        self.assertTrue(any(m.get("method") == "session/cancel" for m in peer.sent))

    def test_stall_watchdog_respects_active_tools_and_aborts_silent_hang(self):
        class HangPeer(Peer):
            def __init__(self, args, cwd, env):
                super().__init__(args, cwd, env)
                self.killed = False

            def kill(self):
                self.killed = True
                self.close()

            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    result = {"protocolVersion": 1}
                elif method in ("session/new", "session/load"):
                    result = {"sessionId": "s1", "configOptions": [
                        {"id": "model", "currentValue": "gemini-4-neon", "options": [{"value": "gemini-4-neon"}]}]}
                elif method == "session/prompt":
                    self.pending = m["id"]
                    self.prompt.set()
                    return
                elif method == "session/cancel":
                    return  # simulate wedged worker ignoring cancel
                elif not method:
                    return
                else:
                    result = {}
                self.lines.put(json.dumps({"id": m["id"], "result": result}))

        s = ag.AntigravitySession(config.Config(), "规则", self.event, exe="agy.exe", transport_factory=HangPeer,
                                  line_id="chat1", model="gemini-4-neon")
        s.STALL_TIMEOUT = 0.25
        s.CANCEL_GRACE = 0.15
        s.WATCHDOG_POLL = 0.05
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3), s.last_error)
        peer = s.transport

        s.send("长任务")
        self.assertTrue(peer.prompt.wait(3))
        # While a tool is active, watchdog must NOT fire even past STALL_TIMEOUT
        peer.update("tool_call", toolCallId="t-long", title="run_command", rawInput={})
        self.assertFalse(self.done.wait(0.4))
        # Once tool completes and stream stays silent past STALL_TIMEOUT, watchdog aborts & force-kills wedged peer
        peer.update("tool_call_update", toolCallId="t-long", status="completed")
        self.assertTrue(self.done.wait(3))
        done_ev = [d for k, d in self.events if k == "done"][-1]
        self.assertEqual(done_ev["status"], "error")
        self.assertIn("无流式响应", done_ev["message"])
        self.assertTrue(peer.killed)
        self.assertTrue(any(k == "exit" for k, _ in self.events))

    def test_nudge_skipped_after_interrupted_or_error_and_user_say_interrupts_quiet_nudge(self):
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

        class NudgeStub:
            def __init__(self, line, resume):
                self.line, self.provider, self.model = line, "antigravity", "gemini-4-neon"
                line.engine = "acp"
                self.ready = threading.Event()
                self.ready.set()
                self.turn_active = False
                self.sent = []
                self.interrupted_calls = 0

            def start(self):
                self.line.on_session("ready", {"session_id": "s1"})

            def send(self, text, **kw):
                self.turn_active = True
                self.sent.append((text, bool(kw.get("quiet"))))

            def interrupt(self):
                self.interrupted_calls += 1
                self.turn_active = False
                self.line.on_session("done", {"status": "interrupted", "message": ""})

            def close(self): pass
            def kill(self): pass
            def restart(self, *a, **k): pass

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: None, forward=lambda p, d: {"ok": True},
                         session_factory=NudgeStub, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(
                             True, "agy_login", "ok", claude="agy.exe", provider=pid,
                             provider_name=access.provider_for(pid, cfg).name, model="gemini-4-neon"),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        lid = sb.create_chat(title="测试", cwd=str(tmp), provider="antigravity")["line"]
        line = sb.lines[lid]

        # Interrupted turn must NOT trigger quiet record nudge
        line.turns_since_record = 3
        line.on_session("done", {"status": "interrupted", "message": ""})
        self.assertFalse(sb._nudge_record(line))

        # Error turn must NOT trigger quiet record nudge
        line.on_session("done", {"status": "error", "message": "boom"})
        self.assertFalse(sb._nudge_record(line))

        # OK turn allows nudge (passes quiet=True); user say() immediately interrupts it instead of blocking
        line.on_session("done", {"status": "ok", "message": "done"})
        self.assertTrue(sb._nudge_record(line))
        self.assertTrue(line.quiet)
        self.assertEqual(line.session.sent[-1][1], True)
        r = sb.say(lid, "继续")
        self.assertTrue(r["ok"], r)
        self.assertGreaterEqual(line.session.interrupted_calls, 1)
        self.assertFalse(line.quiet)
        self.assertEqual(line.session.sent[-1], ("继续", False))
