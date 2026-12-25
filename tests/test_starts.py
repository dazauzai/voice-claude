"""Claude Code is started again for another model, another depth, a rewind, after the emergency brake: one start at a time, a sentence
waits for it, and in the end one process is left, with what was picked last. All real but the process (Proc)."""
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
from tests.test_plan import only_fixture
from tests.test_tool_gate import hook
from voiceclaude import access, claude, native_api as api, relay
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


class StartTests(only_fixture(tcv.Case)):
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


if __name__ == "__main__":
    unittest.main()
