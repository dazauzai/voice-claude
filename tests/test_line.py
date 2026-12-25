import threading
import time
import unittest
from unittest import mock

from voiceclaude import line as linemod
from voiceclaude.line import CLOSED, DEAD, IDLE, WAITING, WORKING, Line


class FakeSession:
    def __init__(self, line, resume):
        self.line, self.resume = line, resume
        self.sent, self.calls = [], []

    ready_on_start = True

    def start(self):
        self.calls.append("start")
        if self.ready_on_start:
            self.line.on_session("ready", {"session_id": "s-new"})

    def send(self, text):
        self.sent.append(text)

    def interrupt(self):
        self.calls.append("interrupt")

    def close(self):
        self.calls.append("close")

    def kill(self):
        self.calls.append("kill")

    def restart(self, model=None):
        self.calls.append("restart")


class SlowToStop:
    """A model that needs a moment to stop, as the real ones do."""

    def __init__(self, line, resume):
        self.line, self.sent, self.turn_active = line, [], False

    def start(self):
        self.line.on_session("ready", {"session_id": "s"})

    def send(self, text):
        self.turn_active = True
        self.sent.append(text)

    def interrupt(self):
        threading.Timer(0.2, self.ends, args=("说到一半", "interrupted")).start()

    def ends(self, text, status="ok"):
        self.line.on_session("text", text)
        self.turn_active = False
        self.line.on_session("done", {"status": status, "message": text})


class OneAfterAnotherTests(unittest.TestCase):
    def setUp(self):
        self.events, self.on_done = [], None

        def on_event(i, kind, data):
            self.events.append((kind, self.line.turn_log[-1]["turn"] if self.line.turn_log else "", data.get("status"), bool(data.get("quiet"))))
            if kind == "done" and self.on_done:
                self.on_done(data)
        self.line = Line(self._testMethodName, "Atlas", "E:/Atlas", "project", SlowToStop, on_event)
        self.line.start()

    def dones(self):
        return [e[1:] for e in self.events if e[0] == "done"]

    def test_what_still_comes_of_a_stopped_turn_is_its_own(self):
        self.line.say("第一句", "t1")
        self.line.interrupt()
        self.line.say("第二句", "t2")
        self.assertEqual(self.dones(), [("t1", "interrupted", False)])
        self.assertEqual((self.line.state, self.line.reply, self.line.in_turn, self.line.keep_alive), (WORKING, "", True, True))
        self.line.session.ends("答二")
        self.assertEqual((self.dones()[1:], self.line.state, self.line.reply), ([("t2", "ok", False)], IDLE, "答二"))
        self.assertEqual([t["assistant"] for t in self.line.store.turns], ["说到一半", "答二"])

    def test_two_sentences_at_once_go_one_after_the_other(self):
        self.line.say("一", "t1")
        said = [threading.Thread(target=self.line.say, args=(w, t)) for w, t in (("二", "t2"), ("三", "t3"))]
        for t in said:
            t.start()
        for n in (1, 2, 3):
            end = time.monotonic() + 5
            while len(self.line.session.sent) < n and time.monotonic() < end:
                time.sleep(0.005)
            time.sleep(0.05)
            self.assertEqual(len(self.line.session.sent), n)
            self.line.session.ends(f"答{n}")
        for t in said:
            t.join(5)
        self.assertEqual([t for t, _, _ in self.dones()], [e["turn"] for e in self.line.turn_log])

    def test_a_turn_of_the_services_own_begun_at_the_end_of_yours(self):
        self.on_done = lambda d: None if d.get("quiet") else self.line.nudge("记一条")  # a record nudge before a switch
        self.line.say("一", "t1")
        self.line.session.ends("答一")
        self.assertEqual((self.line.session.sent, self.line.quiet), (["一", "记一条"], True))
        self.on_done = None
        said = threading.Thread(target=self.line.say, args=("二", "t2"))
        said.start()
        time.sleep(0.05)
        self.assertEqual(len(self.line.session.sent), 2)  # it waits for that turn
        self.line.session.ends("（记好了）")
        said.join(5)
        self.assertEqual((self.line.session.sent[-1], self.line.state, self.line.quiet), ("二", WORKING, False))
        self.assertEqual(self.dones(), [("t1", "ok", False), ("t1", "ok", True)])

    def test_stopped_while_it_waits_for_the_last_turn(self):
        self.line.say("一", "t1")
        self.line.session.interrupt = lambda: None  # this one takes its time
        why = []

        def say():
            try:
                self.line.say("二", "t2")
            except RuntimeError as e:
                why.append(str(e))
        said = threading.Thread(target=say)
        said.start()
        time.sleep(0.05)
        self.line.interrupt()
        said.join(5)
        self.assertEqual((why, self.line.session.sent, [e["turn"] for e in self.line.turn_log]), (["停了，这句没有发出去"], ["一"], ["t1"]))
        self.assertTrue(self.line.in_turn)  # the first one still is
        self.line.session.ends("")
        self.assertFalse(self.line.in_turn)
        self.line.say("三", "t3")
        self.assertEqual(self.line.session.sent, ["一", "三"])

    def test_a_sentence_and_a_new_start_at_the_same_moment(self):
        with self.line._life:  # the sentence is just about to go out
            said = threading.Thread(target=self.line.say, args=("一", "t1"))
            said.start()
            time.sleep(0.05)
            self.line.state = "starting"
        time.sleep(0.05)
        self.assertEqual((self.line.session.sent, said.is_alive()), ([], True))
        self.line.state = "idle"
        said.join(5)
        self.assertEqual((self.line.session.sent, self.line.state), (["一"], "working"))
        self.line.session.ends("")
        self.line.END_WAIT, self.line.state = 0.05, "starting"
        with self.assertRaisesRegex(RuntimeError, "还没有启动好"):
            self.line.say("二", "t2")
        self.assertEqual((self.line.session.sent, self.line.state, self.line.in_turn), (["一"], "starting", False))

    def test_a_turn_that_never_ends_does_not_hold_the_next_sentence_for_good(self):
        self.line.END_WAIT = 0.05
        self.line.say("一", "t1")
        self.line.say("二", "t2")
        self.assertEqual(self.line.session.sent, ["一", "二"])


