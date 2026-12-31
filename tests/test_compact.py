"""Tests for unified context occupancy tracking, four-engine compaction, ACP silent-wait heartbeat,
and stable sub-session parent grouping."""
from __future__ import annotations

import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import (
    access,
    claude,
    config,
    engine_antigravity as ag,
    engine_codex,
    engine_native,
    jobs,
    native_context as nc,
    paths,
    session_store,
    switchboard,
    workbench,
)
from voiceclaude.switchboard import Switchboard


class ContextHelpersTests(unittest.TestCase):
    def test_model_windows_and_dynamic_auto_limit(self):
        cfg = config.Config()
        self.assertEqual(nc.context_window("deepseek", "deepseek-chat", cfg), 128_000)
        self.assertEqual(nc.auto_compact_limit("deepseek", "deepseek-chat", cfg), 102_400)
        self.assertEqual(nc.context_window("kimi", "kimi-k2.5", cfg), 256_000)
        self.assertEqual(nc.auto_compact_limit("kimi", "kimi-k2.5", cfg), 200_000)
        self.assertEqual(nc.context_window("antigravity", "gemini-4-neon", cfg), 1_000_000)
        self.assertEqual(nc.context_window("claude", "opus[1m]", cfg), 1_000_000)
        cfg.providers = {"deepseek": {"context_window": 64_000}}
        self.assertEqual(nc.context_window("deepseek", "deepseek-chat", cfg), 64_000)
        self.assertEqual(nc.auto_compact_limit("deepseek", "deepseek-chat", cfg), 51_200)

    def test_context_payload_levels_and_formatting(self):
        self.assertEqual(nc.format_tokens(850), "850")
        self.assertEqual(nc.format_tokens(4200), "4.2K")
        self.assertEqual(nc.format_tokens(227564), "228K")
        self.assertEqual(nc.format_tokens(1_000_000), "1M")

        ok = nc.context_payload(50_000, 1_000_000, warn_at=180_000, auto_at=220_000, auto_on=True)
        self.assertEqual(ok["level"], "ok")
        warn = nc.context_payload(185_000, 1_000_000, warn_at=180_000, auto_at=220_000, auto_on=True)
        self.assertEqual(warn["level"], "warn")
        high = nc.context_payload(225_000, 1_000_000, warn_at=180_000, auto_at=220_000, auto_on=True)
        self.assertEqual(high["level"], "high")
        pct_high = nc.context_payload(110_000, 128_000)
        self.assertEqual(pct_high["level"], "high")

    def test_session_store_context_and_compactions_do_not_bump_updated_at(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            st = session_store.SessionStore("chat-ctx", Path(tmp) / "chat-ctx.json")
            st.begin_turn("你好")
            st.finish_turn(st.turns[-1]["id"], "你好！")
            before_ts = st.meta()["updated_at"]
            time.sleep(0.02)
            st.set_context({"used": 12000, "limit": 128000, "percent": 9.4, "level": "ok"})
            self.assertEqual(st.meta()["updated_at"], before_ts)
            self.assertEqual(st.context_info()["used"], 12000)
            st.set_auto_compact(False)
            self.assertIs(st.auto_compact, False)
            rec = st.record_compaction(100_000, 4_000, "关键摘要", mode="manual", engine="acp", focus="保留路径")
            self.assertEqual(len(st.turns), 1)
            self.assertEqual(len(st.compactions()), 1)
            self.assertEqual(rec["before"], 100_000)
            self.assertEqual(rec["after"], 4_000)
            self.assertEqual(st.context_info()["compacted"], 1)


class FourEngineSignalsTests(unittest.TestCase):
    def test_claude_session_reports_context_and_compact_boundary(self):
        events = []
        s = claude.ClaudeSession(config.Config(), "规则", lambda k, d: events.append((k, d)), model="opus")
        s._handle({"type": "assistant", "uuid": "u1", "message": {
            "usage": {"input_tokens": 500, "cache_read_input_tokens": 45000, "cache_creation_input_tokens": 1000, "output_tokens": 400},
            "content": [{"type": "text", "text": "ok"}],
        }})
        ctx_evs = [d for k, d in events if k == "context"]
        self.assertEqual(len(ctx_evs), 1)
        self.assertEqual(ctx_evs[0]["used"], 46900)
        self.assertEqual(ctx_evs[0]["limit"], 200_000)

        # Result with modelUsage.contextWindow updates window accurately
        s._handle({"type": "result", "usage": {"input_tokens": 500, "output_tokens": 400, "cache_read_input_tokens": 45000},
                   "modelUsage": {"claude-opus": {"inputTokens": 500, "outputTokens": 400, "cacheReadInputTokens": 45000,
                                                  "cacheCreationInputTokens": 1000, "contextWindow": 1_000_000, "costUSD": 0.01}},
                   "result": "ok"})
        ctx_evs = [d for k, d in events if k == "context"]
        self.assertEqual(ctx_evs[-1]["limit"], 1_000_000)

        # Compact boundary event
        s._handle({"type": "system", "subtype": "compact_boundary", "compact_metadata": {"pre_tokens": 180000, "trigger": "manual"}})
        cmp_evs = [d for k, d in events if k == "compacted"]
        self.assertEqual(len(cmp_evs), 1)
        self.assertEqual(cmp_evs[0]["before"], 180000)
        self.assertEqual(cmp_evs[0]["mode"], "manual")

    def test_codex_session_reports_token_usage_compaction_and_native_compact_rpc(self):
        events = []

        class FakeCodexTransport:
            def __init__(self, args, cwd, env):
                self.lines = queue.Queue()
                self.sent = []
                self.closed = False

            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    res = {}
                elif method in ("thread/start", "thread/resume"):
                    res = {"thread": {"id": "th-1"}}
                elif method == "thread/compact/start":
                    res = {"ok": True}
                    self.lines.put(json.dumps({"method": "turn/started", "params": {"turn": {"id": "c1"}}}))
                    self.lines.put(json.dumps({"method": "turn/completed", "params": {"turn": {"id": "c1", "status": "completed"}}}))
                else:
                    return
                self.lines.put(json.dumps({"id": m["id"], "result": res}))

            def readline(self):
                return self.lines.get()

            def poll(self):
                return 0 if self.closed else None

            def close(self):
                self.closed = True
                self.lines.put(None)

            kill = close

        s = engine_codex.CodexSession(config.Config(), "规则", lambda k, d: events.append((k, d)),
                                      exe="codex.exe", transport_factory=FakeCodexTransport)
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3))
        s._notification("thread/tokenUsage/updated", {
            "tokenUsage": {"modelContextWindow": 400_000, "last": {"inputTokens": 30_000, "cachedInputTokens": 20_000, "outputTokens": 1_000}}
        })
        ctx = [d for k, d in events if k == "context"][-1]
        self.assertEqual(ctx["used"], 51_000)
        self.assertEqual(ctx["limit"], 400_000)

        r = s.compact()
        self.assertTrue(r["ok"])
        self.assertTrue(any(m.get("method") == "thread/compact/start" for m in s.transport.sent))

        s._notification("thread/compacted", {"turnId": "c1"})
        self.assertFalse(any(k in ("done", "compacted") for k, d in events))
        s._notification("thread/compacted", {"turnId": "auto1"})
        s._notification("item/completed", {"turnId": "auto1", "item": {"type": "contextCompaction"}})
        self.assertEqual([d["before"] for k, d in events if k == "compacted"], [51_000])

    def test_codex_retry_progress_clears_and_html_stays_out_of_errors(self):
        events = []
        s = engine_codex.CodexSession(config.Config(), "", lambda k, d: events.append((k, d)))
        s.turn_active = True
        s._notification("error", {"willRetry": True, "error": {"message": "Reconnecting... 2/5"}})
        self.assertIn("2/5", events[-1][1]["label"])
        self.assertFalse(s.last_error)
        s._notification("item/agentMessage/delta", {"delta": "ok"})
        self.assertEqual(events[-2], ("writing", {"done": True}))
        error = {"message": "403 Forbidden: <html>private page</html>"}
        with self.assertLogs(engine_codex.log, "WARNING") as logs:
            s._notification("error", {"willRetry": False, "error": error})
        s._notification("turn/completed", {"turn": {"status": "failed", "error": error}})
        self.assertIn("403", events[-1][1]["message"])
        self.assertNotIn("private page", str(events) + str(logs.output))

    def test_codex_lost_compaction_cannot_block_a_reconnect(self):
        for how in ("timeout", "closed", "unsupported", "network"):
            with self.subTest(how=how):
                s = engine_codex.CodexSession(config.Config(), "", mock.Mock(), resume="saved")
                s.transport = mock.Mock()
                s.ready.set()
                def request(*args):
                    if how == "closed":
                        s.close()
                    if how == "unsupported":
                        raise s.RequestError("thread/compact/start", {"code": -32601})
                    if how == "network":
                        raise RuntimeError("routing failed")
                with mock.patch.object(engine_codex, "COMPACT_TIMEOUT", .05), mock.patch.object(s, "_request", request):
                    r = s.compact()
                self.assertFalse(r["ok"])
                self.assertEqual(bool(r.get("unsupported")), how == "unsupported")
                self.assertIsNone(s._compact)
                self.assertEqual(s.session_id, "saved")
                if how in ("timeout", "closed"):
                    self.assertIsNone(s.transport)
                s.close()

    def test_native_session_manual_compact_with_focus_and_dynamic_window(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            store = session_store.SessionStore("chat-nat", Path(tmp) / "chat-nat.json")
            events = []
            seen_prompts = []

            def fake_llm(url, key, payload, on_delta, stop):
                seen_prompts.append(payload["messages"])
                txt = "一、用户要求：保留脚本路径。\n二、已完成：验证完成。"
                on_delta(txt)
                return {"content": txt, "reasoning": "", "tool_calls": [],
                        "usage": {"input": 1000, "output": 120, "cache_read": 0, "cache_write": 0}, "finish": "stop"}

            cfg = config.Config()
            s = engine_native.NativeSession(cfg, "规则", lambda k, d: events.append((k, d)),
                                            cwd=tmp, line_id="chat-nat", provider="deepseek", model="deepseek-chat",
                                            store=store, llm_call=fake_llm)
            self.addCleanup(s.close)
            s.start()
            s.context.add("t1", {"role": "user", "content": "请处理 A 文件" * 300})
            s.context.add("t1", {"role": "assistant", "content": "已处理完毕" * 300})
            s.context.add("t2", {"role": "user", "content": "继续下一步"})
            s.context.add("t2", {"role": "assistant", "content": "好的"})
            res = s.compact(focus="保留 A 文件路径")
            self.assertTrue(res["ok"], res)
            self.assertIn("保留 A 文件路径", seen_prompts[-1][-1]["content"])
            self.assertTrue(any(k == "compacted" for k, _ in events))
            ctx = [d for k, d in events if k == "context"][-1]
            self.assertEqual(ctx["limit"], 128_000)
            self.assertEqual(ctx["auto_at"], 102_400)

    def test_agy_transcript_reader_silent_wait_heartbeat_and_summarize_capture(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            brain = Path(tmp)
            logf = brain / "conv-123" / ".system_generated" / "logs" / "transcript.jsonl"
            logf.parent.mkdir(parents=True)
            logf.write_text("\n".join([
                json.dumps({"type": "USER_INPUT", "content": "hi"}),
                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 2110, "cache_read_tokens": 225378, "output_tokens": 2904}),
                json.dumps({"type": "GENERIC", "content": "done"}),
            ]) + "\n", encoding="utf-8")
            self.assertEqual(ag.read_transcript_context("conv-123", brain_dir=brain), 2110 + 225378 + 2904)

        events = []
        done = threading.Event()

        def on_ev(k, d):
            events.append((k, d))
            if k == "done":
                done.set()

        class HeartbeatPeer:
            def __init__(self, args, cwd, env):
                self.lines = queue.Queue()
                self.sent = []
                self.prompt = threading.Event()
                self.pending = None
                self.closed = False

            def send(self, line):
                m = json.loads(line)
                self.sent.append(m)
                method = m.get("method")
                if method == "initialize":
                    res = {"protocolVersion": 1}
                elif method in ("session/new", "session/load"):
                    res = {"sessionId": "s-hb", "configOptions": [
                        {"id": "model", "currentValue": "gemini-4-neon", "options": [{"value": "gemini-4-neon"}]},
                        {"id": "thought_level", "currentValue": "high", "options": [{"value": "low"}, {"value": "high"}]},
                    ]}
                elif method == "session/prompt":
                    self.pending = m["id"]
                    self.prompt.set()
                    if "摘要" in json.dumps(m.get("params") or {}, ensure_ascii=False):
                        self.update("agent_message_chunk", content={"text": "一、已完成前两步\n二、下一步写第三步"})
                        self.lines.put(json.dumps({"id": m["id"], "result": {"stopReason": "end_turn"}}))
                    return
                elif method:
                    res = {}
                else:
                    return
                self.lines.put(json.dumps({"id": m["id"], "result": res}))

            def update(self, kind, **extra):
                self.lines.put(json.dumps({"method": "session/update", "params": {"sessionId": "s-hb", "update": {"sessionUpdate": kind, **extra}}}))

            def readline(self):
                return self.lines.get()

            def poll(self):
                return 0 if self.closed else None

            def close(self):
                self.closed = True
                self.lines.put(None)

            kill = close

        s = ag.AntigravitySession(config.Config(), "规则", on_ev, exe="agy.exe", transport_factory=HeartbeatPeer,
                                  line_id="chat-hb", model="gemini-4-neon")
        s.SILENT_WAIT_AFTER = 0.12
        s.SILENT_WAIT_EVERY = 0.10
        s.WATCHDOG_POLL = 0.03
        self.addCleanup(s.close)
        s.start()
        self.assertTrue(s.ready.wait(3))
        peer = s.transport

        # usage_update notification updates context immediately
        peer.update("usage_update", used=190_000, size=1_000_000)
        # Send prompt, emit text, then stay silent -> heartbeat fires, then clears on tool_call
        s.send("写脚本")
        self.assertTrue(peer.prompt.wait(3))
        peer.update("agent_message_chunk", content={"text": "开始写入第三步脚本。"})
        time.sleep(0.25)
        writing_on = [d for k, d in events if k == "writing" and not d.get("done")]
        self.assertTrue(writing_on, "expected silent-wait writing heartbeat")
        self.assertIn("已等待", writing_on[0].get("label", ""))
        peer.update("tool_call", toolCallId="tc1", title="write_file", rawInput={})
        peer.update("tool_call_update", toolCallId="tc1", status="completed")
        peer.lines.put(json.dumps({"id": peer.pending, "result": {"stopReason": "end_turn"}}))
        self.assertTrue(done.wait(3))
        self.assertTrue(any(k == "writing" and d.get("done") for k, d in events))

        # summarize_for_compact captures summary text without broadcasting to chat stream
        text_count_before = sum(1 for k, _ in events if k == "text")
        summary = s.summarize_for_compact("请输出交接摘要")
        self.assertIn("已完成前两步", summary)
        self.assertEqual(sum(1 for k, _ in events if k == "text"), text_count_before)


