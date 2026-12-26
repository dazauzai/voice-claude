import json
import queue
import threading
import time
import unittest
from unittest import mock

from voiceclaude import config, engine_codex, network, todos
from voiceclaude.engine_codex import CodexSession


def wait_for(pred, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.01)
    return False


class FakeAppServer:
    """A scripted codex app-server over the engine's transport interface: answers requests, emits notifications,
    and asks for approvals / elicitations the way the real one did in scripts/probe_codex.py."""

    def __init__(self, args, cwd, env, script=None):
        self.args, self.cwd, self.env = args, cwd, env
        self.out: queue.Queue = queue.Queue()
        self.received: list[dict] = []
        self.closed = False
        self.killed = False
        self.script = script if script is not None else {}  # shared with the test (an empty dict is still the same dict)
        self.turns = 0
        self.resumed = None

    # --- transport interface ---
    def send(self, line):
        msg = json.loads(line)
        self.received.append(msg)
        m = msg.get("method")
        rid = msg.get("id")
        if m == "initialize":
            self._reply(rid, {"userAgent": "fake", "codexHome": "x"})
        elif m == "thread/start" and self.script.pop("start_fails", False):
            self.out.put(json.dumps({"id": rid, "error": {"code": -32600, "message": "The model is not supported"}}))
        elif m == "thread/start":
            self._reply(rid, {"thread": {"id": "thread-new"}, "model": msg["params"].get("model")})
            self._emit("thread/started", {"thread": {"id": "thread-new"}})
        elif m == "thread/resume":
            self.resumed = msg["params"]["threadId"]
            if self.script.pop("resume_dies", False):
                self.close()  # the app-server exits by itself before it answers (a real EOF)
                return
            if self.script.pop("resume_hangs", False):
                return  # this app-server dies before it answers (the test closes it)
            if self.script.get("resume_fails") == msg["params"]["threadId"]:
                self.out.put(json.dumps({"id": rid, "error": {"code": 1, "message": "no such thread"}}))
            else:
                self._reply(rid, {"thread": {"id": msg["params"]["threadId"], "turns": [{"id": "turn-a"}, {"id": "turn-b"}]}})
        elif m == "turn/start" and self.script.pop("turn_dies", False):
            self.close()  # exits by itself while starting the turn
        elif m == "turn/start":
            self.turns += 1
            tid = f"turn-{self.turns}"
            self._reply(rid, {"turn": {"id": tid, "status": "inProgress"}})
            threading.Thread(target=self._play_turn, args=(tid, msg["params"]), daemon=True).start()
        elif m == "thread/fork":
            self.script["fork"] = msg["params"]
            self._reply(rid, {"thread": {"id": "thread-fork"}})
        elif m == "turn/interrupt":
            self._reply(rid, {})
            self._emit("turn/completed", {"threadId": "t", "turn": {"id": msg["params"]["turnId"], "status": "interrupted"}})
        elif rid is not None and m is None:  # our answer to a server request
            self.script.setdefault("answers", []).append(msg)
            ev = self.script.get("waiting")
            if ev:
                ev.set()

    def readline(self):
        line = self.out.get()
        return line

    def poll(self):
        return 0 if (self.closed or self.killed) else None

    def close(self):
        self.closed = True
        self.out.put(None)

    def kill(self):
        self.killed = True
        self.out.put(None)

    # --- scripting ---
    def _reply(self, rid, result):
        self.out.put(json.dumps({"id": rid, "result": result}))

    def _emit(self, method, params):
        self.out.put(json.dumps({"method": method, "params": params}))

    def _ask(self, method, params):
        """A server request; blocks until the engine answers."""
        ev = threading.Event()
        self.script["waiting"] = ev
        self.out.put(json.dumps({"id": 1000 + self.turns, "method": method, "params": params}))
        ev.wait(3)
        self.script["waiting"] = None
        return self.script.get("answers", [])[-1] if self.script.get("answers") else None

    def _play_turn(self, tid, params):
        text = params["input"][0]["text"]
        base = {"threadId": "t", "turnId": tid}
        if text == "slow":
            time.sleep(0.3)
            if self.script.get("interrupted"):
                return
        if text == "dir":
            self._emit("item/started", {**base, "item": {"type": "commandExecution", "id": "c1", "command": "dir", "status": "inProgress"}})
            ans = self._ask("item/commandExecution/requestApproval", {**base, "itemId": "c1", "command": "rmdir x", "reason": "cleanup"})
            self.script["decision"] = (ans or {}).get("result", {}).get("decision")
            self._emit("item/completed", {**base, "item": {"type": "commandExecution", "id": "c1", "command": "dir", "status": "completed", "exitCode": 0}})
        if text == "mcp":
            ans = self._ask("mcpServer/elicitation/request", {**base, "serverName": "voiceclaude", "mode": "form", "message": "Allow?",
                                                               "_meta": {"codex_approval_kind": "mcp_tool_call"}})
            self.script["elicitation"] = (ans or {}).get("result")
            ans2 = self._ask("mcpServer/elicitation/request", {**base, "serverName": "cua_repl", "mode": "form", "message": "Allow?"})
            self.script["elicitation_other"] = (ans2 or {}).get("result")
            self._emit("item/started", {**base, "item": {"type": "mcpToolCall", "id": "m1", "server": "voiceclaude", "tool": "get_permissions", "arguments": {}}})
        if text == "patch":
            self._emit("item/started", {**base, "item": {"type": "fileChange", "id": "f1", "status": "inProgress", "changes": [
                {"path": "C:\\w\\a.md", "kind": {"type": "update", "move_path": "C:\\w\\b.md"}, "diff": ""}, {"path": "C:\\w\\c.md", "kind": {"type": "add"}, "diff": "x"}]}})
        if text == "steps":
            self._emit("turn/plan/updated", {**base, "explanation": None, "plan": [{"step": "读表", "status": "completed"}, {"step": "画图", "status": "inProgress"}]})
        if text in ("nobody", "nobody at all"):
            lost = {"message": "Reconnecting... waiting for network", "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": None}}}
            for _ in range(3):
                self._emit("error", {**base, "error": lost, "willRetry": True})
            self.script["go"].wait(5)
            if text == "nobody at all":
                self._emit("turn/completed", {"threadId": "t", "turn": {"id": tid, "status": "failed", "error": {**lost, "message": "error sending request"}}})
                return
        if text == "fail":
            self._emit("error", {**base, "error": {"message": "quota exhausted"}, "willRetry": False})
            self._emit("turn/completed", {"threadId": "t", "turn": {"id": tid, "status": "failed", "error": {"message": "quota exhausted"}}})
            return
        for piece in ("好", "的"):
            self._emit("item/agentMessage/delta", {**base, "itemId": "a1", "delta": piece})
        self._emit("item/completed", {**base, "item": {"type": "agentMessage", "id": "a1", "text": "好的"}})
        self._emit("turn/completed", {"threadId": "t", "turn": {"id": tid, "status": "completed"}})


class CodexSessionTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.asks = []
        self.fake = None
        self.script = {}
        self.answer = True

        def factory(args, cwd, env):
            self.fake = FakeAppServer(args, cwd, env, self.script)
            return self.fake

        def ask(action, question, detail, facts=None):
            self.asks.append((action, question, detail))
            self.facts.append(facts)
            return (self.answer, "" if self.answer else "用户没有同意")
        self.facts = []
        cfg = config.Config()
        cfg.working_directory = "."
        self.cfg = cfg
        self.s = CodexSession(cfg, "语音规则", lambda k, d: self.events.append((k, d)), line_id="l1",
                              servers={"voiceclaude": {"command": r"C:\py\python.exe", "args": ["-X", "utf8", r"C:\x\mcp_server.py"], "env": {}}},
                              ask=ask, exe=r"C:\codex\codex.exe", transport_factory=factory)
        self.s.port = 4242

    def tearDown(self):
        self.s.close()

    def kinds(self):
        return [k for k, d in self.events]

    def dones(self):
        return [d for k, d in self.events if k == "done"]

    def test_rewind_forks_the_thread_after_the_kept_turn(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("hi")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertIn(("mark", {"codex_turn": "turn-1"}), self.events)  # the point a later rewind can fork after
        with self.assertRaises(RuntimeError):
            self.s.rewind_to({"codex_turn": None}, {})
        self.s.rewind_to({"codex_turn": "turn-1"}, {"codex_turn": "turn-2"})
        self.assertEqual(self.script["fork"], {"threadId": "thread-new", "lastTurnId": "turn-1"})
        self.assertTrue(wait_for(lambda: self.fake.resumed == "thread-fork"))  # the line goes on in the forked thread
        self.assertTrue(wait_for(lambda: ("ready", {"session_id": "thread-fork", "base_turn": "turn-b"}) in self.events))  # lines.json keeps it
        self.assertEqual(self.s.session_id, "thread-fork")

    def test_nobody_answers(self):
        """As a real Codex tells it: it tries for as long as it takes, and never says why."""
        off = network.Found(network.Stop("proxy", "refused"), network.Way("127.0.0.1", 7890), level=3)
        why = "代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件。"
        told = lambda: [d for k, d in self.events if k == "api_error"]
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        with mock.patch.object(network, "look", lambda *a: off):
            for text, end in (("nobody", ("ok", "好的")), ("nobody at all", ("error", "error sending request"))):
                self.script["go"], _ = threading.Event(), self.events.clear()
                self.s.send(text)
                self.assertTrue(wait_for(told))
                self.script["go"].set()
                self.assertTrue(wait_for(self.dones))
                self.assertEqual([(d["text"], d["final"]) for d in told()], [(why + "正在重试。", False), ("试了几次，还是连不上。", True)][:1 + (text != "nobody")])
                self.assertEqual((self.dones()[0]["status"], self.dones()[0]["message"]), end)
        self.assertFalse(engine_codex.nobody_answered({"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 503}}}))
        self.assertFalse(engine_codex.nobody_answered({"message": "x", "codexErrorInfo": "usageLimitExceeded"}))

    def test_a_patch_that_renames_a_file(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("patch")
        self.assertTrue(wait_for(lambda: self.dones()))
        (d,) = [d for k, d in self.events if k == "tool"]
        self.assertEqual((d["input"]["files"], d["input"]["renamed"]), (["C:\\w\\a.md", "C:\\w\\c.md", "C:\\w\\b.md"], {"C:\\w\\b.md": "C:\\w\\a.md"}))
        self.assertEqual([c["kind"] for c in self.s.file_changes["f1"]], ["update", "add"])

    def test_a_sentence_waiting_for_the_thread_fails_as_soon_as_the_app_server_ends(self):
        """No 90-s wait when the app-server it waits for exits: the send gives up at once with the true reason."""
        fakes = []

        def factory(a, c, e):
            fakes.append(FakeAppServer(a, c, e, self.script))
            return fakes[-1]
        self.script["resume_hangs"] = True
        s = CodexSession(self.cfg, "x", lambda k, d: None, line_id="l5", resume="thread-old", exe=r"C:\codex\codex.exe",
                         transport_factory=factory)
        s.start()
        self.assertTrue(wait_for(lambda: fakes and fakes[0].resumed == "thread-old"))
        out = {}
        t0 = time.monotonic()
        waiting = threading.Thread(target=lambda: out.update(r=self._try(s.send, "把 build 目录删掉"), t=time.monotonic() - t0))
        waiting.start()
        time.sleep(0.1)
        fakes[0].close()  # the app-server exits by itself while the sentence waits
        waiting.join(15)
        self.assertEqual(out["r"], "Codex 进程已结束，这句没有发出去")
        self.assertLess(out["t"], 2.0)
        self.assertEqual(s._wait_ready(s.generation - 1, 5), "gone")  # a retired generation never waits
        s.close()

    def test_an_app_server_that_exits_during_resume_keeps_the_thread(self):
        """A real exit (EOF), not our close: the handshake must not take it for a refused resume and start an empty
        thread, and the exit is reported once."""
        events, fakes = [], []

        def factory(a, c, e):
            fakes.append(FakeAppServer(a, c, e, self.script))
            return fakes[-1]
        self.script["resume_dies"] = True
        s = CodexSession(self.cfg, "x", lambda k, d: events.append((k, d)), line_id="l4", resume="thread-old",
                         exe=r"C:\codex\codex.exe", transport_factory=factory)
        s.start()
        self.assertTrue(wait_for(lambda: any(k == "exit" for k, d in events)))
        time.sleep(0.2)
        self.assertEqual([k for k, d in events], ["exit"])  # no done from the handshake, one exit
        self.assertEqual([m.get("method") for m in fakes[0].received].count("thread/start"), 0)
        self.assertEqual(s.session_id, "thread-old")  # the next words resume it, not an empty one
        s.restart()
        self.assertTrue(wait_for(lambda: s.ready.is_set()))
        self.assertEqual((fakes[-1].resumed, s.session_id), ("thread-old", "thread-old"))
        s.close()

    def test_a_dead_app_servers_handshake_never_touches_the_next_one(self):
        """The app-server went away during thread/resume and another came up: the old handshake fails at once and
        stops, instead of timing out and starting a second, empty thread on the new app-server."""
        fakes = []

        def factory(a, c, e):
            fakes.append(FakeAppServer(a, c, e, self.script))
            return fakes[-1]
        self.script["resume_hangs"] = True
        s = CodexSession(self.cfg, "x", lambda k, d: None, line_id="l3", resume="thread-old", exe=r"C:\codex\codex.exe",
                         transport_factory=factory)
        s.start()
        self.assertTrue(wait_for(lambda: fakes and fakes[0].resumed == "thread-old"))
        sent = {}
        waiting = threading.Thread(target=lambda: sent.update(r=self._try(s.send, "把 build 目录删掉")), daemon=True)
        waiting.start()  # the user's sentence waits for ready
        s.restart()  # the user's next words reconnect it (or a fresh start)
        self.assertTrue(wait_for(lambda: s.ready.is_set()))
        waiting.join(15)
        self.assertIn("没有发出去", sent["r"])  # not sent behind the user's back on the new app-server
        time.sleep(0.2)
        new = fakes[-1]
        self.assertEqual([m.get("method") for m in new.received].count("thread/start"), 0)  # no stray empty thread
        self.assertEqual([m.get("method") for m in new.received].count("turn/start"), 0)
        self.assertEqual(s.session_id, "thread-old")
        s.close()

    @staticmethod
    def _try(fn, *a):
        try:
            fn(*a)
            return "sent"
        except RuntimeError as e:
            return str(e)

    def test_ready_is_told_before_anyone_waiting_for_it_goes_on(self):
        """The line hears 'ready' (and the resumed thread's last turn) before a send or a rewind waiting for the flag
        goes on: no turn of ours before the base turn, and no second save racing a rewind's own."""
        seen = []
        s = CodexSession(self.cfg, "x", lambda k, d: seen.append((k, s.ready.is_set())) if k == "ready" else None,
                         line_id="l2", resume="thread-old", exe=r"C:\codex\codex.exe",
                         transport_factory=lambda a, c, e: FakeAppServer(a, c, e, {}))
        s.start()
        self.assertTrue(wait_for(lambda: s.ready.is_set()))
        self.assertEqual(seen, [("ready", False)])
        self.assertEqual(s.base_turn, "turn-b")
        s.close()

    def test_replaced_while_its_handshake_is_told(self):
        """Another model is picked in that moment: `ready` would have opened the next one before its thread is there, `exit` would have
        marked the conversation dead while the next one is up."""
        for told, before, after in (("ready", {}, {"resume_hangs": True}), ("done", {"start_fails": True}, {})):
            with self.subTest(told):
                script, seen, first = dict(before), [], []

                def on_event(kind, data):
                    seen.append(kind)
                    if kind == told and not first:
                        first.append(threading.current_thread())
                        script.update(after)
                        s.restart("gpt-6-luna")
                s = CodexSession(self.cfg, "x", on_event, line_id="l3", exe=r"C:\codex\codex.exe", transport_factory=lambda a, c, e: FakeAppServer(a, c, e, script))
                s.start()
                self.assertTrue(wait_for(lambda: first))
                first[0].join(10)
                self.assertTrue(wait_for(lambda: s.ready.is_set()) if told == "done" else not s.ready.is_set())
                self.assertNotIn("exit", seen)
                s.close()

    def test_a_fork_that_does_not_come_up_goes_back_to_the_old_thread(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("hi")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.script["resume_fails"] = "thread-fork"  # thread/resume of the fork fails: the handshake would start an empty thread
        with mock.patch.object(engine_codex, "READY_TIMEOUT", 3.0), self.assertRaises(RuntimeError):
            self.s.rewind_to({"codex_turn": "turn-1"}, {})
        self.assertEqual(self.s.session_id, "thread-new")  # the conversation the line had, not an empty one

    def test_args_isolate_our_servers_and_keep_the_users_login(self):
        args = self.s.build_args()
        self.assertEqual(args[:2], [r"C:\codex\codex.exe", "app-server"])
        self.assertIn("mcp_servers={}", args)  # the user's own MCP servers (computer use among them) stay out
        for f in engine_codex.DISABLED_FEATURES:
            self.assertIn(f, args)
        joined = " ".join(args)
        self.assertIn('mcp_servers.voiceclaude.command="C:/py/python.exe"', joined)
        self.assertIn('mcp_servers.voiceclaude.args=["-X", "utf8", "C:/x/mcp_server.py"]', joined)
        self.assertIn("mcp_servers.voiceclaude.tool_timeout_sec=86400", joined)  # a tool of ours may wait for you all day
        self.assertIn('VOICECLAUDE_PORT = "4242"', joined)
        self.assertIn('VOICECLAUDE_LINE = "l1"', joined)
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "sk-stray", "CODEX_API_KEY": "x"}):
            env = self.s.build_env()
        self.assertNotIn("OPENAI_API_KEY", env)  # the user's ChatGPT login, never a stray key
        self.assertNotIn("CODEX_API_KEY", env)
        self.assertEqual(self.s.model, "gpt-6.1-sol")

    def test_handshake_turn_and_done(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: "ready" in self.kinds()))
        self.assertEqual(self.s.session_id, "thread-new")
        methods = [m.get("method") for m in self.fake.received]
        self.assertEqual(methods[:3], ["initialize", "initialized", "thread/start"])
        start = next(m for m in self.fake.received if m.get("method") == "thread/start")["params"]
        self.assertEqual((start["approvalPolicy"], start["sandbox"], start["model"]), ("on-request", "workspace-write", "gpt-6.1-sol"))
        self.assertEqual(start["developerInstructions"], "语音规则")
        self.s.send("你好")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual("".join(d for k, d in self.events if k == "text"), "好的")
        self.assertEqual(self.dones()[0]["status"], "ok")
        self.assertEqual(self.dones()[0]["message"], "好的")
        self.assertFalse(self.s.turn_active)
        turn = next(m for m in self.fake.received if m.get("method") == "turn/start")["params"]
        self.assertEqual(turn["sandboxPolicy"]["type"], "workspaceWrite")
        self.assertEqual(turn["effort"], "low")
        self.s.effort = "high"  # picked meanwhile
        self.s.send("再来")
        self.assertTrue(wait_for(lambda: len(self.dones()) == 2))
        self.assertEqual([m["params"]["effort"] for m in self.fake.received if m.get("method") == "turn/start"], ["low", "high"])

    def test_its_plan_is_a_list_of_steps(self):
        self.s.start()
        self.s.send("steps")
        self.assertTrue(wait_for(lambda: self.dones()))
        (call,), (end,) = ([d for k, d in self.events if k == kind] for kind in ("tool", "tool_result"))
        self.assertEqual((call["id"], end["ok"]), (end["id"], True))
        self.assertEqual(todos.read(call["name"], call["input"])["now"], "第 2 步，共 2 步：画图")

    def test_command_approval_goes_through_the_gate(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("dir")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual(len(self.asks), 1)
        action, question, detail = self.asks[0]
        self.assertEqual(action, "codex_shell")
        self.assertIn("rmdir x", question)
        self.assertIn("cleanup", detail)
        self.assertEqual(self.facts[0], {"kind": "shell", "command": "rmdir x", "at": "."})  # the risk check gets the command itself
        self.assertEqual(self.script["decision"], "accept")
        tools = [d for k, d in self.events if k == "tool"]
        self.assertEqual(tools[0], {"name": "Bash", "input": {"command": "dir"}, "id": "c1"})
        # and declined when the user says no
        self.events.clear()
        self.answer = False
        self.s.send("dir")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual(self.script["decision"], "decline")

    def test_a_yes_when_the_app_server_that_asked_is_gone(self):
        """Each one numbers its questions from 0: the next would have taken it for a yes to what it asks itself."""
        asked, said = threading.Event(), threading.Event()
        self.s.ask = lambda *a: (asked.set(), said.wait(10), (True, ""))[-1]
        self.s.start()
        self.assertTrue(wait_for(self.s.ready.is_set))
        old = self.fake
        old.out.put(json.dumps({"id": 0, "method": "item/commandExecution/requestApproval", "params": {"command": "rmdir x"}}))
        self.assertTrue(asked.wait(10))
        self.s.restart()
        self.assertTrue(wait_for(lambda: self.fake is not old and self.s.ready.is_set()))
        said.set()
        for t in threading.enumerate():
            if t.name == "codex-ask-l1":
                t.join(5)
        self.assertNotIn("answers", self.script)

    def test_mcp_elicitation_accepts_ours_and_declines_others(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("mcp")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual(self.script["elicitation"]["action"], "accept")
        self.assertEqual(self.script["elicitation_other"]["action"], "decline")
        self.assertEqual(self.asks, [])  # our servers ask the user themselves; no extra question here
        self.assertIn({"name": "mcp__voiceclaude__get_permissions", "input": {}, "id": "m1"}, [d for k, d in self.events if k == "tool"])

    def test_stopped_before_the_turn_has_its_id(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        real, go = self.s._request, threading.Event()
        self.s._request = lambda method, *a: (method != "turn/start" or go.wait(3)) and real(method, *a)
        self.script["interrupted"] = True
        self.s.send("slow")
        self.s.interrupt()
        self.assertEqual(self.dones(), [])
        go.set()
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual(self.dones()[0]["status"], "interrupted")
        self.s.interrupt()  # nothing runs: nothing to stop
        self.assertEqual([m.get("method") for m in self.fake.received].count("turn/interrupt"), 1)

    def test_failed_turn_and_interrupt(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.send("fail")
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual((self.dones()[0]["status"], self.dones()[0]["message"]), ("error", "quota exhausted"))
        self.events.clear()
        self.script["interrupted"] = True
        self.s.send("slow")
        self.assertTrue(wait_for(lambda: self.s.turn_id is not None))
        self.s.interrupt()
        self.assertTrue(wait_for(lambda: self.dones()))
        self.assertEqual(self.dones()[0]["status"], "interrupted")
        self.assertIn("turn/interrupt", [m.get("method") for m in self.fake.received])

    def test_restart_resumes_the_thread_and_fresh_starts_a_new_one(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        first = self.fake
        self.s.restart()
        self.assertTrue(wait_for(lambda: self.fake is not first and self.fake.resumed == "thread-new"))
        self.assertTrue(first.closed)
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.s.restart(fresh=True)
        self.assertTrue(wait_for(lambda: self.s.ready.is_set() and self.fake.resumed is None))
        self.assertEqual(self.s.session_id, "thread-new")
        # a thread that cannot be resumed falls back to a new one
        self.script["resume_fails"] = "thread-new"
        self.s.restart()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set() and any(m.get("method") == "thread/start" for m in self.fake.received)))

    def test_exit_of_the_server_is_reported(self):
        self.s.start()
        self.assertTrue(wait_for(lambda: self.s.ready.is_set()))
        self.fake.closed = True
        self.fake.out.put(None)
        self.assertTrue(wait_for(lambda: "exit" in self.kinds()))
        self.assertFalse(self.s.alive)

    def test_login_stops_the_previous_one_and_keeps_its_output(self):
        """A second click on 登录 used to fail: the first `codex login` still held port 1455."""
        import subprocess
        import tempfile
        from pathlib import Path
        made = []

        class FakeLogin:
            def __init__(self, args, **kw):
                self.args, self.returncode, self.pid = args, None, 100 + len(made)
                self.done = threading.Event()
                self.stdout = iter(["Starting local login server on http://localhost:1455.\n",
                                    f"https://auth.openai.com/oauth/authorize?state=s{len(made)}\n"])
                made.append(self)

            def poll(self):
                return self.returncode

            def terminate(self):
                self.returncode = 1
                self.done.set()
            kill = terminate

            def wait(self, timeout=None):
                if not self.done.wait(timeout):
                    raise subprocess.TimeoutExpired("codex", timeout)
                return self.returncode
        from voiceclaude import paths
        self.assertEqual(engine_codex.login_log_path(), paths.HOME_DIR / "codex-login.log")  # never inside ~/.codex
        log_path = Path(tempfile.mkdtemp()) / "codex-login.log"
        r1 = engine_codex.start_login(r"C:\fake\codex.exe", popen=FakeLogin, log_path=log_path)
        self.assertEqual((r1["ok"], r1["pending"], r1["url"]), (True, True, "https://auth.openai.com/oauth/authorize?state=s0"))
        r2 = engine_codex.start_login(r"C:\fake\codex.exe", popen=FakeLogin, log_path=log_path)
        self.assertTrue(r2["ok"])
        self.assertEqual([p.returncode for p in made], [1, None])  # the first one was stopped before the second began
        self.assertEqual(made[1].args[1:], ["login"])
        self.assertTrue(engine_codex.stop_login())
        self.assertFalse(engine_codex.stop_login())
        deadline = time.time() + 5
        while time.time() < deadline and log_path.read_text("utf-8").count("=== exit") < 2:
            time.sleep(0.05)
        text = log_path.read_text("utf-8")
        self.assertEqual(text.count("=== exit 1 ==="), 2)
        self.assertIn("codex login ===", text)
        self.assertIn("state=s0", text)
        self.assertIn("state=s1", text)
        self.assertFalse(engine_codex.start_login(r"C:\fake\codex.exe")["ok"])  # the real one: refused under the test runner

    def test_find_codex_never_returns_a_script_shim(self):
        import tempfile
        from pathlib import Path
        empty = tempfile.mkdtemp()
        shim = r"C:\Users\you\AppData\Roaming\npm\codex.CMD"
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": empty}), \
                mock.patch.object(engine_codex.shutil, "which", lambda name: shim if name == "codex" else None):
            self.assertIsNone(engine_codex.find_codex())
            self.assertEqual(engine_codex.codex_shim(), shim)
        exe = r"C:\tools\codex.exe"
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": empty}), \
                mock.patch.object(engine_codex.shutil, "which", lambda name: exe):
            self.assertEqual(engine_codex.find_codex(), exe)
            self.assertEqual(engine_codex.codex_shim(), "")
        official = Path(empty) / "Programs" / "Codex" / "bin" / "codex.exe"
        official.parent.mkdir(parents=True)
        official.write_text("", "utf-8")
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": empty}):
            self.assertEqual(engine_codex.find_codex(), str(official))

    def test_real_transport_is_refused_under_the_test_runner(self):
        s = CodexSession(self.cfg, "P", lambda k, d: None, exe=r"C:\codex\codex.exe")
        with self.assertRaises(RuntimeError):
            s.start()
        self.assertFalse(engine_codex.login_status(r"C:\codex\codex.exe")[0])
        self.assertFalse(engine_codex.quick_probe(self.cfg)["ok"])
        self.assertFalse(engine_codex.start_login(r"C:\codex\codex.exe")["ok"])
        self.assertFalse(engine_codex.logout(r"C:\codex\codex.exe")[0])
