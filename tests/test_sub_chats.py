"""Sub-sessions (sub_chat_*) and live background/subagent tracking."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, jobs, paths, session_store, switchboard
from voiceclaude.switchboard import CLOSED, IDLE, WORKING, Switchboard


def until(pred, timeout=4.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return bool(pred())


class SubChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name in ("HOME_DIR", "MANAGER_DIR", "MANAGER_LOG_DIR", "SCRATCH_DIR", "JOBS_DIR", "LINES_DIR"):
            mock.patch.object(paths, name, self.tmp / name.lower()).start()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(paths, "LINES_FILE", self.tmp / "lines.json").start()
        mock.patch.object(paths, "USAGE_FILE", self.tmp / "usage.json").start()
        mock.patch.object(paths, "PROJECTS_FILE", self.tmp / "projects.toml").start()
        mock.patch.object(paths, "AUTH_FILE", self.tmp / "auth.json").start()
        mock.patch.object(switchboard, "config_save", lambda *a, **k: None).start()

        self.cfg = config.Config()
        self.cfg.max_lines = 6
        self.jobs = jobs.Jobs(self.tmp / "jobs", self.tmp / "jobs.json", lambda x: None, poll_seconds=0.5)
        self.addCleanup(self.jobs.close)
        self.jobs.load()
        self.events: list[tuple[str, dict]] = []
        self.sessions: dict[str, "FakeSession"] = {}

        class FakeSession:
            def __init__(self_s, line, resume):
                self_s.line = line
                self_s.provider = line.provider
                self_s.model = line.store.meta()["model"] or "gemini-4-neon"
                line.engine = "acp"
                self_s.sent: list[str] = []
                self_s.interrupted = 0
                self_s.closed = False
                self_s.ready = threading.Event()
                self_s.ready.set()
                self.sessions[line.id] = self_s

            def start(self_s):
                self_s.line.on_session("ready", {"session_id": f"s-{self_s.line.id}"})

            def send(self_s, text, **kw):
                self_s.sent.append(text)

            def interrupt(self_s):
                self_s.interrupted += 1

            def close(self_s):
                self_s.closed = True

            def kill(self_s):
                self_s.closed = True

            def restart(self_s, *a, **k):
                pass

        self.sb = Switchboard(
            self.cfg, jobs=self.jobs, emit=lambda k, d: self.events.append((k, d)),
            forward=lambda p, d: {"ok": True}, session_factory=FakeSession, scan_projects=lambda: [],
            detect_access=lambda cmd: access.AccessStatus(True, "subscription", "ok"),
            detect_provider=lambda pid, *a, **k: access.AccessStatus(
                True, "agy_login" if pid == "antigravity" else f"{pid}_key", "ok",
                claude="agy.exe" if pid == "antigravity" else "native",
                provider=pid, provider_name=access.provider_for(pid, self.cfg).name,
                model=access.provider_for(pid, self.cfg).model),
            reach=lambda *a, **k: (True, ""), ask_timeout=0.3, patience=0.3,
        )
        self.sb.start()
        self.parent = self.sb.create_chat(title="主对话", cwd=str(self.tmp), provider="antigravity")["line"]
        self.other = self.sb.create_chat(title="无关对话", cwd=str(self.tmp), provider="antigravity")["line"]
        self.sb.select_chat(self.parent)

    def test_spawn_sub_chats_background_summary_wait_send_stop_and_guards(self):
        # 1. Spawn two parallel sub-sessions without stealing foreground
        r1 = self.sb.control_request(self.parent, "sub_chat_start", {"task": "调研方案 A", "title": "调研A"})
        r2 = self.sb.control_request(self.parent, "sub_chat_start", {"task": "写测试 B", "title": "测试B"})
        self.assertTrue(r1["ok"], r1)
        self.assertTrue(r2["ok"], r2)
        s1, s2 = r1["line"], r2["line"]
        self.assertEqual(self.sb.active_id, self.parent)
        self.assertTrue(until(lambda: self.sessions[s1].sent and self.sessions[s2].sent))
        self.assertEqual(self.sessions[s1].sent[0], "调研方案 A")
        self.assertEqual(self.sessions[s2].sent[0], "写测试 B")

        # 2. Live tool & engine-native subagent tracking shows up in background_summary()
        self.sb.lines[s1].on_session("tool", {"id": "t1", "name": "run_command", "input": {"command": "pytest tests/"}})
        self.sb.lines[self.parent].on_session("tool", {"id": "nat-1", "name": "invoke_subagent", "input": {"Role": "代码审查员"}})
        bg = self.sb.background_summary()
        self.assertEqual(bg["total_subagents"], 3)
        self.assertEqual(bg["active_subagents"], 3)
        by_id = {x["id"]: x for x in bg["subagents"]}
        self.assertEqual(by_id[s1]["kind"], "sub_chat")
        self.assertIn("pytest", by_id[s1]["activity"])
        self.assertEqual(by_id["nat-1"]["kind"], "native")
        self.assertIn("代码审查员", by_id["nat-1"]["title"])

        # Completing the native subagent removes it from active subagents
        self.sb.lines[self.parent].on_session("tool_result", {"id": "nat-1", "ok": True, "output": "done"})
        self.assertEqual(self.sb.background_summary()["total_subagents"], 2)

        # 3. Sub-session cannot recursively spawn grandchildren
        nested = self.sb.control_request(s1, "sub_chat_start", {"task": "套娃任务"})
        self.assertFalse(nested["ok"])
        self.assertIn("子会话不能再继续开子会话", nested["message"])

        # 4. Ownership isolation: unrelated chat cannot inspect/send/stop s1
        self.assertFalse(self.sb.control_request(self.other, "sub_chat_status", {"id": s1})["ok"])
        self.assertFalse(self.sb.control_request(self.other, "sub_chat_send", {"id": s1, "message": "hi"})["ok"])
        self.assertFalse(self.sb.control_request(self.other, "sub_chat_stop", {"id": s1})["ok"])

        # 5. Finish s1 in background while parent waits via sub_chat_status(wait_seconds=2)
        def finish_s1():
            time.sleep(0.15)
            ln = self.sb.lines[s1]
            ln.on_session("text", "方案 A 可行，耗时 3ms。")
            ln.on_session("done", {"status": "ok", "message": "方案 A 可行，耗时 3ms。"})

        threading.Thread(target=finish_s1, daemon=True).start()
        st = self.sb.control_request(self.parent, "sub_chat_status", {"id": s1, "wait_seconds": 3})
        self.assertTrue(st["ok"], st)
        self.assertFalse(st["busy"])
        self.assertIn("方案 A 可行", st["reply"])
        # The idle parent is auto-woken with the child's completion (auto_wake defaults to True)
        self.assertTrue(until(lambda: self.sb.lines[self.parent].auto_wake_streak >= 1))
        self.assertTrue(until(lambda: any("调研A" in m for m in self.sessions[self.parent].sent)))

        # 6. MAX_SUB_CHATS cap (3)
        r3 = self.sb.control_request(self.parent, "sub_chat_start", {"task": "第三路", "title": "三号"})
        self.assertTrue(r3["ok"], r3)
        r4 = self.sb.control_request(self.parent, "sub_chat_start", {"task": "第四路", "title": "四号"})
        self.assertFalse(r4["ok"])
        self.assertIn("最多同时开 3 个", r4["message"])

        # 7. Stop & close s1 releases process, frees a slot, and keeps history on disk
        stop_r = self.sb.control_request(self.parent, "sub_chat_stop", {"id": s1, "close": True})
        self.assertTrue(stop_r["ok"], stop_r)
        self.assertNotIn(s1, self.sb.lines)
        self.assertTrue(self.sessions[s1].closed)
        self.assertTrue(session_store.session_file(s1).exists())
        # Can still read closed sub-session status and reopen it via sub_chat_send
        st_closed = self.sb.control_request(self.parent, "sub_chat_status", {"id": s1})
        self.assertEqual(st_closed["state"], CLOSED)
        self.assertIn("方案 A 可行", st_closed["reply"])
        re_send = self.sb.control_request(self.parent, "sub_chat_send", {"id": s1, "message": "补个细节"})
        self.assertTrue(re_send["ok"], re_send)
        self.assertTrue(until(lambda: self.sessions[s1].sent and self.sessions[s1].sent[-1].endswith("补个细节")))
        self.assertIn("方案 A 可行", self.sessions[s1].sent[-1])

        # 8. List all sub-sessions
        listing = self.sb.control_request(self.parent, "sub_chat_status", {})
        self.assertTrue(listing["ok"])
        self.assertEqual(len(listing["sub_chats"]), 3)

        # 9. Sending to an already-busy sub-session queues it instead of colliding
        busy_send = self.sb.control_request(self.parent, "sub_chat_send", {"id": s2, "message": "插队消息"})
        self.assertTrue(busy_send["ok"], busy_send)
        self.assertTrue(busy_send.get("queued"))
        self.assertIn("排入队列", busy_send["message"])
        self.assertEqual(self.sb.lines[s2].sub_queue, ["插队消息"])

        # 10. Deleting a sub-session emits a fresh background event without it
        self.events.clear()
        self.sb.control_request(self.parent, "sub_chat_stop", {"id": s2, "close": False})
        self.sb.lines[s2].on_session("done", {"status": "interrupted", "message": ""})
        del_r = self.sb.delete_chat(s2)
        self.assertTrue(del_r["ok"], del_r)
        bg_events = [d for k, d in self.events if k == "background"]
        self.assertTrue(bg_events)
        self.assertNotIn(s2, [x["id"] for x in bg_events[-1]["subagents"]])

    def test_spawn_from_background_parent_never_evicts_active_foreground(self):
        self.sb.max_lines = 2
        self.sb.select_chat(self.other)  # foreground is self.other; self.parent is in background
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "后台任务", "title": "后台子任务"})
        self.assertTrue(r["ok"], r)
        self.assertIn(self.other, self.sb.lines)
        self.assertEqual(self.sb.active_id, self.other)

    def test_fork_chat_clones_turns_and_keeps_original(self):
        t = self.sb.lines[self.parent].store.begin_turn("第一句")
        self.sb.lines[self.parent].store.record_tool_call(t["id"], name="web_search", arguments={}, output="结果")
        r = self.sb.control_request(self.parent, "fork_chat", {"title": "探索分支"})
        self.assertTrue(r["ok"], r)
        fid = r["line"]
        self.assertNotEqual(fid, self.parent)
        self.assertTrue(session_store.session_file(fid).exists())
        fork_store = session_store.SessionStore(fid)
        self.assertEqual(fork_store.meta().get("forked_from"), self.parent)
        self.assertEqual(len(fork_store.turns), 1)
        self.assertIn("第一句", fork_store.turns[0]["user"])
        # the original conversation is untouched
        self.assertEqual(len(self.sb.lines[self.parent].store.turns), 1)
        # a fork is a normal conversation, not a sub-session
        self.assertEqual(self.sb.lines[fid].parent, "")
        self.assertEqual(self.sb.active_id, fid)  # activate=True switched to it

    def test_sub_chat_report_parent_context_and_unread(self):
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "调研", "title": "调研子"})
        self.assertTrue(r["ok"], r)
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent))
        # a sub-session can read its parent's context (title/cwd)
        pc = self.sb.control_request(sid, "parent_context", {})
        self.assertTrue(pc["ok"], pc)
        self.assertEqual(pc["cwd"], str(self.tmp))
        self.assertIn("主对话", pc["title"])
        # a normal chat cannot read a parent's context
        self.assertFalse(self.sb.control_request(self.parent, "parent_context", {})["ok"])
        # progress report (no reply) lands in the parent's inbox and shows as unread
        rep = self.sb.control_request(sid, "sub_chat_report", {"message": "已完成一半"})
        self.assertTrue(rep["ok"], rep)
        inbox = self.sb.lines[self.parent].sub_inbox
        self.assertTrue(any(m["from"] == sid and "已完成一半" in m["text"] for m in inbox))
        st = self.sb.control_request(self.parent, "sub_chat_status", {"id": sid})
        self.assertEqual(len(st.get("unread", [])), 1)
        # finishing the child auto-wakes the idle parent (auto_wake defaults to True)
        ln = self.sb.lines[sid]
        ln.on_session("text", "调研完成")
        ln.on_session("done", {"status": "ok", "message": "调研完成"})
        self.assertTrue(until(lambda: self.sb.lines[self.parent].auto_wake_streak >= 1))
        self.assertTrue(until(lambda: any("调研子" in m for m in self.sessions[self.parent].sent)))

    def test_sub_chat_report_need_reply_inline_wait(self):
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "调研", "title": "求助子"})
        self.assertTrue(r["ok"], r)
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent))
        result = {}

        def report():
            result["r"] = self.sb.control_request(sid, "sub_chat_report",
                                                  {"message": "需要决策", "need_reply": True, "wait_seconds": 5})

        threading.Thread(target=report, daemon=True).start()
        # the child enters its inline wait slot, and the parent is woken
        self.assertTrue(until(lambda: self.sb.lines[sid].parent_wait is not None))
        self.assertTrue(until(lambda: self.sb.lines[self.parent].auto_wake_streak >= 1))
        # the parent replies via sub_chat_send, delivered straight to the waiting child
        send = self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "按方案 A 做"})
        self.assertTrue(send["ok"], send)
        self.assertTrue(until(lambda: "r" in result))
        self.assertTrue(result["r"]["ok"], result["r"])
        self.assertIn("按方案 A 做", result["r"].get("reply", ""))

    def test_sub_queue_executes_multiple_followups_fifo_and_interrupt(self):
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "第一步", "title": "队列子", "auto_wake": False})
        self.assertTrue(r["ok"], r)
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent == ["第一步"]))
        # Queue two follow-ups while busy
        q1 = self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "补充1"})
        q2 = self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "补充2"})
        self.assertTrue(q1["ok"] and q1.get("queued"))
        self.assertTrue(q2["ok"] and q2.get("queued"))
        self.assertEqual(self.sb.lines[sid].sub_queue, ["补充1", "补充2"])
        # Finish turn 1: "补充1" must dispatch promptly (< 2s, no 10s in_turn stall) and keep "补充2" queued
        t0 = time.monotonic()
        self.sb.lines[sid].on_session("done", {"status": "ok", "message": "第一步完成"})
        self.assertTrue(until(lambda: len(self.sessions[sid].sent) == 2, timeout=2.0))
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(self.sessions[sid].sent[1], "补充1")
        self.assertEqual(self.sb.lines[sid].sub_queue, ["补充2"])
        # Finish turn 2: "补充2" dispatches next
        self.sb.lines[sid].on_session("done", {"status": "ok", "message": "补充1完成"})
        self.assertTrue(until(lambda: len(self.sessions[sid].sent) == 3, timeout=2.0))
        self.assertEqual(self.sessions[sid].sent[2], "补充2")
        # While turn 3 is busy, queue a stale item then interrupt with a new directive
        self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "过时排队"})
        intr = self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "立刻改方向", "interrupt": True})
        self.assertTrue(intr["ok"] and intr.get("queued"))
        self.assertGreaterEqual(self.sessions[sid].interrupted, 1)
        self.assertEqual(self.sb.lines[sid].sub_queue, ["立刻改方向"])
        self.sb.lines[sid].on_session("done", {"status": "interrupted", "message": ""})
        self.assertTrue(until(lambda: len(self.sessions[sid].sent) == 4, timeout=2.0))
        self.assertEqual(self.sessions[sid].sent[3], "立刻改方向")

    def test_sub_chat_status_renders_unread_marks_read_and_breaks_wait_on_need_reply(self):
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "调研", "title": "汇报子", "auto_wake": False})
        self.assertTrue(r["ok"], r)
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent))
        # Non-blocking progress report must appear in message text and be marked read once inspected
        self.assertTrue(self.sb.control_request(sid, "sub_chat_report", {"message": "进度已达50%，发现异常点X"})["ok"])
        st1 = self.sb.control_request(self.parent, "sub_chat_status", {"id": sid})
        self.assertEqual(len(st1["unread"]), 1)
        self.assertIn("进度已达50%，发现异常点X", st1["message"])
        st2 = self.sb.control_request(self.parent, "sub_chat_status", {"id": sid})
        self.assertEqual(len(st2["unread"]), 0)
        # Blocking wait in sub_chat_status must return immediately when child asks for reply (no deadlock)
        wait_res = {}
        report_res = {}
        t0 = time.monotonic()
        threading.Thread(target=lambda: wait_res.setdefault("r", self.sb.control_request(
            self.parent, "sub_chat_status", {"id": sid, "wait_seconds": 10})), daemon=True).start()
        time.sleep(0.15)
        threading.Thread(target=lambda: report_res.setdefault("r", self.sb.control_request(
            sid, "sub_chat_report", {"message": "选方案A还是B？", "need_reply": True, "wait_seconds": 5})), daemon=True).start()
        self.assertTrue(until(lambda: "r" in wait_res, timeout=2.5))
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertTrue(wait_res["r"]["waiting_parent"])
        self.assertIn("选方案A还是B？", wait_res["r"]["message"])
        # Reply unblocks child
        self.assertTrue(self.sb.control_request(self.parent, "sub_chat_send", {"id": sid, "message": "选方案B"})["ok"])
        self.assertTrue(until(lambda: "r" in report_res, timeout=2.0))
        self.assertEqual(report_res["r"]["reply"], "选方案B")

    def test_busy_parent_flushes_wake_on_done_and_respects_interrupt_and_loop_cap(self):
        # Parent is busy when child finishes
        self.assertTrue(self.sb.say(self.parent, "主对话任务")["ok"])
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "子任务1", "title": "子1"})
        self.assertTrue(r["ok"], r)
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent))
        self.sb.lines[sid].on_session("text", "子1结果")
        self.sb.lines[sid].on_session("done", {"status": "ok", "message": "子1结果"})
        self.assertTrue(self.sb.lines[self.parent].wake_pending)
        self.assertEqual(len(self.sessions[self.parent].sent), 1)  # did not interrupt busy parent
        # Once parent finishes normally, pending wake automatically fires
        self.sb.lines[self.parent].on_session("done", {"status": "ok", "message": "主任务完"})
        self.assertTrue(until(lambda: len(self.sessions[self.parent].sent) == 2, timeout=2.0))
        self.assertIn("子1", self.sessions[self.parent].sent[-1])
        self.assertEqual(self.sb.lines[self.parent].auto_wake_streak, 1)
        # Complete wake turn and push streak up to cap (3)
        self.sb.lines[self.parent].on_session("done", {"status": "ok", "message": "汇总1"})
        for i in (2, 3):
            self.sb._wake_parent(self.sb.lines[self.parent], {"ts": time.time(), "from": sid, "name": "子1", "text": f"第{i}次", "kind": "完成", "need_reply": False})
            self.assertTrue(until(lambda n=i + 1: len(self.sessions[self.parent].sent) == n, timeout=2.0))
            self.sb.lines[self.parent].on_session("done", {"status": "ok", "message": f"汇总{i}"})
        self.assertEqual(self.sb.lines[self.parent].auto_wake_streak, 3)
        # 4th wake is blocked by loop breaker
        self.sb._wake_parent(self.sb.lines[self.parent], {"ts": time.time(), "from": sid, "name": "子1", "text": "第4次", "kind": "完成", "need_reply": False})
        time.sleep(0.15)
        self.assertEqual(len(self.sessions[self.parent].sent), 4)
        self.assertTrue(self.sb.lines[self.parent].wake_pending)
        # User input resets auto_wake_streak, and interrupting parent clears pending wakes
        self.assertTrue(self.sb.say(self.parent, "用户新指令")["ok"])
        self.assertEqual(self.sb.lines[self.parent].auto_wake_streak, 0)
        self.sb._wake_parent(self.sb.lines[self.parent], {"ts": time.time(), "from": sid, "name": "子1", "text": "应被取消", "kind": "完成", "need_reply": False})
        self.assertTrue(self.sb.lines[self.parent].wake_pending)
        self.sb.lines[self.parent].on_session("done", {"status": "interrupted", "message": ""})
        time.sleep(0.15)
        self.assertFalse(self.sb.lines[self.parent].wake_pending)
        self.assertEqual(len(self.sessions[self.parent].sent), 5)

    def test_fork_closed_chat_partial_turn_list_badge_and_closed_parent_context(self):
        # Add two turns to self.other and close its live line
        t1 = self.sb.lines[self.other].store.begin_turn("第一轮问题")
        self.sb.lines[self.other].store.finish_turn(t1["id"], "第一轮回答")
        t2 = self.sb.lines[self.other].store.begin_turn("第二轮问题")
        self.sb.lines[self.other].store.finish_turn(t2["id"], "第二轮回答")
        self.assertTrue(self.sb.close_chat_line(self.other)["ok"])
        self.assertNotIn(self.other, self.sb.lines)
        # Fork closed chat up through t1 only, without activating
        fr = self.sb.fork_chat(self.other, turn=t1["id"], title="半路分支", activate=False)
        self.assertTrue(fr["ok"], fr)
        fid = fr["line"]
        self.assertEqual(self.sb.active_id, self.parent)
        fst = session_store.SessionStore(fid)
        self.assertEqual(len(fst.turns), 1)
        self.assertEqual(fst.turns[0]["id"], t1["id"])
        self.assertEqual(fst.meta().get("forked_from"), self.other)
        self.assertEqual(fst.meta().get("forked_at"), t1["id"])
        # list_chats exposes forked_from for sidebar badge
        listed = {c["line"]: c for c in self.sb.list_chats()["chats"]}
        self.assertEqual(listed[fid]["forked_from"], self.other)
        # parent_context still returns parent's history even when parent line is not loaded in memory
        pt = self.sb.lines[self.parent].store.begin_turn("重要背景结论XYZ")
        self.sb.lines[self.parent].store.finish_turn(pt["id"], "已记录结论XYZ")
        r = self.sb.control_request(self.parent, "sub_chat_start", {"task": "查背景", "title": "背景子", "auto_wake": False})
        sid = r["line"]
        self.assertTrue(until(lambda: self.sessions[sid].sent))
        saved_parent = self.sb.lines.pop(self.parent)
        try:
            pc = self.sb.control_request(sid, "parent_context", {})
            self.assertTrue(pc["ok"], pc)
            self.assertIn("重要背景结论XYZ", pc["context"])
        finally:
            self.sb.lines[self.parent] = saved_parent



if __name__ == "__main__":
    unittest.main()