class SayRollbackTests(unittest.TestCase):
    def test_an_exit_during_turn_start_leaves_the_line_dead(self):
        """The app-server exits while starting the turn: the line is DEAD (so the next words reconnect it); the turn's
        late error must not make it IDLE with no process behind it. Either say() tells it, or whoever hears of the exit."""
        for at_once in (True, False):
            with self.subTest(at_once=at_once):
                self._exit_during_turn_start(at_once)

    def _exit_during_turn_start(self, at_once):
        import sys
        from pathlib import Path as P
        sys.path.insert(0, str(P(__file__).parent))
        from test_engine_codex import FakeAppServer, wait_for
        from voiceclaude import config
        from voiceclaude.engine_codex import CodexSession
        script = {}
        events = []

        def factory(ln, resume):
            return CodexSession(config.Config(), "x", ln.on_session, line_id=ln.id, exe=r"C:\codex\codex.exe",
                                transport_factory=lambda a, c, e: FakeAppServer(a, c, e, script))
        line = Line("l9", "Atlas", ".", "project", factory, lambda i, k, d: events.append((k, d)))
        line.start()
        self.assertTrue(wait_for(lambda: line.session.ready.is_set()))
        script["turn_dies"] = True
        go, send, start = threading.Event(), line.session.send, line.session._start_turn
        line.session._start_turn = lambda *a: (go.wait(5), start(*a))
        if at_once:  # it is gone before the sentence counts as sent
            line.session.send = lambda text: (send(text), go.set(), wait_for(lambda: line.state == DEAD))
            with self.assertRaisesRegex(RuntimeError, "没有发出去"):
                line.say("把 build 目录删掉", "t1")
        else:
            line.say("把 build 目录删掉", "t1")
            go.set()
        self.assertTrue(wait_for(lambda: line.state == DEAD))
        time.sleep(0.3)
        self.assertEqual(line.state, DEAD)
        self.assertEqual([(d["busy"], d.get("on_way", False)) for k, d in events if k == "dead"], [(True, at_once)])
        line.on_session("done", {"status": "error", "message": "late"})  # however late it comes
        self.assertEqual(line.state, DEAD)
        line.session.close()

    def test_a_refused_send_never_undoes_a_later_say(self):
        """The first sentence's send fails only after the line said something else meanwhile (a reconnect resent it):
        the rollback leaves that later say's state and words alone."""
        line = Line("l1", "Atlas", "E:/Atlas", "project", FakeSession, lambda i, k, d: None)
        line.start()
        real_send = line.session.send

        def later_say_then_fail(text):
            line.session.send = real_send
            line.say("又说了一句", "t2")
            raise RuntimeError("Codex 重新启动过，这句没有发出去，请再说一遍")
        line.session.send = later_say_then_fail
        with self.assertRaises(RuntimeError):
            line.say("第一句", "t1")
        self.assertEqual((line.state, line.last_said, [e["turn"] for e in line.turn_log]), (WORKING, "又说了一句", ["t2"]))

    def test_a_refused_send_keeps_a_death_that_happened_meanwhile(self):
        """The Codex app-server died while the sentence waited for it: the line is DEAD (so the next words reconnect it),
        and the rollback must not put it back to IDLE."""
        events = []
        line = Line("l1", "Atlas", "E:/Atlas", "project", FakeSession, lambda i, k, d: events.append((k, d)))
        line.start()
        line.say("一", "t1")
        line.on_session("done", {"status": "ok", "message": "好。"})

        def dies_then_refuses(text):
            line.on_session("exit", 1)
            raise RuntimeError("Codex 已关闭")
        line.session.send = dies_then_refuses
        with self.assertRaises(RuntimeError):
            line.say("二", "t2")
        self.assertEqual(line.state, DEAD)
        self.assertEqual(([e["turn"] for e in line.turn_log], line.last_said), (["t1"], "一"))