class SwitchboardCompactAndSubGroupingTests(unittest.TestCase):
    def _make_sb(self):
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
        cfg.auto_compact_acp = 200_000
        j = jobs.Jobs(tmp / "jobs", tmp / "jobs.json", lambda x: None, poll_seconds=0.5)
        self.addCleanup(j.close)
        j.load()
        emitted = []

        class StubAcpSession:
            def __init__(self, line, resume):
                self.line = line
                self.provider, self.model = "antigravity", "gemini-4-neon"
                line.engine = "acp"
                self.ready = threading.Event()
                self.ready.set()
                self.turn_active = False
                self.sent = []
                self.restarts = []

            def start(self):
                self.line.on_session("ready", {"session_id": f"sid-{self.line.id}"})

            def send(self, text, **kw):
                self.sent.append(text)

            def summarize_for_compact(self, prompt, timeout=90.0):
                return f"结构化摘要（含重点={('特殊关注' in prompt)}）"

            def interrupt(self): pass
            def close(self): pass
            def kill(self): pass

            def restart(self, model=None, provider=None, fresh=False):
                self.restarts.append({"model": model, "provider": provider, "fresh": fresh})

        sb = Switchboard(cfg, jobs=j, emit=lambda k, d: emitted.append((k, d)), forward=lambda p, d: {"ok": True},
                         session_factory=StubAcpSession, scan_projects=lambda: [],
                         detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
                         detect_provider=lambda pid, *a, **k: access.AccessStatus(
                             True, "agy_login", "ok", claude="agy.exe", provider=pid,
                             provider_name=access.provider_for(pid, cfg).name, model="gemini-4-neon"),
                         reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3)
        sb.start()
        return tmp, cfg, sb, emitted

    def test_codex_compact_holds_line_until_terminal_status_and_records_success_once(self):
        tmp, _, sb, emitted = self._make_sb()
        lid = sb.create_chat(title="compact", cwd=str(tmp), provider="openai")["line"]
        line = sb.lines[lid]
        line.engine = "codex"
        line.session = s = engine_codex.CodexSession(config.Config(), "", line.on_session, resume="saved")
        s.transport = mock.Mock()
        self.addCleanup(s.close)
        s.ready.set()
        for status in ("failed", "completed"):
            ack = threading.Event()
            result = {}
            def request(*args):
                s._notification("turn/started", {"turn": {"id": status}})
                ack.set()
            with mock.patch.object(s, "_request", request):
                worker = threading.Thread(target=lambda: result.update(sb.compact_chat(lid)), daemon=True)
                worker.start()
                self.assertTrue(ack.wait(2))
                s._notification("turn/completed", {"turn": {"id": "other", "status": "completed"}})
                self.assertTrue(line.compacting and line.keep_alive)
                self.assertFalse(sb.compact_chat(lid)["ok"])
                self.assertIn("整理", sb.rewind(lid)["message"])
                self.assertFalse(sb.say(lid, "do not submit")["ok"])
                self.assertFalse(line.nudge("record"))
                self.assertFalse(line.store.turns)
                s._notification("item/completed", {"turnId": status, "item": {"type": "contextCompaction"}})
                s._notification("thread/compacted", {"turnId": status})
                self.assertFalse(line.store.compactions())
                turn = {"id": status, "status": status}
                if status == "failed":
                    turn["error"] = {"message": "routing failed"}
                s._notification("turn/completed", {"turn": turn})
                worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertFalse(line.compacting)
            self.assertEqual(result["ok"], status == "completed")
            if status == "failed":
                self.assertEqual(result["message"], "routing failed")
                self.assertFalse(line.store.compactions())
        self.assertFalse(result["context"]["compacting"])
        self.assertEqual(len(line.store.compactions()), 1)
        self.assertEqual([d["mode"] for k, d in emitted if k == "compacted"], ["manual"])
        self.assertFalse(any(k == "done" for k, d in emitted))

    def test_acp_handoff_compact_auto_compact_toggle_and_mcp_deferred(self):
        tmp, _, sb, emitted = self._make_sb()
        lid = sb.create_chat(title="引物设计", cwd=str(tmp), provider="antigravity")["line"]
        line = sb.lines[lid]
        # Turn off auto_compact first to verify toggle and manual compact cleanly
        t_off = sb.set_auto_compact(lid, False)
        self.assertTrue(t_off["ok"])
        self.assertFalse(t_off["auto_on"])

        line.say("设计 OBP7 和 OBP10 引物")
        line.on_session("context", nc.context_payload(225_000, 1_000_000, warn_at=180_000, auto_at=200_000, auto_on=False, engine="acp"))
        line.on_session("done", {"status": "ok", "message": "第一步完成"})
        self.assertFalse(sb._should_auto_compact_acp(line))

        # Manual compact with focus runs Handoff Compact, resets fresh session, persists pending_note & compaction
        res = sb.compact_chat(lid, focus="特殊关注")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["before"], 225_000)
        self.assertLess(res["after"], 10_000)
        self.assertIn("结构化摘要（含重点=True）", line.pending_note)
        self.assertIn("设计 OBP7 和 OBP10 引物", line.pending_note)
        self.assertTrue(any(r["fresh"] for r in line.session.restarts))
        self.assertEqual(len(line.store.compactions()), 1)
        hist = sb.chat_history(lid)
        self.assertEqual(len(hist["compactions"]), 1)
        self.assertEqual(hist["context"]["compacted"], 1)

        # MCP compact_chat while busy defers to turn end
        line.say("帮我压缩一下")
        ctrl = sb.control_request(lid, "compact_chat", {"focus": "特殊关注"})
        self.assertTrue(ctrl["ok"])
        self.assertEqual(line.pending_compact, "特殊关注")
        line.on_session("done", {"status": "ok", "message": "好的，马上整理"})
        deadline = time.monotonic() + 3.0
        while len(line.store.compactions()) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(line.store.compactions()), 2)

        # Re-enable auto_compact: once >= 2 turns later and context crosses auto_at, done automatically triggers Handoff Compact
        self.assertTrue(sb.set_auto_compact(lid, True)["auto_on"])
        line.say("第三步")
        line.on_session("done", {"status": "ok", "message": "第三步完了"})
        line.say("第四步")
        line.on_session("context", nc.context_payload(230_000, 1_000_000, warn_at=180_000, auto_at=200_000, auto_on=True, engine="acp"))
        line.on_session("done", {"status": "ok", "message": "第四步完了"})
        deadline = time.monotonic() + 3.0
        while len(line.store.compactions()) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(line.store.compactions()), 3)
        self.assertEqual(line.store.compactions()[-1]["mode"], "auto")

    def test_sub_session_stable_background_ordering_and_chat_metadata(self):
        tmp, cfg, sb, _ = self._make_sb()
        cfg.max_lines = 10
        p1 = sb.create_chat(title="父对话A", cwd=str(tmp), provider="antigravity")["line"]
        p2 = sb.create_chat(title="父对话B", cwd=str(tmp), provider="antigravity")["line"]
        s1 = sb.spawn_sub_chat(p2, "任务B1", title="子B1")["line"]
        s2 = sb.spawn_sub_chat(p1, "任务A1", title="子A1")["line"]
        s3 = sb.spawn_sub_chat(p1, "任务A2", title="子A2")["line"]

        bg = sb.background_summary()
        parents = [s["parent_title"] for s in bg["subagents"]]
        # Grouped stably by parent title: 父对话A children together, then 父对话B child
        self.assertEqual(parents, ["父对话A", "父对话A", "父对话B"])
        chats = {c["line"]: c for c in sb.list_chats()["chats"]}
        self.assertEqual(chats[p1]["sub_chats"], 2)
        self.assertEqual(chats[p1]["subagents"], 2)
        self.assertEqual(chats[s2]["parent"], p1)
        self.assertGreater(chats[s2]["created_at"], 0)
        self.assertIn("limit", chats[p1]["context"])
        self.assertEqual(chats[p1]["context"]["limit"], 1_000_000)

    def test_workbench_slash_compact_intercept_and_routes(self):
        c = workbench.WorkbenchController(config.Config(), enable_voice=False)
        self.addCleanup(c.client.close)
        c.ready = True
        c.daemon_gone = ""
        c.client.active = "chat-1"
        called = []
        c.client.compact_chat = lambda line, focus="": (called.append((line, focus)) or {"ok": True, "message": "已整理"})
        r = c.send({"text": "/compact 保留报错路径", "line": "chat-1"})
        self.assertTrue(r["ok"])
        self.assertEqual(called, [("chat-1", "保留报错路径")])
        routes = c.routes()
        self.assertIn("POST /api/chats/compact", routes)
        self.assertIn("POST /api/chats/auto_compact", routes)


if __name__ == "__main__":
    unittest.main()
