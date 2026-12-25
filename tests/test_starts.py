"""Claude Code is started again for another model, another depth, a rewind, after the emergency brake: one start at a time, a sentence
waits for it, and in the end one process is left, with what was picked last. And it does not come up: the sentence goes to the one that
takes its place, or is told as not sent. All real but the process (Proc)."""
from __future__ import annotations

import json
import queue
import random
import threading
import time
import types
import unittest
from unittest import mock

from tests import test_conversations as tcv
from tests.test_conversations import until
from tests.test_engine_codex import FakeAppServer
from tests.test_plan import only_fixture
from tests.test_tool_gate import hook
from voiceclaude import access, claude, engine_codex, native_api as api, plan, relay
from voiceclaude.line import GONE, STOPPED
from voiceclaude.session_store import HANDOFF
from voiceclaude.switchboard import DEAD, IDLE, MANAGER

procs: list["Proc"] = []


class Pipe:
    def __init__(self, proc):
        self.proc = proc

    def write(self, s):
        d, p = json.loads(s), self.proc
        req = d.get("request") or {}
        if d["type"] == "control_response":  # what the user said to a question of its
            p.heard.append(d["response"])
        elif d["type"] == "user":
            p.asked.append(d["message"]["content"])
            p.tells({"type": "system", "subtype": "init", "session_id": "s-1", "uuid": "u"},
                    {"type": "user", "uuid": f"q{p.pid}-{len(p.asked)}", "message": {"content": p.asked[-1]}})
        elif req.get("subtype") != "interrupt":
            p.tells({"type": "control_response", "response": {"subtype": "success", "request_id": d["request_id"], "response": {"canRewind": True, "filesChanged": []}}})
        elif p.stops:
            p.answers("", "error_during_execution")

    def flush(self):
        pass

    def close(self):
        threading.Timer(self.proc.leaves, self.proc.kill).start()