class TurnLogTests(unittest.TestCase):
    def test_each_user_turn_keeps_the_engine_ids_and_the_files_it_changed(self):
        events = []
        line = Line("l1", "Atlas", "E:/Atlas", "project", FakeSession, lambda i, k, d: events.append((k, d)))
        line.start()
        line.say("改一下", "t1")
        line.on_session("mark", {"prompt": "p1", "last": "p1"})
        line.on_session("tool", {"name": "Write", "input": {"file_path": "a.txt"}})
        line.on_session("mark", {"last": "a1"})
        line.on_session("tool", {"name": "Edit", "input": {"file_path": "x、y", "files": ["x", "y"]}})  # Codex's file change
        line.on_session("tool", {"name": "Bash", "input": {"command": "ls"}})
        line.on_session("mark", {"prompt": "late", "codex_turn": "turn-1"})  # a prompt id is never replaced
        e = line.turn_log[-1]
        self.assertEqual((e["turn"], e["text"], e["prompt"], e["last"], e["codex_turn"]), ("t1", "改一下", "p1", "a1", "turn-1"))
        self.assertEqual(e["files"], {"a.txt", "x", "y"})
        self.assertEqual(e["created"], {"a.txt", "x", "y"})  # none of them existed when the tool was called
        line.say("二")
        self.assertTrue(line.turn_log[-1]["turn"].startswith("t"))
        line.start()  # a new process: the earlier turns are not known to it
        self.assertEqual((line.turn_log, line.log_from_start), ([], True))
        line.start("saved")  # a resumed conversation: the record does not reach its start
        self.assertFalse(line.log_from_start)
        line.start()
        for i in range(201):
            line.say(str(i))
        self.assertEqual((len(line.turn_log), line.log_from_start), (200, False))  # trimmed: no longer from the start


class LineTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.clock = [100.0]
        self.line = Line("l1", "Atlas", "E:/Atlas", "project", FakeSession, lambda i, k, d: self.events.append((i, k, d)),
                         now=lambda: self.clock[0])
        self.line.start(resume="s-9")

    def test_state_transitions(self):
        self.assertEqual(self.line.state, IDLE)
        self.assertEqual(self.line.session.resume, "s-9")
        self.line.say("hi")
        self.assertEqual(self.line.state, WORKING)
        self.assertTrue(self.line.busy and self.line.keep_alive)
        self.line.on_session("text", "好的，")
        self.line.on_session("text", "做完了。")
        self.line.on_session("done", {"status": "ok", "message": "好的，做完了。"})
        self.assertEqual(self.line.state, IDLE)
        self.assertEqual(self.events[-1][1:], ("done", {"status": "ok", "last": "好的，做完了", "kind": "report"}))
        self.assertEqual(self.line.mailbox[-1]["kind"], "report")
        self.line.on_session("exit", 1)
        self.assertEqual(self.line.state, DEAD)
        self.assertEqual(self.events[-1][1:], ("dead", {"code": 1, "busy": False}))  # it was idle

    def test_a_turn_that_failed_says_why_from_the_first_word(self):
        why = "stream closed: is the proxy running? (10054; retried 5 times)\n  see the log"
        self.line.say("hi")
        self.line.on_session("text", "先看一下。")
        self.line.on_session("done", {"status": "error", "message": why})
        said = "stream closed: is the proxy running? (10054; retried 5 times) see the log"
        kept = self.line.store.turns[-1]
        self.assertEqual((kept["assistant"], kept["status"], kept["why"]), ("先看一下。", "error", said))
        self.assertEqual(self.events[-1][1:], ("done", {"status": "error", "last": said, "kind": "error", "why": said}))
        self.assertEqual(self.line.mailbox[-1]["text"], "出错了：" + said)
        self.line.say("hi")
        self.line.on_session("done", {"status": "error", "message": "x" * 5000})
        self.assertEqual(len(self.events[-1][2]["why"]), 301)

    def test_a_failed_turn_without_a_reason_repeats_only_its_last_words(self):
        for message in ("", "先看一下。再改。"):  # Claude Code sends the answer itself again
            self.line.say("hi")
            self.line.on_session("text", "先看一下。再改。")
            self.line.on_session("done", {"status": "error", "message": message})
            self.assertEqual(self.events[-1][1:], ("done", {"status": "error", "last": "再改", "kind": "error"}))
            self.assertEqual(self.line.mailbox[-1]["text"], "出错了：再改")

    def test_exit_mid_turn_says_so_and_remembers_the_words(self):
        self.assertEqual((self.line.started_resume, self.line.ready_seen), ("s-9", True))  # this fake reports ready at once
        self.line.say("打开记事本")
        self.line.on_session("exit", 1)
        self.assertEqual(self.events[-1][1:], ("dead", {"code": 1, "busy": True}))
        self.assertEqual(self.line.last_said, "打开记事本")

    def test_nobody_waits_for_a_turn_that_is_over_or_the_services_own(self):
        """They were taken for a sentence without an answer: the last one was said again to the new process, or got an error."""
        self.line.say("q")
        self.line.on_session("text", "接着做吗？")
        self.line.on_session("done", {"status": "ok", "message": "接着做吗？"})
        self.assertEqual(self.line.state, WAITING)
        self.line.on_session("exit", 1)
        self.assertEqual(self.events[-1][1:], ("dead", {"code": 1, "busy": False}))
        self.line.start()
        self.assertTrue(self.line.nudge("记一条"))
        self.line.on_session("exit", 1)
        self.assertEqual((self.events[-1][1:], self.line.quiet), (("dead", {"code": 1, "busy": False}), False))
        self.line.start()
        self.line.say("删掉它")
        self.line.state = WAITING  # it asks in the middle of it
        self.line.on_session("exit", 1)
        self.assertEqual(self.events[-1][1:], ("dead", {"code": 1, "busy": True}))

    def test_a_line_whose_program_is_gone_takes_no_words(self):
        self.line.say("一")
        self.line.on_session("exit", 1)
        sent = list(self.line.session.sent)
        self.assertRaisesRegex(RuntimeError, "没有发出去", self.line.say, "二")
        self.line.close()
        self.assertRaises(RuntimeError, self.line.say, "三")
        self.assertEqual((self.line.state, self.line.session.sent, self.line.sending), (CLOSED, sent, False))

    def test_a_nudge_that_does_not_get_there(self):
        def goes(text):
            self.line.on_session("exit", 1)
            self.line.state = IDLE  # another one has taken its place
            said.append(self.line.say("你好"))
            raise RuntimeError("")
        said, send = [], self.line.session.send
        with mock.patch.object(self.line.session, "send", lambda text: goes(text) if text == "记一条" else send(text)):
            self.assertFalse(self.line.nudge("记一条"))
        self.assertEqual((said, self.line.state, self.line.quiet), ([True], WORKING, False))  # your turn goes on

    def test_done_classification(self):
        self.assertEqual(linemod.classify_done("ok", "跑完了。"), "report")
        self.assertEqual(linemod.classify_done("ok", "要不要我继续？"), "needs_you")
        self.assertEqual(linemod.classify_done("ok", "Continue?"), "needs_you")
        self.assertEqual(linemod.classify_done("error", "x"), "error")
        self.assertIsNone(linemod.classify_done("interrupted", "x"))
        self.line.say("q")
        self.line.on_session("done", {"status": "ok", "message": "第一步好了。第二步要不要做？"})
        self.assertEqual(self.line.state, WAITING)
        self.assertEqual(self.line.unread()[0]["text"], "第二步要不要做")

    def test_return_summary_and_keep_alive(self):
        self.assertEqual(self.line.summary_for_return(), "")
        self.line.say("a")
        self.line.on_session("done", {"status": "ok", "message": "第一件做完了。"})
        self.assertEqual(self.line.summary_for_return(), "你不在的时候，Atlas说：第一件做完了")
        self.line.say("b")
        self.line.on_session("done", {"status": "ok", "message": "第二件也做完了。"})
        self.assertIn("有 2 条消息，最后一条：第二件也做完了", self.line.summary_for_return())
        self.assertTrue(self.line.keep_alive)  # unread mail protects the line from eviction
        self.line.mark_read()
        self.assertFalse(self.line.keep_alive)
        self.assertEqual(self.line.summary_for_return(), "")

    def test_usable_before_claude_reports_ready(self):
        """Claude Code's init event only comes after the first message, so a line must accept words at once."""
        FakeSession.ready_on_start = False
        try:
            line = Line("l2", "Atlas", "E:/Atlas", "project", FakeSession, lambda i, k, d: self.events.append((i, k, d)))
            line.start()
            self.assertEqual(line.state, IDLE)
            self.assertTrue(line.say("第一句"))
            self.assertEqual(line.session.sent, ["第一句"])
            self.assertEqual(line.state, WORKING)
            line.on_session("ready", {"session_id": "s"})
            self.assertEqual(self.events[-1], ("l2", "ready", {"session_id": "s", "first": True}))
            line.on_session("ready", {"session_id": "s"})
            self.assertEqual(self.events[-1][2]["first"], False)
        finally:
            FakeSession.ready_on_start = True

    def test_closed_while_it_opens(self):
        """Its conversation is deleted, or the program ends, while the login is looked for, or its process starts: none is left behind."""
        for when in ("login", "process"):
            made, there, go = [], threading.Event(), threading.Event()

            def takes_a_while(at):
                if at == when:
                    there.set()
                    go.wait(5)

            class Slow(FakeSession):
                def start(self):
                    takes_a_while("process")
                    super().start()

            def factory(line, resume):
                takes_a_while("login")
                made.append(Slow(line, resume))
                return made[-1]
            with self.subTest(when):
                line = Line("l2", "Atlas", "E:/Atlas", "project", factory, lambda i, k, d: None)
                opens = threading.Thread(target=line.start, daemon=True)
                opens.start()
                self.assertTrue(there.wait(5))
                line.close()
                go.set()
                opens.join(5)
                self.assertEqual((line.state, made[0].calls), (CLOSED, [] if when == "login" else ["close", "start", "close"]))
                line.start()  # (one that is opened again)
                self.assertEqual((line.state, made[1].calls), (IDLE, ["start"]))

    def test_interrupted_turn_leaves_no_mail(self):
        self.line.say("a")
        self.line.on_session("done", {"status": "interrupted", "message": ""})
        self.assertEqual(self.line.mailbox, [])
        self.assertEqual(self.line.state, IDLE)

    def test_kill_and_resume_and_tool_detail(self):
        self.line.kill_and_resume()
        self.assertEqual(self.line.session.calls[-2:], ["kill", "restart"])
        self.line.on_session("tool", {"name": "mcp__desktop__open_app", "input": {"name": "记事本"}})
        self.assertEqual(self.events[-1][2], {"name": "mcp__desktop__open_app", "detail": "记事本", "input": {"name": "记事本"}})
        self.clock[0] = 130.0
        self.line.say("x")
        self.clock[0] = 142.0
        self.assertIn("在干活（12 秒）", self.line.status_text())


if __name__ == "__main__":
    unittest.main()