class Proc:
    """`claude -p`, as far as claude.py knows it: it takes a while to go."""
    leaves, stops = 0.05, True  # seconds; whether it hears that it is to stop

    def __init__(self, args, **_):
        self.args, self.asked, self.heard, self.gone, self.lines = args, [], [], threading.Event(), queue.Queue()
        self.pid, self.stdin, self.stderr, self.stdout = 1000 + len(procs), Pipe(self), [], iter(self.lines.get, None)
        procs.append(self)

    def tells(self, *some):
        for d in some:
            self.lines.put(json.dumps(d) + "\n")

    def words(self, *some, gap=0.1):
        for w in some:
            self.tells({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": w}}})
            time.sleep(gap)

    def answers(self, words="好", how="success"):
        self.tells({"type": "assistant", "uuid": f"a{self.pid}-{len(self.asked)}", "message": {"content": [{"type": "text", "text": words}]}},
                   {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": words}}},
                   {"type": "result", "subtype": how, "is_error": how != "success", "result": words, "session_id": "s-1"})

    def wait(self, timeout=None):
        if not self.gone.wait(timeout):
            raise TimeoutError
        return 0

    def poll(self):
        return 0 if self.gone.is_set() else None

    def kill(self):
        if not self.gone.is_set():
            self.gone.set()
            self.lines.put(None)

    def told(self, option):
        return self.args[self.args.index(option) + 1] if option in self.args else ""


class Deaf(Pipe):
    """Of one that does not come up: what it is sent is taken, and nothing comes back."""

    def write(self, s):
        if self.proc.poll() is not None:
            raise OSError(22, "Invalid argument")
        d = json.loads(s)
        if d["type"] == "user":
            self.proc.asked.append(d["message"]["content"])


class Falling(Proc):
    """fails(args): None, or (the seconds after which it goes by itself or None = the test sees to it, its last words on stderr)."""
    fails = staticmethod(lambda args: None)

    def __init__(self, args, **_):
        super().__init__(args)
        self.err, self.at_work, how = queue.Queue(), threading.Semaphore(0), Falling.fails(args)
        self.stderr = iter(self.err.get, None)
        if how:
            self.stdin = Deaf(self)
            if how[0] is not None:
                threading.Timer(how[0], lambda: (self.err.put(how[1] + "\n"), self.kill())).start()

    def kill(self):
        super().kill()
        self.err.put(None)


class Starting(only_fixture(tcv.Case)):
    llm = tcv.NativeTests.llm
    asks_first = 0.02  # `claude auth status`

    def setUp(self):
        procs.clear()
        self.script, self.payloads = [], []

        def login(pid, command="claude", *, cfg=None):
            time.sleep(self.asks_first)
            return access.AccessStatus(True, "subscription", "x", "claude.exe", provider="claude")
        taskkill = lambda a, **_: [p.kill() for p in procs if str(p.pid) == a[-1]]
        for p in (mock.patch.object(api, "stream", self.llm), mock.patch.object(claude, "testing", types.SimpleNamespace(under_test_runner=lambda: False)),
                  mock.patch.object(claude, "subprocess", types.SimpleNamespace(Popen=Proc, PIPE=-1, run=taskkill)), mock.patch.object(claude, "find_claude", lambda c: "claude.exe"),
                  mock.patch.object(access, "detect_for", login), mock.patch.object(access, "find_claude_binary", lambda c="claude": None), mock.patch.object(claude.ClaudeSession, "REWIND_SETTLE", 0.15)):
            self.patch(p)
        self.factory = lambda line, resume: tcv.Scripted(line, resume) if line.kind == MANAGER else self.sb._claude_session(line, resume)
        super().setUp()
        self.addCleanup(lambda: [p.kill() for p in procs])
        self.id = self.sb.create_chat(provider="claude")["line"]
        self.line = self.sb.lines[self.id]
        self.pick = lambda level: self.sb.choose_depth(self.id, level)["message"]

    def slow(self):
        self.asks_first = 0.12
        self.patch(mock.patch.object(Proc, "leaves", 0.12))

    def ask(self, words="你好"):
        r = self.sb.say(self.id, words)
        self.assertTrue(r["ok"], r)
        self.assertTrue(until(lambda: procs and self.line.session.proc.asked))

    def answered(self, words="好"):
        n = len(self.of("done"))
        self.line.session.proc.answers(words)
        self.assertTrue(until(lambda: len(self.of("done")) > n and self.line._running is None and self.line.state != "working"))

    def at_once(self, first, gap, second):
        """What both gave, the second begun so many seconds after the first."""
        got = []
        t = threading.Thread(target=lambda: got.append(first()))
        t.start()
        time.sleep(gap)
        r = second()
        t.join(20)
        self.assertFalse(t.is_alive())
        return got[0], r

    def left(self) -> list[tuple]:
        """The processes that are there: (depth, model), the line's own one first."""
        time.sleep(2 * Proc.leaves + 0.05)
        own = self.line.session.proc if self.line.engine == "claude" and self.line.session else None
        return [(p.told("--effort"), p.told("--model")) for p in sorted(procs, key=lambda p: p is not own) if p.poll() is None]

    def page(self):
        return self.sb._chat_record(self.line)["effort"]


class StartTests(Starting):

    def test_two_picks_in_a_row(self):
        self.slow()
        self.ask("一")
        self.answered()
        for gap in (0, .06, .15, .3):
            self.assertEqual(self.at_once(lambda: self.sb.choose_model(self.id, "sonnet")["ok"], gap, lambda: self.pick("最深")), (True, "思考改成「最深」。"))
            self.assertEqual((self.left(), self.page()), ([("max", "sonnet")], "max"), gap)
            self.at_once(lambda: self.pick("深"), gap, lambda: self.pick("中"))
            self.at_once(lambda: self.sb.choose_model(self.id, "fable"), gap, lambda: self.sb.choose_model(self.id, "opus"))
            self.assertEqual(self.left(), [("medium", "opus")], gap)

    def test_a_question_right_after_it(self):
        self.slow()
        self.ask("一")
        self.answered()
        for gap in (.02, .15):
            for level, pick in (("max", lambda: self.pick("最深")), ("low", lambda: self.pick("浅"))):
                self.assertEqual(self.at_once(pick, gap, lambda: self.sb.say(self.id, "为什么？")["ok"])[1], True)
                own = self.line.session.proc
                self.assertTrue(until(lambda: own.asked))
                self.assertEqual((own.asked, own.told("--effort"), self.line.state), (["为什么？"], level, "working"))
                self.answered()
        self.assertEqual([t["status"] for t in self.line.store.turns], ["ok"] * 5)

    def test_while_it_answers(self):
        self.ask()
        self.assertEqual(self.pick("最深"), "思考改成「最深」，这一轮回答结束后生效。")
        self.assertEqual((len(procs), self.page()), (1, "max"))
        self.answered()
        self.assertEqual((self.left(), len(procs)), ([("max", "opus")], 2))
        self.ask()
        self.answered()
        self.assertEqual((len(procs), self.pick("最深")), (2, "思考已经是「最深」了。"))

    def test_the_vendor_picked_after_it_cannot_be_reached(self):
        self.ask()
        self.pick("最深")
        self.assertTrue(self.sb.switch_provider("deepseek", self.id)["ok"])
        self.sb.reach = lambda pid, cfg=None: (pid == "claude", "连不上")
        self.answered()
        self.assertEqual((self.left(), self.page(), self.line.provider), ([("max", "opus")], "max", "claude"))
        self.assertIn("没有换到 DeepSeek", " ".join(d["text"] for d in self.of("notice")))

    def test_the_process_was_started_anew_meanwhile(self):
        def gone():
            self.line.session.proc.kill()
            self.assertTrue(until(lambda: self.line.state == DEAD))
        with mock.patch.object(Proc, "stops", False):
            for how in (self.sb.stop_all, gone):
                self.ask()
                self.pick("最深" if self.page() == "low" else "浅")
                how()
                self.ask("还在吗")
                n = len(procs)
                self.answered()
                self.assertEqual((len(procs), self.left()), (n, [(self.page(), "opus")]))  # that process has it already
        self.assertEqual([t["status"] for t in self.line.store.turns], ["interrupted", "ok"] * 2)

    def test_picked_while_a_sentence_does_not_get_there(self):
        def send(words):
            self.assertIn("这一轮", self.pick("最深"))
            raise RuntimeError("没有发出去")
        with mock.patch.object(self.line.session, "send", send):
            self.assertFalse(self.sb.say(self.id, "你好")["ok"])
        self.assertEqual((self.left(), self.line.state), ([("max", "opus")], IDLE))

    def test_picked_while_it_starts(self):
        self.id = self.sb.create_chat(provider="deepseek")["line"]
        self.line = self.sb.lines[self.id]
        self.slow()
        for gap in (.03, .1, .2):
            self.at_once(lambda: self.sb.switch_provider("claude", self.id), gap, lambda: self.pick("最深"))
            self.assertEqual((self.left()[0], self.page()), (("max", "opus"), "max"), gap)
            self.at_once(lambda: self.sb.switch_provider("deepseek", self.id), gap, lambda: self.pick("浅"))
            self.assertEqual((self.line.session.effort, self.page()), ("low", "low"))

    def test_taken_back_meanwhile(self):
        self.slow()
        for i, gap in enumerate((0, .1, .3, .45)):
            for words in ("一", "二"):
                self.ask(words)
                self.answered()
            level, name = (("max", "最深"), ("low", "浅"))[i % 2]
            r, _ = self.at_once(lambda: self.sb.rewind(self.id), gap, lambda: self.pick(name))
            self.assertTrue(r["ok"], r)
            self.assertEqual((self.left(), self.line.store.turns[-1]["user"]), ([(level, "opus")], "一"), gap)
            r, _ = self.at_once(lambda: self.pick("中"), gap, lambda: self.sb.rewind(self.id))
            self.assertEqual((r, self.left()), ("思考改成「中」。", [("medium", "opus")]), gap)

    def test_closed_meanwhile(self):
        self.slow()
        for gap in (.03, .15, .22):
            self.at_once(lambda: self.pick("最深"), gap, lambda: self.sb._close_line(self.line, "test"))
            self.assertEqual((self.left(), self.line.state), ([], "closed"), gap)
            self.sb.select_chat(self.id)
            self.line = self.sb.lines[self.id]
            self.pick("浅")
        kept = self.line.store.flush
        with mock.patch.object(self.line.store, "flush", lambda: (time.sleep(.5), kept())):  # it comes up while the line is still being closed
            self.at_once(lambda: self.pick("最深"), .03, lambda: self.sb._close_line(self.line, "test"))
        self.assertEqual((self.left(), self.line.state), ([], "closed"))

    def test_a_turn_that_nobody_asked_for_ends_while_a_sentence_is_on_its_way(self):
        """Claude Code begins one itself when something of its own is done. The sentence was lost with the process, and the line stayed at work."""
        self.slow()
        self.ask("一")
        self.answered()
        own, begin, fresh = self.line.session.proc, self.line.store.begin_turn, self.sb._fresh_prompt
        pick = threading.Thread(target=self.pick, args=("最深",))

        def meanwhile(*a, **k):
            own.answers("后台那件事做完了")
            time.sleep(.1)
            pick.start()
            time.sleep(.1)
            return begin(*a, **k)
        with mock.patch.object(self.line.store, "begin_turn", meanwhile), \
                mock.patch.object(self.sb, "_fresh_prompt", lambda line: (until(lambda: len(own.asked) > 1, 1), fresh(line))):
            self.assertTrue(self.sb.say(self.id, "二")["ok"])
            pick.join(20)
        self.assertEqual((own.asked, self.line.session.proc is own, self.line.state), (["一", "二"], True, "working"))
        self.answered("二，好的")
        self.assertEqual((self.line.store.turns[-1]["assistant"], self.left()), ("二，好的", [("max", "opus")]))

    def test_what_the_old_one_still_says_while_another_is_started(self):
        """A turn that Claude Code began itself, as it begins and as it ends. The line looked free by that: the next sentence went to the process
        that was about to be ended, and the line stayed at work for good."""
        self.slow()
        again = claude.ClaudeSession.restart
        for i, (says, level, depth) in enumerate(((lambda own: own.answers("后台那件事做完了"), "最深", "max"),
                                                  (lambda own: own.tells({"type": "system", "subtype": "init", "session_id": "s-1", "uuid": "u"}), "浅", "low"))):
            self.ask("一")
            self.answered()
            own, said = self.line.session.proc, threading.Thread(target=self.sb.say, args=(self.id, "二"))
            heard = list(own.asked)

            def meanwhile(session, *a, **k):
                says(own)
                time.sleep(.1)
                said.start()
                time.sleep(.1)
                return again(session, *a, **k)
            with mock.patch.object(claude.ClaudeSession, "restart", meanwhile):
                self.pick(level)
            said.join(20)
            self.assertTrue(until(lambda: self.line.session.proc.asked))
            self.assertEqual((own.asked, self.line.session.proc.asked, self.line.state), (heard, ["二"], "working"), i)
            self.answered("二，好的")
            self.assertEqual((self.line.store.turns[-1]["assistant"], self.left(), self.line.state), ("二，好的", [(depth, "opus")], IDLE), i)

    def test_the_last_lines_of_the_old_one(self):
        """They are read after the next one has got a sentence, when the reader is held up. They were taken for the answer to it, and the real
        one was lost; the conversation got the old one's id, and a rewind its place in the old one."""
        self.ask("一")
        own, tell, new = self.line.session.proc, self.sb._emit_line, []

        def slowly(line):
            if self.line.session.proc is not own and not new:
                new.append(self.line.session.proc)
                until(lambda: new[0].asked)
            return tell(line)
        self.sb.choose_model(self.id, "sonnet")  # once the answer is there
        with mock.patch.object(self.sb, "_emit_line", slowly):
            own.answers("一，好的")
            own.tells({"type": "system", "subtype": "init", "session_id": "s-old", "uuid": "u"}, {"type": "user", "uuid": "q-old", "message": {"content": "x"}})
            own.answers("后台那件事做完了")
            self.assertTrue(until(lambda: new))
            self.assertTrue(self.sb.say(self.id, "二")["ok"])
            self.assertTrue(until(own.lines.empty))
        self.answered("二，好的")
        self.assertEqual([(t["user"], t["assistant"], t["status"]) for t in self.line.store.turns], [("一", "一，好的", "ok"), ("二", "二，好的", "ok")])
        last = self.line.turn_log[-1]
        self.assertEqual((self.line.session.session_id, last["prompt"], last["last"]), ("s-1", f"q{new[0].pid}-1", f"a{new[0].pid}-1"))

    def goes_on(self, *words, and_goes=False):
        """Claude Code reports by itself, a piece at a time; it is at the first one when this returns."""
        own, said = self.line.session.proc, "".join(words)

        def report():
            own.words(*words)
            own.tells({"type": "assistant", "uuid": "a-end", "message": {"content": [{"type": "text", "text": said}]}},
                      {"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": "s-1", "usage": {"input_tokens": 5, "output_tokens": 700}})
            if and_goes:
                own.kill()
        n = len(self.of("text"))
        own.tells({"type": "system", "subtype": "init", "session_id": "s-1", "uuid": "u"})
        threading.Thread(target=report, daemon=True).start()
        self.assertTrue(until(lambda: len(self.of("text")) > n))
        return own

    def test_what_it_still_says_while_it_goes(self):
        """It gets three seconds to end what it is at. That is told, counted, and the place a rewind goes back to."""
        self.patch(mock.patch.object(Proc, "leaves", 0.7))
        self.ask("一")
        self.answered("一，好的")
        own = self.goes_on("数据跑完了：", "一共 12 个样本，", "第 7 个不合格。")
        self.pick("最深")
        self.assertIsNot(self.line.session.proc, own)
        self.assertTrue(until(lambda: len(self.of("done")) == 2))
        self.assertEqual([d["status"] for d in self.of("done")], ["ok", "ok"])
        self.assertTrue("".join(d["text"] for d in self.of("text")).endswith("数据跑完了：一共 12 个样本，第 7 个不合格。"))
        self.assertEqual(([d["tokens"]["output"] for d in self.of("usage")], self.line.turn_log[-1]["last"]), ([700], "a-end"))

    def test_the_program_is_quit_in_the_middle_of_an_answer(self):
        """The process may be gone before its last lines are read."""
        self.patch(mock.patch.object(Proc, "leaves", 2))
        self.ask("写三句话")
        handle = self.line.session._handle
        self.line.session._handle = lambda d: (time.sleep(0.06), handle(d))
        self.goes_on("第一句。", "第二句。", "第三句。", and_goes=True)
        self.sb.shutdown()
        self.assertEqual([(t["user"], t["assistant"], t["status"]) for t in self.line.store.turns], [("写三句话", "第一句。第二句。第三句。", "ok")])

    def test_its_question_goes_with_it(self):
        """One question of a conversation at a time: the next process's would have waited behind one whose yes reaches nobody."""
        self.patch(mock.patch.object(relay, "find_target", lambda *a, **k: None))
        open_ones = lambda: [q["question"] for q in self.sb.open_questions()]
        message = lambda to: {"to": to, "message": "表做好了"}
        self.ask("一")
        self.answered()
        self.line.session.proc.tells({"type": "system", "subtype": "init", "session_id": "s-1", "uuid": "u"}, hook(tool_input=message("论文写作辅助")))
        self.assertTrue(until(open_ones))
        first = self.of("ask")[-1]
        self.pick("最深")
        self.assertEqual((open_ones(), len(self.of("ask_closed"))), ([], 1))
        self.assertFalse(self.sb.answer(first["request"], True)["ok"])
        self.ask("把结果发给小王那边")
        self.line.session.proc.tells(hook(rid="r9", tool_use_id="tu9", tool_input=message("小王")))
        self.assertTrue(until(open_ones))
        self.assertIn("小王", open_ones()[0])
        self.assertTrue(self.sb.answer(self.of("ask")[-1]["request"], True)["ok"])
        self.assertTrue(until(lambda: self.line.session.proc.heard))
        self.assertEqual(([h["request_id"] for h in self.line.session.proc.heard], procs[-2].heard), (["r9"], []))

    def test_what_the_program_itself_asks_stays(self):
        self.ask("一")
        self.answered()
        threading.Thread(target=self.sb.phrase, args=("transparent_on",), daemon=True).start()
        self.assertTrue(until(self.sb.open_questions))
        self.pick("最深")
        self.assertEqual([q["action"] for q in self.sb.open_questions()], ["transparent"])
        self.assertTrue(self.sb.answer(self.of("ask")[-1]["request"], False)["ok"])

    def test_what_it_asks_while_it_goes(self):
        self.patch(mock.patch.object(Proc, "leaves", 0.5))
        self.ask("一")
        self.answered()
        own = self.line.session.proc
        own.tells({"type": "system", "subtype": "init", "session_id": "s-1", "uuid": "u"})
        threading.Timer(0.2, lambda: own.tells(hook(tool_input={"to": "论文写作辅助", "message": "表做好了"}))).start()
        self.pick("最深")
        self.assertIsNot(self.line.session.proc, own)
        time.sleep(0.3)
        self.assertEqual((self.sb.open_questions(), self.of("ask")), ([], []))

    def test_two_sentences_bring_it_back_once(self):
        self.ask()
        self.answered()
        self.line.session.proc.kill()
        self.assertTrue(until(lambda: self.line.state == DEAD))
        self.slow()
        said = [threading.Thread(target=self.sb.say, args=(self.id, w)) for w in ("一", "二")]
        for t in said:
            t.start()
        self.assertTrue(until(lambda: len(procs) == 2 and procs[1].asked))
        procs[1].answers()
        self.assertTrue(until(lambda: len(procs[1].asked) == 2))
        self.answered()
        self.assertEqual((sorted(procs[1].asked), len(procs)), (["一", "二"], 2))

    def test_to_another_vendor(self):
        self.pick("最深")
        self.assertTrue(self.sb.switch_provider("kimi", self.id)["ok"])
        self.script = ["好", "好"]
        self.sb.say(self.id, "你好")
        self.assertTrue(until(lambda: len(self.of("done")) == 1 and self.line.state == IDLE))
        self.assertEqual((self.page(), self.payloads[-1]["reasoning_effort"], self.pick("最深")), ("max", "max", "思考已经是「最深」了。"))
        with mock.patch.object(claude.ClaudeSession, "start", side_effect=OSError("拒绝访问")):
            self.assertFalse(self.sb.switch_provider("claude", self.id)["ok"])
        self.sb.say(self.id, "你好")
        self.assertTrue(until(lambda: len(self.of("done")) == 2 and self.line.state == IDLE))
        self.assertEqual((self.line.provider, self.payloads[-1]["reasoning_effort"]), ("kimi", "max"))  # as it was
        self.assertEqual(self.left(), [])

    def test_however_it_falls_together(self, seed=5, rounds=10):
        self.slow()
        r = random.Random(seed)
        self.sb.ask_frontend = lambda *a, **k: mock.MagicMock(yes=True)
        for i in range(rounds):
            picked = {}
            todo = [("max", "最深"), ("low", "浅"), ("high", "深"), "sonnet", "opus", "say", "say", "stop", "brake", "rewind", "tick"]

            def do(what):
                if isinstance(what, tuple):
                    self.pick(what[1])
                elif what in ("sonnet", "opus"):
                    self.sb.choose_model(self.id, what)
                    picked["model"] = what
                elif what == "say":
                    self.sb.say(self.id, "问一句")
                else:
                    {"stop": lambda: self.sb.interrupt(self.id), "brake": self.sb.stop_all, "rewind": lambda: self.sb.rewind(self.id), "tick": self.sb.tick}[what]()
            some, begun = [r.choice(todo) for _ in range(5)], []
            for what in some:
                begun.append(threading.Thread(target=do, args=(what,)))
                begun[-1].start()
                time.sleep(r.choice((0, .02, .1, .25)))
                if (p := self.line.session.proc) is not None and p.asked and r.random() < .7:
                    p.answers()
            for last in (lambda: None, self.sb.tick):  # what is picked may bring a turn of the service's own first (the record nudge)
                last()
                end = time.monotonic() + 25
                while time.monotonic() < end and (any(t.is_alive() for t in begun) or self.line.at_it or self.line.state == "starting"):
                    if (p := self.line.session.proc) is not None and self.line.session.turn_active:
                        p.answers()
                    time.sleep(.02)
            self.assertFalse(any(t.is_alive() for t in begun), (i, some))
            left = self.left()
            self.assertEqual(([d for d, _ in left], self.line.state in (IDLE, "waiting")), ([self.page()], True), (i, some, left, self.line.state))
            self.assertEqual(self.line.session.model, left[0][1], (i, some))


NOT_THERE = "No conversation found with session ID: s-1"


class OnItsWayTests(Starting):
    """A sentence is said, and the process that was to get it goes away. It was taken for sent, and nobody had it."""

    def setUp(self):
        self.falls(lambda args: None)
        super().setUp()
        self.patch(mock.patch.object(claude.subprocess, "Popen", Falling))
        self.line.session.restart()
        self.ask("一")
        self.answered("一，好的")

    def falls(self, how):
        Falling.fails = staticmethod(how)

    def away(self):
        self.line.session.proc.kill()
        self.assertTrue(until(lambda: self.line.state == DEAD))
        procs.clear()

    def with_it_in_hand(self, last_words=NOT_THERE, how_many=1):
        """The first process takes a sentence, and goes before it begins with it."""
        real = Pipe.write

        def deaf(pipe, s):
            if json.loads(s)["type"] != "user" or pipe.proc not in procs[:how_many]:
                return real(pipe, s)
            pipe.proc.asked.append(json.loads(s)["message"]["content"])
            threading.Timer(.05, lambda: (pipe.proc.err.put(last_words + "\n"), pipe.proc.kill())).start()
        return mock.patch.object(Pipe, "write", deaf)

    def slowly(self):
        """The hook is in place after a while."""
        real = Pipe.write
        return mock.patch.object(Pipe, "write", lambda pipe, s: threading.Timer(.6, real, (pipe, s)).start()
                                 if (json.loads(s).get("request") or {}).get("subtype") == "initialize" else real(pipe, s))

    def said_on_the_side(self, words="二"):
        """It is being said; what comes of it, once it is over."""
        got, t = [], threading.Thread(target=lambda: got.append(self.sb.say(self.id, words)))
        t.start()
        self.assertTrue(until(lambda: self.line.sending))
        time.sleep(0.15)

        def result():
            t.join(20)
            self.assertFalse(t.is_alive())
            return got[0]
        return result

    def heard(self):
        """What each process was given; a sentence without what the model was told with it."""
        return [[a.rsplit("\n", 1)[-1] for a in p.asked] for p in procs]

    def record(self):
        return [(t["user"], t["assistant"], t["status"]) for t in self.line.store.turns]

    def goes_on(self, words="二", before=1):
        """The answer comes, one, to these words."""
        self.assertEqual((self.line.state, len(self.of("done"))), ("working", before))
        self.answered(f"{words}，好的")
        self.assertEqual((self.record()[-1], self.line.state, len(self.of("done"))), ((words, f"{words}，好的", "ok"), IDLE, before + 1))
        self.assertEqual([e["text"] for e in self.line.turn_log][-1:], [words])

    def test_the_conversation_is_not_there_any_more(self):
        """The dead process is brought back by the sentence itself: this happened every time."""
        for self.asks_first, after in ((.02, .3), (.3, .3), (.02, .02), (.3, .02)):
            self.away()
            self.falls(lambda args: (after, NOT_THERE) if "--resume" in args else None)
            n = len(self.of("done"))
            r = self.sb.say(self.id, "二")
            self.assertTrue(r["ok"], r)
            self.assertEqual(self.heard()[-1], ["二"], (self.asks_first, after))
            self.assertEqual([len(h) for h in self.heard()[:-1]], [0] * (len(procs) - 1))
            self.assertIn("一，好的", procs[-1].asked[0])  # what was said before comes along
            self.assertEqual((self.line.session.hooks_unsupported, self.left()), (False, [("low", "opus")]))
            self.assertEqual(self.of("notice")[-1]["text"], f"{self.line.name}接不上上次的对话，对话重新开始。")
            self.goes_on(before=n)

    def test_a_rewind_made_before_it_was_closed_is_refused(self):
        self.ask("二")
        self.answered()
        self.assertTrue(self.sb.rewind(self.id)["ok"])
        self.sb._close_line(self.line, "test")
        procs.clear()
        self.falls(lambda args: (.3, "Resume rejected by --resume-drops-turn: more than one turn") if any(a.startswith("--resume-drops-turn") for a in args) else None)
        self.sb.select_chat(self.id)
        self.line = self.sb.lines[self.id]
        self.assertTrue(self.sb.say(self.id, "三")["ok"])
        self.assertEqual((self.heard(), procs[1].told("--resume")), ([[], ["三"]], "s-1"))
        self.goes_on("三", 2)

    def test_and_it_cannot_be_started_again_either(self):
        self.ask("二")
        self.answered()
        self.assertTrue(self.sb.rewind(self.id)["ok"])
        self.sb._close_line(self.line, "test")
        procs.clear()
        self.falls(lambda args: (.3, "Resume rejected by --resume-drops-turn: more than one turn"))
        self.sb.select_chat(self.id)
        self.line = self.sb.lines[self.id]
        with mock.patch.object(claude.ClaudeSession, "build_env", side_effect=RuntimeError("没有登录")):
            self.assertEqual((self.sb.say(self.id, "三"), self.line.state), ({"ok": False, "message": GONE}, DEAD))

    def test_it_goes_and_nothing_takes_its_place(self):
        """The window is told, and keeps the words; the next ones bring it back."""
        for args, line_is_new in ((lambda args: (None, ""), True), (lambda args: (.2, NOT_THERE if "--resume" in args else "error: no"), False)):
            if line_is_new:
                self.falls(args)
                self.id = self.sb.create_chat(provider="claude")["line"]
                self.line = self.sb.lines[self.id]
                threading.Thread(target=lambda line=self.line: until(lambda: line.sending) and line.session.proc.kill()).start()
            else:
                self.away()
                self.falls(args)
            n = len(self.of("done"))
            r = self.sb.say(self.id, "二", heard="贰")
            self.assertEqual((r, self.line.state, self.line.sending, len(self.of("done"))), ({"ok": False, "message": GONE}, DEAD, False, n))
            self.assertEqual((self.heard()[-1], self.record()[-1], self.line.turn_log), ([], ("二", "（没有发出去）", "error"), []))
            self.falls(lambda args: None)
            self.ask("还在吗")
            self.assertEqual(self.heard()[-1], ["还在吗"])
            self.goes_on("还在吗", n)
            self.assertEqual(self.line.store.turns[-2].get("heard"), "贰")

    def test_the_first_sentence_after_a_switch(self):
        """A new one takes its place, once. It was told nothing, and the page stayed at 思考中."""
        for self.asks_first in (.02, .3):
            self.falls(lambda args: None)
            self.id = self.sb.create_chat(provider="deepseek")["line"]
            self.line = self.sb.lines[self.id]
            self.script = ["零，好的"]
            self.sb.say(self.id, "零")
            self.assertTrue(until(lambda: self.line.store.turns and self.line.store.turns[-1]["status"] == "ok" and self.line.state == IDLE))
            procs.clear()
            self.falls(lambda args: (.3, "error: no") if len(procs) == 1 else None)
            self.assertTrue(self.sb.switch_provider("claude", self.id)["ok"])
            n = len(self.of("done"))
            self.assertTrue(self.sb.say(self.id, "二")["ok"])
            self.assertEqual((self.heard(), procs[1].asked[0].count("零，好的")), ([[], ["二"]], 1))
            self.assertRegex(self.of("notice")[-1]["text"], "换到.*后接不上上次的对话，对话重新开始。$")
            self.goes_on(before=n)

    def test_given_to_it_and_never_begun(self):
        """It has the words when it goes, and has not said that it is at them: the new one gets them."""
        self.away()
        self.line.pending_note = "（说明：一个文件已改回去。）"
        with self.with_it_in_hand():
            self.assertTrue(self.sb.say(self.id, "二")["ok"])
            self.assertTrue(until(lambda: len(procs) == 2 and procs[1].asked))
        self.assertEqual(self.heard(), [["二"], ["二"]])
        self.assertEqual([procs[1].asked[0].count(x) for x in ("一，好的", "（说明：一个文件已改回去。）")], [1, 1])
        self.goes_on()

    def test_given_to_it_and_the_next_one_goes_too(self):
        self.away()
        self.falls(lambda args: None if "--resume" in args else (.05, "error: no"))
        with self.with_it_in_hand():
            r = self.sb.say(self.id, "二")
            self.assertTrue(until(lambda: len(self.of("done")) > 1 and self.line.state == DEAD))
        self.assertEqual([(d["turn"], d["status"], d["last"]) for d in self.of("done")][1:], [(r["turn"], "error", GONE)])
        self.assertEqual((self.heard(), self.record()[-1]), ([["二"], []], ("二", "（没有发出去）", "error")))

    def test_given_to_two_that_go_with_it(self):
        """Whoever comes after them is told what was said before, that nothing is held back any more, and what else waited for your words."""
        self.line.store.set_plan("on")
        self.ask("想个办法")
        self.answered("方案：……")
        self.line.store.set_plan("")
        self.line.pending_note = "（说明：一个文件已改回去。）"
        self.away()
        with self.with_it_in_hand(how_many=2):
            r = self.sb.say(self.id, "二")
            self.assertTrue(until(lambda: len(self.of("done")) > 2 and self.line.state == DEAD))
        self.assertEqual([(d["turn"], d["status"]) for d in self.of("done")][2:], [(r["turn"], "error")])
        self.ask("三")
        self.assertEqual([[p.asked[0].count(x) for x in (HANDOFF, "一，好的", plan.OVER, "（说明：一个文件已改回去。）")] for p in procs], [[0, 0, 1, 1], [1, 1, 1, 1], [1, 1, 1, 1]])
        self.goes_on("三", 3)

    def test_given_to_one_that_refuses_the_rewind(self):
        """The conversation went on as it was, without it, and the line stayed at work for good."""
        self.ask("二")
        self.answered()
        self.assertTrue(self.sb.rewind(self.id)["ok"])
        self.sb._close_line(self.line, "test")
        procs.clear()
        with self.with_it_in_hand("Resume rejected by --resume-drops-turn: more than one turn"):
            self.sb.select_chat(self.id)
            self.line = self.sb.lines[self.id]
            r = self.sb.say(self.id, "三")
            self.assertTrue(until(lambda: len(procs) == 2 and procs[1].asked))
        self.assertEqual((self.heard(), procs[1].told("--resume"), self.line.unread()), ([["三"], ["三"]], "s-1", []))
        self.assertNotIn("--fork-session", procs[1].args)
        self.assertIn("撤回没成功", self.of("notice")[-1]["text"])
        self.goes_on("三", 2)
        self.assertEqual((self.of("done")[-1]["turn"], [e["text"] for e in self.line.turn_log]), (r["turn"], ["二", "三"]))

    def test_what_was_said_before_is_told_once(self):
        """The first one had been told it, too, and by then the last eight turns were other ones."""
        self.id = self.sb.create_chat(provider="deepseek")["line"]
        self.line = self.sb.lines[self.id]
        self.script = [f"好 {i}" for i in range(9)]
        for i in range(9):
            self.sb.say(self.id, f"第 {i} 句")
            self.assertTrue(until(lambda: len(self.line.store.turns) == i + 1 and self.line.store.turns[-1]["status"] == "ok" and self.line.state == IDLE))
        procs.clear()
        self.assertTrue(self.sb.switch_provider("claude", self.id)["ok"])
        self.assertTrue(until(lambda: HANDOFF in self.line.pending_note))
        self.line.pending_note += "\n（说明：一个文件已改回去。）"
        with self.with_it_in_hand():
            self.assertTrue(self.sb.say(self.id, "二")["ok"])
            self.assertTrue(until(lambda: len(procs) == 2 and procs[1].asked))
        told = [p.asked[0] for p in procs]
        self.assertEqual([[t.count(x) for x in (HANDOFF, "第 0 句", "第 1 句", "第 8 句", "（说明：一个文件已改回去。）")] for t in told], [[1, 0, 1, 1, 1]] * 2)
        self.assertEqual([t.rsplit("\n", 1)[-1] for t in told], ["二", "二"])

    def test_begun_and_nothing_takes_its_place(self):
        self.ask("二")
        self.assertTrue(until(lambda: self.line.taken))
        self.away()
        self.assertEqual([(d["status"], d["last"]) for d in self.of("done")][1:], [("error", "程序退出了")])

    def test_no_other_one_can_be_started_just_then(self):
        """The next one that can be is told what was said before."""
        self.away()
        self.falls(lambda args: (.1, NOT_THERE) if "--resume" in args else None)
        real = claude.ClaudeSession.build_env

        def env(session):
            if not session.resume:
                raise OSError("claude.exe 正在更新")
            return real(session)
        with mock.patch.object(claude.ClaudeSession, "build_env", env):
            self.assertEqual((self.sb.say(self.id, "二"), self.line.state), ({"ok": False, "message": GONE}, DEAD))
        self.ask("三")
        self.assertEqual([procs[-1].asked[0].count(x) for x in (HANDOFF, "一，好的")], [1, 1])
        self.goes_on("三")

    def test_begun_after_a_switch(self):
        """It may have done a part of it: the turn ends, and the user is asked to say it again."""
        self.assertTrue(self.sb.switch_provider("deepseek", self.id)["ok"])
        self.assertTrue(self.sb.switch_provider("claude", self.id)["ok"])
        self.ask("二")
        own = self.line.session.proc
        self.assertTrue(until(lambda: self.line.turn_log[-1]["prompt"]))
        own.kill()
        self.assertTrue(until(lambda: self.line.session.proc not in (None, own) and self.line.state == IDLE))
        self.assertEqual(([(d["status"], d["last"]) for d in self.of("done")][1:], procs[-1].asked), ([("error", "程序退出了")], []))
        self.assertIn("请再说一遍", self.of("notice")[-1]["text"])
        self.ask("三")
        self.assertIn("一，好的", procs[-1].asked[0])
        self.goes_on("三", 2)

    def test_stopped_while_it_starts(self):
        """It went out all the same."""
        for stop in (lambda: self.sb.interrupt(self.id), self.sb.stop_all):
            self.away()
            with self.slowly():
                r = self.said_on_the_side()
                stop()
                self.assertEqual(r(), {"ok": False, "message": STOPPED})
                time.sleep(.7)
            self.assertEqual((self.heard(), self.line.state, self.line.sending, len(self.left())), ([[]], IDLE, False, 1))
            self.assertNotIn("强制重启", self.of("notice")[-1]["text"])
            n = len(self.of("done"))
            self.ask("还在吗")
            self.goes_on("还在吗", n)

    def test_stopped_while_it_is_brought_back(self):
        """In the first second or two there is no process yet."""
        for stop in (lambda: self.sb.interrupt(self.id), self.sb.stop_all):
            self.away()
            self.asks_first = .4
            threading.Timer(.15, stop).start()
            self.assertEqual(self.sb.say(self.id, "二"), {"ok": False, "message": STOPPED})
            self.assertEqual((self.heard(), self.line.state, self.line.in_turn), ([[]], IDLE, False))
            self.asks_first, n = .02, len(self.of("done"))
            self.ask("还在吗")
            self.goes_on("还在吗", n)

    def test_stopped_while_codex_makes_its_thread(self):
        made, real = [], self.sb.detect_provider

        class Late(FakeAppServer):
            def __init__(self, args, cwd, env, err=None):
                super().__init__(args, cwd, env)
                made.append(self)

            def send(self, line):
                if json.loads(line).get("method") == "thread/start":
                    threading.Timer(.8, super().send, (line,)).start()
                else:
                    super().send(line)
        self.patch(mock.patch.object(engine_codex, "testing", types.SimpleNamespace(under_test_runner=lambda: False)))
        self.patch(mock.patch.object(engine_codex, "StdioTransport", Late))
        self.sb.detect_provider = lambda pid, cmd="claude", **k: access.AccessStatus(True, "codex_login", "x", "codex.exe", provider="openai") if pid == "openai" else real(pid, cmd, **k)
        for stop in (lambda: self.sb.interrupt(self.id), self.sb.stop_all):
            made.clear()
            self.id = self.sb.create_chat(provider="openai")["line"]
            self.line = self.sb.lines[self.id]
            r = self.said_on_the_side()
            stop()
            self.assertEqual((r(), self.line.engine, self.line.state), ({"ok": False, "message": STOPPED}, "codex", IDLE))
            self.assertTrue(self.sb.say(self.id, "还在吗")["ok"])
            self.assertTrue(until(lambda: self.line.store.turns[-1]["status"] == "ok"))
            self.assertEqual([[m["params"]["input"][0]["text"] for m in s.received if m.get("method") == "turn/start"] for s in made], [["还在吗"]])
        ready = self.line.session._wait_ready
        with mock.patch.object(self.line.session, "_wait_ready", lambda *a: (ready(*a), self.sb.interrupt(self.id))[0]):  # at the last moment
            self.assertEqual(self.sb.say(self.id, "都删掉"), {"ok": False, "message": STOPPED})

    def test_stopped_as_it_goes_out(self):
        """The stop comes after the words then, never before them, when there is nothing to stop yet."""
        session, still = self.line.session, self.line.session._still

        def then(*a):
            still(*a)
            if session._going.locked():
                threading.Thread(target=self.sb.interrupt, args=(self.id,)).start()
                time.sleep(.2)
        with mock.patch.object(session, "_still", then):
            r = self.sb.say(self.id, "都删掉")
        self.assertTrue(until(lambda: len(self.of("done")) > 1))
        self.assertEqual((r["ok"], self.of("done")[-1]["turn"], self.of("done")[-1]["status"], self.line.state), (True, r["turn"], "interrupted", IDLE))

    def test_the_brake_while_another_one_is_started_for_it(self):
        """Its start takes longer than the brake waits. The next model is not told of the sentence as one that was cut off."""
        self.away()
        self.falls(lambda args: (.05, NOT_THERE) if "--resume" in args else None)
        self.asks_first = .8
        got, t = [], threading.Thread(target=lambda: got.append(self.sb.say(self.id, "都删掉")))
        t.start()
        self.assertTrue(until(lambda: self.line.sending and procs and procs[0].poll() is not None))
        time.sleep(.1)
        self.sb.stop_all()
        t.join(20)
        self.assertEqual((got, self.record()[-1]), ([{"ok": False, "message": STOPPED}], ("都删掉", "（没有发出去）", "error")))
        self.assertTrue(until(lambda: self.line.state == IDLE))
        self.assertEqual((sum(len(h) for h in self.heard()), len(self.left())), (0, 1))
        self.asks_first = .02
        self.ask("还在吗")
        self.assertEqual([procs[-1].asked[0].count(x) for x in ("一，好的", "都删掉")], [1, 0])
        self.goes_on("还在吗")

    def test_the_brake_as_it_starts_again_without_the_hook(self):
        """Two were started, and one of them stayed for good."""
        real = Pipe.write

        def no_hook(pipe, s):
            d = json.loads(s)
            if (d.get("request") or {}).get("subtype") == "initialize":
                pipe.proc.tells({"type": "control_response", "response": {"subtype": "error", "request_id": d["request_id"], "error": "unknown"}})
            else:
                real(pipe, s)
        self.away()
        with mock.patch.object(Pipe, "write", no_hook):
            self.line.session.restart()
            self.line.state = IDLE
            self.asks_first = .8
            r = self.said_on_the_side()
            self.sb.stop_all()
            self.assertEqual(r(), {"ok": False, "message": STOPPED})
            self.assertTrue(until(lambda: self.line.state == IDLE))
        self.assertEqual((self.line.session.hooks_unsupported, len(self.left())), (True, 1))

    def test_it_has_gone_and_something_else_holds_on_to_its_output(self):
        """Its end is never heard of."""
        self.line.LAST_LINES, since = .2, time.monotonic()
        self.line.session.proc.gone.set()
        self.assertEqual((self.sb.say(self.id, "二"), self.line.state), ({"ok": False, "message": GONE}, DEAD))
        self.assertLess(time.monotonic() - since, self.line.END_WAIT)
        self.ask("三")
        self.goes_on("三")

    def test_the_new_one_cannot_be_started_without_the_hook_either(self):
        """The thread that said it again ended there, and the page stayed at 思考中."""
        self.away()
        self.falls(lambda args: None)
        with self.with_it_in_hand():
            r = self.sb.say(self.id, "二")
            with mock.patch.object(claude.ClaudeSession, "send", side_effect=PermissionError(13, "claude.exe 正在更新")):
                self.assertTrue(until(lambda: len(self.of("done")) > 1))
        self.assertEqual([(d["turn"], d["status"]) for d in self.of("done")][1:], [(r["turn"], "error")])
        self.assertIn("正在更新", self.of("done")[-1]["last"])

    def test_stopped_while_the_one_that_had_it_is_replaced(self):
        for stop in (lambda: self.sb.interrupt(self.id), self.sb.stop_all):
            self.away()
            n = len(self.of("done"))
            with self.with_it_in_hand():
                r = self.sb.say(self.id, "二")
                self.asks_first = .5
                self.assertTrue(until(lambda: procs[0].poll() is not None))
                time.sleep(.15)
                stop()
                self.assertTrue(until(lambda: len(self.of("done")) > n and self.line.state == IDLE))
            self.asks_first = .02
            self.assertEqual([(d["turn"], d["status"], d["last"]) for d in self.of("done")][n:], [(r["turn"], "interrupted", STOPPED)])
            self.assertEqual((self.heard(), self.line.in_turn), ([["二"], []], False))
            n = len(self.of("done"))
            self.ask("还在吗")
            self.assertEqual(procs[-1].asked[0].count("一，好的"), 1)
            self.goes_on("还在吗", n)

    def test_said_while_a_record_nudge_is_on_its_way(self):
        """The answer to that one was taken for the sentence's; and with a stop the line stayed at work for good."""
        for stopped in (False, True):
            with self.slowly():
                self.line.session.restart()
                nudged = []
                t = threading.Thread(target=lambda: nudged.append(self.line.nudge("记一条")))
                t.start()
                self.assertTrue(until(lambda: self.line.quiet))
                got, s = [], threading.Thread(target=lambda: got.append(self.sb.say(self.id, "二")))
                s.start()
                time.sleep(.15)
                if stopped:
                    self.sb.interrupt(self.id)
                    s.join(5)
                    t.join(5)
                    self.assertEqual((nudged, got, self.line.state, self.line.in_turn), ([False], [{"ok": False, "message": STOPPED}], IDLE, False))
                    continue
                self.assertTrue(until(lambda: self.line.session.proc.asked == ["记一条"]))
                self.line.session.proc.answers("记好了")
                s.join(5)
                self.assertEqual((nudged, got[0]["ok"], self.line.session.proc.asked), ([True], True, ["记一条", "二"]))
            self.answered("二，好的")
            self.assertEqual([(d["turn"], d["status"]) for d in self.of("done") if not d.get("quiet")][1:], [(got[0]["turn"], "ok")])
            self.assertEqual(self.record()[-1], ("二", "二，好的", "ok"))

    def test_stopped_while_a_new_one_takes_its_place(self):
        self.away()
        self.asks_first = .4
        self.falls(lambda args: (.3, NOT_THERE) if "--resume" in args else None)
        got, t = [], threading.Thread(target=lambda: got.append(self.sb.say(self.id, "二")))
        t.start()
        self.assertTrue(until(lambda: self.line.sending and procs and procs[0].poll() is not None))
        self.sb.interrupt(self.id)
        t.join(20)
        self.assertTrue(until(lambda: self.line.state == IDLE))
        self.assertEqual((got, self.heard(), self.line.sending), ([{"ok": False, "message": STOPPED}], [[], []], False))

    def test_what_the_service_said_itself(self):
        """The process goes at a turn of the service's own, or after an answer that ends with a question: nobody waits for an answer."""
        self.sb.interrupt(self.id)  # (a stop from before does not keep it back)
        self.line.nudge("记一条")
        self.assertTrue(until(lambda: len(self.line.session.proc.asked) == 2))
        self.away()
        self.ask("二")
        self.answered("二，要接着做吗？")
        self.assertEqual(self.line.state, "waiting")
        self.away()
        self.assertEqual((len(self.of("done")), [t[2] for t in self.record()]), (2, ["ok", "ok"]))

    def test_no_sentence_is_lost_or_sent_twice(self, seed=20261226, days=30):
        """Processes that go at any moment, before the hook is in place, or with the words in hand; a rewind that is refused; a stop, other
        picks and a record nudge meanwhile. A sentence that was taken is begun by one process, or its turn ends with an error; one that was
        not is begun by none. A new conversation is told what was said and answered before."""
        rnd, begun, untold, real = random.Random(seed), [], [], Pipe.write
        no_rewind = lambda args: any(a.startswith("--resume-drops-turn") for a in args) and "Resume rejected by --resume-drops-turn: more than one turn"

        def write(pipe, s):
            d, p = json.loads(s), pipe.proc
            if d["type"] != "user":
                if (d.get("request") or {}).get("subtype") != "interrupt" or p.at_work.acquire(blocking=False):
                    real(pipe, s)
                return
            p.knows = getattr(p, "knows", "--resume" in p.args or bool(p.asked)) or HANDOFF in d["message"]["content"]
            if d["message"]["content"].endswith("句"):
                if not p.knows and any(t["status"] == "ok" for t in self.line.store.handed_on()):
                    untold.append(d["message"]["content"])
                p.knows = True
            if not Falling.fails(p.args) or rnd.random() < .5:
                begun.append(d["message"]["content"])
                p.at_work.release()
                real(pipe, s)
                threading.Timer(.03, lambda: p.at_work.acquire(blocking=False) and p.answers()).start()
            else:  # it goes with the words in hand
                threading.Timer(.01, lambda: (p.err.put((no_rewind(p.args) or NOT_THERE) + "\n"), p.kill())).start()

        def how(args):
            if rnd.random() < .45:
                return rnd.choice((.0, .01, .03, .08)), no_rewind(args) or (rnd.choice((NOT_THERE, "error: no")) if "--resume" in args else "error: no")
        self.patch(mock.patch.object(Pipe, "write", write))
        told = []
        for i in range(days):
            self.asks_first = rnd.choice((0, .01, .05))
            if rnd.random() < .3 and self.line.state == IDLE:
                self.sb.rewind(self.id)
            if rnd.random() < .6 and self.line.state != DEAD:
                own = self.line.session.proc
                own.kill()  # one that never had a message is taken for one that could not go on with the conversation: another takes its place
                self.assertTrue(until(lambda: self.line.state == DEAD or self.line.state == IDLE and self.line.session.proc not in (None, own)))
                if rnd.random() < .3:
                    self.line.session.fork_at = ("a1", "p1")
            other = rnd.choice((lambda: None, lambda: self.line.nudge("记一条"), lambda: self.sb.interrupt(self.id), self.sb.stop_all, lambda: self.pick(rnd.choice(("浅", "中", "深"))),
                                lambda: self.sb.choose_model(self.id, rnd.choice(("opus", "sonnet")))))
            t = threading.Timer(rnd.choice((0, .02, .06, .1)), other)
            begun.clear()
            self.falls(how)
            t.start()
            words = f"第 {i} 句"
            r = self.sb.say(self.id, words)
            t.join(20)
            self.falls(lambda args: None)
            still = lambda: self.line.sending or self.line._ending or self.line._running is not None or self.line.state not in (IDLE, DEAD)
            self.assertFalse(until(lambda: not still()) and still(), (i, r, self.line.state))
            until(lambda: not r["ok"] or any(d["turn"] == r["turn"] for d in self.of("done")), 5)
            ends = [d["status"] for d in self.of("done") if r["ok"] and d["turn"] == r["turn"]]
            n = sum(x.endswith(words) for x in begun)
            told.append((r["ok"], n, ends))
            self.assertIn(told[-1], ((True, 1, ["ok"]), (True, 1, ["interrupted"]), (True, 0, ["error"]), (True, 0, ["interrupted"]), (False, 0, [])),
                          (i, r, self.events[-14:]))
            self.assertNotIn("running", [t["status"] for t in self.line.store.turns], i)
            self.assertEqual(untold, [], i)
        self.assertGreater(len({x[0] for x in told}), 1)


if __name__ == "__main__":
    unittest.main()
