"""What a model thinks and how deep it does (depths.py): every engine tells it, the page shows it while it lasts, the turn keeps it, and
it is for the user's eyes only: not read out, not handed on, not found, not exported. How deep is picked per conversation."""
from __future__ import annotations

import json
import queue
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import test_engine_codex as tcx
from tests import test_engine_native as ten
from tests import test_switchboard as tsb
from tests import test_workbench as twb
from tests import test_conversations as tcv
from tests.test_engine_native import call, says, tools
from tests.test_plan import only_fixture
from voiceclaude import access, config, depths, engine_native as en, mcp_server, native_api as api, past, session_store, text
from voiceclaude.claude import ClaudeSession
from voiceclaude.engine_codex import CodexSession
from voiceclaude.switchboard import MANAGER

DEEPSEEK, KIMI, CODEX, CLAUDE = ("off", "low", "high", "max"), ("low", "high", "max"), ("low", "medium", "high", "xhigh"), ("low", "medium", "high", "xhigh", "max")


class DepthTests(unittest.TestCase):
    def test_what_can_be_picked(self):
        cfg = config.Config()
        for want, *where in ((DEEPSEEK, "native", "deepseek", "deepseek-flash"), (KIMI, "native", "kimi", "kimi-k3.1-pro"), ((), "native", "kimi", "kimi-k2-turbo"),
                             (CLAUDE, "native", "openai", "gpt-6.1-sol"), (CODEX, "codex", "openai", "gpt-6.1-sol"), (CLAUDE, "claude", "claude", "opus"),
                             ((), "claude", "deepseek", "deepseek-flash")):
            self.assertEqual(depths.levels(*where, cfg), want, where)
            self.assertLessEqual(set(want), set(depths.NAMES))
            self.assertEqual(list(want), sorted(want, key=depths.ORDER.index))
        cfg.providers = {"deepseek": {"extra_body": {"reasoning_effort": "max"}}, "kimi": {"extra_body": {"temperature": 1}}}
        self.assertEqual((depths.levels("native", "deepseek", "deepseek-flash", cfg), depths.levels("native", "kimi", "kimi-k3", cfg)), ((), KIMI))  # settled in the file

    def test_a_level_a_vendor_does_not_have(self):
        for some, want in ((DEEPSEEK, "off low high high high max"), (KIMI, "low low high high high max"), (CODEX, "low low medium high xhigh xhigh"),
                           (CLAUDE, "low low medium high xhigh max")):
            self.assertEqual([depths.nearest(k, some) for k in depths.ORDER], want.split())
        self.assertEqual([depths.nearest(k, DEEPSEEK) for k in ("none", "minimal", " Max ", "ultra", "", "深")], ["off", "low", "max", "max", "", ""])
        self.assertEqual(depths.nearest("low", ()), "")

    def test_what_somebody_means(self):
        for said, some, now, want in (("深一点", DEEPSEEK, "low", "high"), ("再深一点。", DEEPSEEK, "high", "max"), ("深一点", DEEPSEEK, "max", "max"), ("浅一点", DEEPSEEK, "low", "off"),
                                      ("浅一点", KIMI, "low", "low"), ("深一点", CODEX, "", "xhigh"), ("思考：很深", CLAUDE, "low", "xhigh"), ("最深", CODEX, "low", ""),
                                      ("不思考", DEEPSEEK, "max", "off"), ("关掉", DEEPSEEK, "low", "off"), ("不思考", KIMI, "max", "low"), ("关掉", CODEX, "high", "low"), ("HIGH", KIMI, "low", "high"), ("off", DEEPSEEK, "low", "off"),
                                      ("深度思考", DEEPSEEK, "low", "high"), ("深度思考", DEEPSEEK, "max", "max"), ("打开", DEEPSEEK, "off", "high"), ("打开", DEEPSEEK, "low", "low"),
                                      ("中", DEEPSEEK, "low", ""), ("随便", DEEPSEEK, "low", ""), ("", DEEPSEEK, "low", "")):
            self.assertEqual(depths.meant(said, some, now), want, (said, some, now))
        for some in (DEEPSEEK, KIMI, CODEX, CLAUDE):  # every name leads to its level, whatever there is
            self.assertEqual([depths.meant(n, some, "low") for n in depths.named(some).split("、")], list(some))

    def test_what_the_file_says(self):
        cfg = config.Config()
        cfg.effort, cfg.manager_effort, cfg.providers = " High", "medium", {"deepseek": {"thinking": False}}
        self.assertEqual([depths.configured("native", "deepseek", cfg), depths.configured("native", "kimi", cfg), depths.configured("codex", "openai", cfg),
                          depths.configured("claude", "claude", cfg, manager=True)], ["off", "high", "high", "medium"])
        cfg.effort = ""
        self.assertEqual(depths.configured("native", "kimi", cfg), "")


class Ear(list):
    """Who hears an answer, and more than its words."""

    def __call__(self, words):
        self.append(words)

    def thought(self, piece):
        self.append(("thinks", piece))

    def writing(self, name, chars):
        self.append((name, chars))


def delta(**kw):
    return ("data: " + json.dumps({"choices": [{"delta": kw}]}) + "\n").encode()


class StreamTests(unittest.TestCase):
    def parse(self, *chunks, ear=None):
        q, ear = queue.Queue(), Ear() if ear is None else ear
        for c in (*chunks, b"data: [DONE]\n", None):
            q.put(c)
        r = api.parse_stream(q, ear, threading.Event())
        return r, ear

    def test_thoughts_come_as_they_are_thought(self):
        r, ear = self.parse(delta(reasoning_content="先"), delta(reasoning_content="看看"), delta(reasoning_content="", content="好"), delta(content="。"))
        self.assertEqual((ear, r["reasoning"]), ([("thinks", "先"), ("thinks", "看看"), ("thinks", ""), "好", "。"], "先看看"))

    def test_and_end_with_a_call_which_is_heard_being_written(self):
        def part(**f):
            return delta(tool_calls=[{"index": 0, "id": "c1", "function": f}])
        _, ear = self.parse(delta(reasoning_content="写吧"), part(name="write_file", arguments=""), part(arguments='{"path": '), part(arguments='"a.md"}'))
        self.assertEqual(ear, [("thinks", "写吧"), ("thinks", ""), ("write_file", 0), ("write_file", 9), ("write_file", 16)])

    def test_who_only_wants_the_words_gets_them(self):
        words = []
        self.parse(delta(reasoning_content="想"), delta(content="好"), ear=words.append)
        self.assertEqual(words, ["好"])

    def test_a_connection_that_went_in_the_middle_of_a_thought(self):
        ear, ends = Ear(), [api.ApiError(0, "断了"), None]
        ends[0].reasoning = "想到一"

        def ask(messages, say):
            end = ends.pop(0)
            for p in ("想到", "一") if end else ("想", "完", ""):
                say.thought(p)
            if end:
                raise end
            say("好。")
            return says("好。", reasoning="想完")
        r = api.answer(ask, [{"role": "user", "content": "问"}], [], ear, threading.Event(), (0.01,), lambda s: None)
        self.assertEqual([x[1] if isinstance(x, tuple) else x for x in ear], ["想到", "一", "\n\n", "想", "完", "", "好。"])
        self.assertEqual(r["reasoning"], "想完")

    def test_an_answer_that_is_taken_up_where_it_broke_off(self):
        """Its second half belongs right behind the first, be it in the middle of a word: no thought between them."""
        ear, ends = Ear(), [api.ApiError(0, "断了"), None]

        def ask(messages, say):
            end = ends.pop(0)
            for p in ("想", ""):
                say.thought(p)
            say("一共有三" if end else "个文件。")
            if end:
                raise end
            return says("个文件。", reasoning="想")
        r = api.answer(ask, [{"role": "user", "content": "问"}], [], ear, threading.Event(), (0.01,), lambda s: None)
        self.assertEqual((r["content"], ear), ("一共有三个文件。", [("thinks", "想"), ("thinks", ""), "一共有三", "个文件。"]))

    def test_deepseek_gets_a_thought_with_every_call(self):
        a, b, c = {"role": "user", "content": "x"}, {"role": "assistant", "content": "", "tool_calls": [{}]}, {"role": "assistant", "tool_calls": [{}], "reasoning_content": "想"}
        self.assertEqual(api.thoughts_back([a, b, c, {"role": "assistant", "content": "好"}]), [a, {**b, "reasoning_content": ""}, c, {"role": "assistant", "content": "好"}])
        self.assertNotIn("reasoning_content", b)  # what is kept stays as it was


class EngineTests(ten.Case):
    """engine_native.py"""

    def thinks(self, step, *pieces):
        def go(say, stop):
            for p in pieces:
                api.heard(say, "thought")(p)
            return step
        return go

    def told(self):
        return [(k, d["text"] if k == "thought" else d) for k, d in self.events if k in ("thought", "text", "tool")]

    def test_told_before_what_came_of_it(self):
        self.turn("看看", self.thinks(tools(call("list_dir", path=".")), "先列", "一下"), self.thinks(says("空的。"), "没有东西", ""))
        self.assertEqual([k if k == "tool" else (k, d) for k, d in self.told()], [("thought", "先列"), ("thought", "一下"), ("thought", ""), "tool", ("thought", "没有东西"),
                                                                                  ("thought", ""), ("text", "空的。")])
        self.assertEqual([d["done"] for d in self.of("thought")], [False, False, True, False, True])

    def test_an_empty_line_is_no_words(self):
        """Some send one before a call: what it thought still goes into that step. Before words it goes with them."""
        for pieces, want in ((("\n", "\n"), []), (("\n", "\n空", "的。", "\n"), ["\n\n空", "的。", "\n"])):
            session = mock.Mock()
            aloud = en._Aloud(session, mock.Mock(text=""))
            for p in pieces:
                aloud(p)
            self.assertEqual([c.args[1] for c in session._say.call_args_list], want)

    def test_in_chinese(self):
        """What asks for it are the last words of the prompt, after the project's own rules: further up it does not hold. Without
        thinking it is not there: a model took it for something to say."""
        (Path(self.s.cwd) / "CLAUDE.md").write_text("always answer in English", "utf-8")
        self.turn("看看", says("好"))
        self.s.effort = "off"
        self.turn("再看看", says("好"))
        ends = [p["messages"][0]["content"].partition("always answer in English")[2] for p in self.payloads]
        self.assertEqual(ends, [en.THINK_IN_CHINESE, ""])

    def test_over_when_the_turn_breaks_off(self):
        def stops(say, stop):
            say.thought("想着想着")
            self.s.interrupt()
            return says("")
        self.assertEqual(self.turn("问", stops)["status"], "interrupted")
        self.assertEqual([d["done"] for d in self.of("thought")], [False, True])
        n = len(self.events)
        self.turn("问", self.thinks(api.ApiError(400, "不行"), "想"))
        self.assertEqual([d["done"] for k, d in self.events[n:] if k == "thought"], [False, True])

    def test_as_deep_as_it_is_now(self):
        def deeper(say, stop):
            self.s.effort = "max"
            return tools(call("list_dir", path="."))
        self.turn("看看", deeper, says("好"))
        self.assertEqual([p.get("reasoning_effort") for p in self.payloads], ["low", "max"])

    def test_not_at_all_and_then_again(self):
        def on(say, stop):
            self.s.effort = "high"
            return tools(call("list_dir", path="."))
        self.s.effort = "off"
        self.turn("看看", on, says("好"))
        self.assertEqual([(p.get("thinking") or {}).get("type") for p in self.payloads], ["disabled", None])
        self.assertEqual([m["reasoning_content"] for m in self.payloads[1]["messages"] if m.get("tool_calls")], [""])  # DeepSeek refuses it without

    def test_the_file_decides_when_nobody_else_does(self):
        self.cfg.providers = {"deepseek": {"thinking": False}}
        self.assertEqual((self.session().effort, self.session(effort="high").effort), ("off", "high"))
        self.cfg.providers = {"deepseek": {"extra_body": {"thinking": True}}}  # not as the vendor wants it: for the vendor to say
        self.turn("看看", says("好"))
        self.assertIs(self.payloads[-1]["thinking"], True)

    def test_a_long_call_being_written(self):
        def writes(say, stop):
            for n in (0, 4000, 9000):
                say.writing("write_file", n)
            return tools(call("write_file", path="a.md", content="x"))
        with mock.patch.object(en._Aloud, "WRITING_AFTER", 0), mock.patch.object(en._Aloud, "WRITING_EVERY", 0):
            self.turn("写", writes, says("好"))
        self.assertEqual([(d["tool"], d["chars"], d["done"]) for d in self.of("writing")],
                         [("write_file", 0, False), ("write_file", 4000, False), ("write_file", 9000, False), ("write_file", 9000, True)])
        self.events.clear()
        self.turn("写", writes, says("好"))
        self.assertEqual(self.of("writing"), [])  # a short one: nothing

    def test_how_often_it_is_said(self):
        session, now = mock.Mock(), [100.0]
        with mock.patch.object(en.time, "monotonic", lambda: now[0]):
            aloud = en._Aloud(session, None)
            for i in range(80):  # eight seconds, ten pieces in each
                now[0] = 100.0 + i / 10
                aloud.writing("write_file", i)
            aloud.over()
        self.assertEqual([(c.args[2]["chars"], c.args[2]["seconds"], c.args[2]["done"]) for c in session._emit.call_args_list],
                         [(30, 3, False), (50, 5, False), (70, 7, False), (79, 8, True)])


class KimiTests(ten.Case):
    provider = "kimi"

    def test_its_own_way(self):
        self.s.effort = "max"
        self.turn("看看", tools(call("list_dir", path=".")), says("好"))
        self.assertEqual([p.get("reasoning_effort") for p in self.payloads], ["max", "max"])
        self.assertFalse([m for m in self.payloads[1]["messages"] if "reasoning_content" in m])


class LineTests(only_fixture(tsb.SwitchboardTests)):
    """line.py and what the store keeps, by a clock of the test's own."""

    def setUp(self):
        super().setUp()
        self.sb.switch_to_project("Atlas")
        self.line = self.sb.active()
        self.sb.say(self.line.id, "看看")

    def at(self, secs, kind, data=None, **more):
        self.clock[0] = 1000.0 + secs
        self.line.on_session(kind, more if data is None else data)

    def thinks(self, secs, piece, done=False):
        self.at(secs, "thought", text=piece, done=done)

    def told(self):
        return [(d["id"], d["text"], d["from"], d["secs"], d["done"]) for k, d in self.events if k == "thought"]

    @property
    def turn(self):
        return self.line.store.turns[-1]

    def test_pieces_go_out_together(self):
        for i, p in enumerate("一二三四五六"):
            self.thinks(2 + i * 0.06, p)
        self.thinks(9, "", True)
        self.assertEqual(self.told(), [(0, "一", 0, 2.0, False), (0, "二三四", 1, 2.2, False), (0, "五六", 4, 9.0, True)])
        self.assertEqual(self.turn["thoughts"], [{"id": 0, "at": 0, "after": 0, "secs": 9.0, "text": "一二三四五六"}])

    def test_timed_from_when_it_was_its_turn(self):
        self.thinks(3, "先看看")
        self.at(5, "tool", id="c1", name="Read", input={})  # nobody said that the thought is over
        self.at(65, "tool_result", id="c1", name="Read", input={}, output="x", ok=True, duration_ms=5)
        self.thinks(70, "看完了")
        self.at(75, "text", "一共")
        self.at(76, "text", "三个。")
        self.thinks(80, "还有")
        self.at(81, "done", status="ok", message="")
        self.assertEqual([(t["secs"], t["at"], t["after"]) for t in self.turn["thoughts"]], [(5.0, 0, 0), (10.0, 0, 1), (5.0, 5, 1)])
        self.assertEqual([d for d in self.told() if d[4]], [(0, "", 3, 5.0, True), (1, "", 3, 10.0, True), (2, "", 2, 5.0, True)])

    def test_nothing_is_no_thought(self):
        self.thinks(1, "")
        self.thinks(2, "\n ")
        self.thinks(3, "", True)
        self.at(4, "text", "好")
        self.assertEqual((self.told(), self.turn.get("thoughts")), ([], None))

    def test_cut_off_with_its_engine(self):
        for how in (lambda: self.at(4, "exit", code=1), self.sb.stop_all, self.line.close):
            self.thinks(3, "想到一半")
            how()
            self.assertEqual(([t["text"] for t in self.turn["thoughts"]], self.told()[-1][-1], self.line.thinking), (["想到一半"], True, None))
            self.assertNotEqual(self.turn["status"], "running")
            self.sb.say(self.line.id, "接着做")

    def test_a_busy_vendor_is_no_thinking(self):
        """Our own sentence about it stands in the answer that is shown, not in the one that the own engine keeps."""
        self.line.engine = "native"
        self.at(1, "thought", text="想", done=False, at=0)
        self.at(2, "text", "一共")
        self.at(20, "api_error", status=503, text="DeepSeek 服务器忙，正在重试。", final=False)
        self.at(23, "thought", text="再想", done=False, at=2)
        self.at(24, "tool", id="c1", name="list_dir", input={})
        shown = "一共\nDeepSeek 服务器忙，正在重试。\n"
        self.assertEqual([(t["secs"], t["at"]) for t in self.turn["thoughts"]], [(2.0, 0), (4.0, 2)])  # timed from that sentence on
        seen = self.sb.chat_history(self.line.id)
        self.assertEqual((seen["reply"], [t["at"] for t in seen["turns"][-1]["thoughts"]]), (shown, [0, len(shown)]))
        self.assertEqual([t["at"] for t in self.turn["thoughts"]], [0, 2])  # (what is kept is as it was)
        self.at(40, "api_error", status=0, text="连不上 DeepSeek，正在重试。", final=False)  # and once more, for another reason
        self.at(43, "thought", text="又想", done=False, at=2)
        self.at(44, "text", "两步。")
        seen, more = self.sb.chat_history(self.line.id), shown + "连不上 DeepSeek，正在重试。\n"
        self.assertEqual((seen["reply"], [t["at"] for t in seen["turns"][-1]["thoughts"]]), (more + "两步。", [0, len(shown), len(more)]))

    def test_not_in_a_turn_of_our_own(self):
        self.at(1, "done", status="ok", message="")
        self.line.quiet = True
        self.thinks(3, "记一下")
        self.assertEqual((self.told(), self.line.thinking_now()), ([], {}))

    def test_a_window_that_comes_in_the_middle(self):
        history = lambda: self.sb.chat_history(self.line.id)["thinking"]
        self.clock[0] = 1004.0
        self.assertEqual(history(), {"secs": 4.0})
        self.thinks(5, "先")
        self.thinks(5.01, "看")
        self.clock[0] = 1007.0
        self.assertEqual(history(), {"secs": 7.0, "id": 0, "text": "先看", "at": 0, "after": 0})
        self.at(8, "text", "好")
        self.assertEqual(history(), {"secs": 0.0})
        self.at(9, "done", status="ok", message="")
        self.assertEqual(history(), {})

    def test_what_is_kept(self):
        self.thinks(1, "开头" + "想" * 20000 + "结尾")
        self.at(2, "tool", id="c1", name="Read", input={})
        self.thinks(3, "key 是 sk-0123456789abcdef0123456789abcdef")
        self.at(4, "done", status="ok", message="")
        long, key = (t["text"] for t in session_store.SessionStore(self.line.id).turns[-1]["thoughts"])
        self.assertLess(len(long), session_store.MAX_THOUGHT_CHARS + 100)
        self.assertEqual((long[:3], long[-3:]), ("开头想", "想结尾"))
        self.assertNotIn("0123456789abcdef0123456789", key)

    def test_for_nobody_else(self):
        self.thinks(1, "独一无二的念头")
        self.at(2, "text", "有三个文件。")
        self.at(3, "done", status="ok", message="有三个文件。")
        st = self.line.store
        self.assertIn("独一无二", json.dumps(st.turns, ensure_ascii=False))
        self.assertNotIn("独一无二", str(st.in_words()) + st.export_handoff_context())
        self.assertNotIn("独一无二", past.document(self.line.id, "看看", lambda n: n))
        self.assertEqual((past.search("独一无二的念头"), len(past.search("三个文件"))), ([], 1))


class ServiceTests(tcv.Case):
    """Picking it: at once in our own engine."""

    def llm(self, *how):
        if callable(self.script[0]):  # something that happens meanwhile
            self.script[0] = self.script[0]()
        return tcv.NativeTests.llm(self, *how)

    def setUp(self):
        self.script, self.payloads = [], []
        self.patch(mock.patch.object(api, "stream", self.llm))
        self.factory = lambda line, resume: tcv.Scripted(line, resume) if line.kind == MANAGER else self.sb._claude_session(line, resume)
        super().setUp()
        self.line = self.sb.create_chat()["line"]
        self.chat = lambda: next(c for c in self.sb.list_chats()["chats"] if c["line"] == self.line)

    def depth(self):
        return self.chat()["effort"]

    def say(self, words, *script):
        self.script, n = list(script), len(self.of("done"))
        self.sb.say(self.line, words)
        end = time.monotonic() + 15
        while len(self.of("done")) == n and time.monotonic() < end:
            time.sleep(0.01)
        self.assertGreater(len(self.of("done")), n)

    def test_picked_on_the_page(self):
        self.assertEqual((self.depth(), self.chat()["efforts"]), ("low", [["off", "不思考"], ["low", "浅"], ["high", "深"], ["max", "最深"]]))
        self.assertEqual(self.sb.choose_depth(self.line, "max"), {"ok": True, "message": "思考改成「最深」。"})
        self.assertEqual((self.depth(), self.of("line")[-1]["line"]), ("max", self.line))  # the window is told
        self.say("你好", "好")
        self.sb.choose_depth(self.line, "off")
        self.say("你好", "好")
        self.assertEqual([(p.get("reasoning_effort"), (p.get("thinking") or {}).get("type")) for p in self.payloads], [("max", None), (None, "disabled")])
        self.assertEqual(self.sb.choose_depth(self.line, "off")["message"], "思考已经是「不思考」了。")
        self.assertEqual(self.sb.choose_depth(self.line, "中"), {"ok": False, "message": "思考只能选：不思考、浅、深、最深。"})
        self.assertEqual(self.depth(), "off")

    def test_at_once_while_it_works(self):
        n = []
        def deeper():
            n.append(len(self.of("line")))
            n.append(self.sb.choose_depth(self.line, "max")["message"])
            n.append(len(self.of("line")))
            return tools(call("list_dir", path="."))
        self.say("看看", deeper, "好")
        self.assertEqual((n[1], n[2] - n[0]), ("思考改成「最深」。", 1))  # nothing about later, and every window is told
        self.assertEqual([p.get("reasoning_effort") for p in self.payloads], ["low", "max"])

    def test_as_the_file_says(self):
        self.sb.cfg.effort = "medium"  # DeepSeek has none
        chat = self.sb.create_chat()
        self.assertEqual((chat["chat"]["effort"], self.sb.lines[chat["line"]].session.effort), ("high", "high"))

    def test_it_stays_with_the_conversation(self):
        for cls in (ClaudeSession, CodexSession):
            for name in ("start", "close"):
                self.patch(mock.patch.object(cls, name, lambda s: None))
        self.patch(mock.patch.object(access, "find_claude_binary", lambda c="claude": None))
        real = self.sb.detect_provider
        self.sb.detect_provider = lambda pid, cmd="claude", **kw: access.AccessStatus(True, "codex_login", "x", "codex.exe", provider="openai") if pid == "openai" else real(pid, cmd, **kw)
        for provider, cls, level in (("deepseek", en.NativeSession, "max"), ("claude", ClaudeSession, "max"), ("openai", CodexSession, "xhigh")):
            with self.subTest(provider):
                self.line = self.sb.create_chat(provider=provider)["line"]
                self.assertTrue(self.sb.choose_depth(self.line, level)["ok"])
                self.assertEqual(self.sb.create_chat(provider=provider)["chat"]["effort"], "low")  # the others go on as they were
                self.sb._close_line(self.sb.lines.pop(self.line), "test")
                self.sb.select_chat(self.line)
                session = self.sb.lines[self.line].session
                self.assertEqual((type(session), session.effort, self.depth()), (cls, level, level))

    def test_with_another_vendor(self):
        self.sb.choose_depth(self.line, "off")
        self.assertTrue(self.sb.switch_provider("kimi", self.line)["ok"])
        self.assertEqual((self.depth(), [k for k, _ in self.chat()["efforts"]], self.sb.lines[self.line].session.effort), ("low", list(KIMI), "low"))  # it cannot not think
        self.say("你好", "好")
        self.assertEqual(self.payloads[-1].get("reasoning_effort"), "low")
        self.assertTrue(self.sb.switch_provider("deepseek", self.line)["ok"])
        self.assertEqual((self.depth(), self.sb.lines[self.line].session.effort), ("off", "off"))  # and here it does not, as was picked
        with mock.patch.object(ClaudeSession, "start", side_effect=OSError("拒绝访问")), mock.patch.object(access, "find_claude_binary", lambda c="claude": None):
            self.assertFalse(self.sb.switch_provider("claude", self.line)["ok"])
        self.say("你好", "好")
        self.assertEqual((self.depth(), self.payloads[-1]["thinking"]["type"]), ("off", "disabled"))  # nothing came of it: as it was

    def test_a_model_that_cannot_not_think(self):
        self.assertTrue(self.sb.switch_provider("kimi", self.line)["ok"])
        self.assertEqual([self.sb.choose_depth(self.line, w)["message"] for w in ("深", "不思考", "不思考", "浅")],
                         ["思考改成「深」。", "思考改成「浅」，这个模型不能不思考。", "思考已经是「浅」了，这个模型不能不思考。", "思考已经是「浅」了。"])

    def test_a_model_that_is_still_to_come(self):
        """Both in one sentence, while it answers: the depth is for that one."""
        self.sb.cfg.providers = {"kimi": {"models": {"k3": "kimi-k3", "old": "kimi-k2.6"}}}
        self.assertTrue(self.sb.switch_provider("kimi", self.line)["ok"])
        self.assertTrue(self.sb.choose_model(self.line, "old")["ok"])
        self.assertNotIn("efforts", {k for k, v in self.chat().items() if v})
        self.answered(True)
        said = []

        def both():
            said.append(self.sb.control_request(self.line, "switch_model", {"model": "k3", "thinking": "最深"})["message"])
            return "好"
        self.say("换成 k3，想得最深", both)
        self.say("你好", "好")
        self.assertTrue(said[0].endswith("思考改成「最深」。（这个模型能选：浅、深、最深）"), said)
        self.assertEqual([(p["model"], p.get("reasoning_effort")) for p in self.payloads], [("kimi-k2.6", None), ("kimi-k3", "max")])

    def test_the_tool(self):
        asked = self.answered(False)
        tool = lambda **a: self.sb.control_request(self.line, "switch_model", a)
        self.assertEqual(tool(model="", thinking="深一点"), {"ok": True, "message": "思考改成「深」。（这个模型能选：不思考、浅、深、最深）"})
        self.assertEqual(asked, [])  # nobody is asked
        self.assertIn("只能选", tool(thinking="随便")["message"])
        self.assertFalse(tool(model="pro", thinking="最深")["ok"])
        self.assertEqual((len(asked), self.depth()), (1, "high"))  # no to the model: then not half of it
        self.answered(True)
        self.assertEqual(tool(model="pro", thinking="最深"),
                         {"ok": True, "message": "用户同意了。这一轮回答结束后会切换到 pro，对话内容会保留。思考改成「最深」。（这个模型能选：不思考、浅、深、最深）"})
        self.assertEqual(self.depth(), "max")
        self.assertEqual(tool(model="pro", thinking="浅")["message"], "现在用的就是 pro。思考改成「浅」。（这个模型能选：不思考、浅、深、最深）")
        self.sb.forward = lambda p, d: {"ok": True, "message": "字号 14"}
        settings = lambda line: self.sb.control_request(line, "get_settings", {})["message"].removesuffix("；干活时电脑不自动睡眠开")
        self.sb.lines[MANAGER].engine = "native"
        self.assertEqual(settings(self.line), "字号 14；这个对话的模型 deepseek-v4-pro，思考「浅」（能选：不思考、浅、深、最深）")
        self.assertIn("思考「", settings(MANAGER))
        self.assertNotIn("能选", settings(MANAGER))  # nor can it be picked there
        self.assertNotIn("efforts", self.sb._chat_record(self.sb.lines[MANAGER]))
        self.assertFalse(self.sb.control_request(MANAGER, "switch_model", {"thinking": "深"})["ok"])

    def test_said(self):
        said = []
        for key in ("think_deeper", "think_deep", "think_off", "think_on", "think_less"):
            said.append(self.sb.phrase(key)["spoken"])
        self.assertEqual(said, ["思考改成「深」。", "思考已经是「深」了。", "思考改成「不思考」。", "思考改成「深」。", "思考改成「浅」。"])
        self.sb.switch(MANAGER)
        self.assertEqual(self.sb.phrase("think_deep")["spoken"], "总机的思考深浅不能调。")

    def test_not_where_it_cannot_be(self):
        with mock.patch.object(depths, "levels", return_value=()):
            self.assertEqual((self.sb.choose_depth(self.line, "max"), self.chat()["efforts"]), ({"ok": False, "message": "这个模型的思考深浅不能调。"}, []))
        self.assertEqual(self.sb.choose_depth("nobody", "max")["ok"], False)
        gone = self.sb.create_chat()["line"]
        self.sb._close_line(self.sb.lines[gone], "test")
        self.assertEqual(self.sb.choose_depth(gone, "max")["ok"], False)
        with mock.patch.object(session_store.files, "write_json", side_effect=OSError("full")):  # a full disk: it holds, and is written with the next thing said
            self.assertTrue(self.sb.choose_depth(self.line, "max")["ok"])
        self.assertEqual((self.depth(), self.sb.lines[self.line].session.effort), ("max", "max"))


class OtherEngineTests(only_fixture(tsb.SwitchboardTests)):
    """Claude Code is told when it starts, Codex with every turn."""

    def setUp(self):
        super().setUp()
        self.sb.switch_to_project("Atlas")
        self.line = self.sb.active()
        self.calls = self.line.session.calls

    def test_claude_starts_again_once_it_has_answered(self):
        s = self.line.session
        s.started_with, again = "low", s.restart

        def restart(*a, **kw):  # as the real one does (tests/test_starts.py)
            again(*a, **kw)
            s.started_with = s.effort
        s.restart = restart
        self.assertEqual(self.sb.choose_depth(self.line.id, "深一点")["message"], "思考改成「中」。")
        self.assertEqual((self.calls[-1], s.started_with), (("restart", None), "medium"))
        self.line.on_session("ready", {"session_id": "s"})
        self.sb.say(self.line.id, "看看")
        self.events.clear()
        n = len(self.calls)
        self.assertEqual(self.sb.choose_depth(self.line.id, "最深")["message"], "思考改成「最深」，这一轮回答结束后生效。")
        self.assertEqual(len(self.calls), n)
        self.line.on_session("done", {"status": "ok", "message": "好"})
        self.assertEqual((self.calls[n:], s.started_with), ([("restart", None)], "max"))
        self.assertEqual(self.notices(), [])  # it was said already

    def test_codex_takes_it_with_the_next_words(self):
        self.line.provider, self.line.engine = "openai", "codex"
        self.assertEqual(self.sb.choose_depth(self.line.id, "很深")["message"], "思考改成「很深」。")
        self.sb.say(self.line.id, "看看")
        self.assertEqual(self.sb.choose_depth(self.line.id, "浅")["message"], "思考改成「浅」，下一句起生效。")
        self.assertEqual((self.line.session.effort, [c for c in self.calls if "restart" in c]), ("low", []))


class CodexTests(only_fixture(tcx.CodexSessionTests)):
    def told(self, *notes):
        self.events.clear()
        for method, p in notes:
            self.s._notification(method, p)
        return [(d["text"], d["done"]) for k, d in self.events if k == "thought"]

    def test_its_summaries(self):
        part = lambda item, n: ("item/reasoning/summaryPartAdded", {"itemId": item, "summaryIndex": n})
        words = lambda item, s: ("item/reasoning/summaryTextDelta", {"itemId": item, "delta": s, "summaryIndex": 0})
        whole = lambda item, *s, **more: ("item/completed", {"item": {"type": "reasoning", "id": item, "summary": list(s), **more}})
        self.assertEqual(self.told(part("r1", 0), words("r1", "**先看**"), words("r1", "目录"), part("r1", 1), words("r1", "再写"), whole("r1", "**先看**目录", "再写")),
                         [("\n\n", False), ("**先看**", False), ("目录", False), ("\n\n", False), ("再写", False), ("", True)])
        self.assertEqual(self.told(whole("r2", "一", "二")), [("一\n\n二", True)])  # none of it came in pieces
        self.assertEqual(self.told(whole("r3")), [("", True)])

    def test_the_text_itself_where_that_is_shown(self):
        raw = lambda s: ("item/reasoning/textDelta", {"itemId": "r1", "delta": s})
        summed = ("item/reasoning/summaryTextDelta", {"itemId": "r1", "delta": "摘要"})
        self.assertEqual(self.told(raw("想"), summed, raw("完"), ("item/completed", {"item": {"type": "reasoning", "id": "r1", "summary": ["摘要"], "content": ["想完"]}})),
                         [("想", False), ("完", False), ("", True)])  # not both


class ClaudeTests(unittest.TestCase):
    def session(self, provider="claude", **over):
        self.events = []
        cfg = config.Config()
        cfg.providers = {"claude": over} if over else {}
        return ClaudeSession(cfg, "P", lambda k, d: self.events.append((k, d)), line_id="l1", provider=provider)

    def test_what_it_thinks(self):
        s = self.session()

        def ev(**e):
            s._handle({"type": "stream_event", "event": e})
        ev(type="content_block_start", index=0, content_block={"type": "thinking", "thinking": ""})
        ev(type="content_block_delta", index=0, delta={"type": "thinking_delta", "thinking": "先看"})
        ev(type="content_block_delta", index=0, delta={"type": "signature_delta", "signature": "xx"})
        ev(type="content_block_stop", index=0)
        ev(type="content_block_delta", index=1, delta={"type": "text_delta", "text": "好"})
        ev(type="content_block_stop", index=1)
        self.assertEqual(self.events, [("thought", {"text": "先看", "done": False}), ("thought", {"text": "", "done": True}), ("text", "好")])

    def test_it_is_told_to_show_it_where_it_can(self):
        def shown(can=True, **kw):
            with mock.patch.object(access, "thinking_shown", lambda exe: can):
                return "--thinking-display" in self.session(**kw).build_args()
        self.assertEqual((shown(), shown(can=False), shown(provider="deepseek"), shown(thinking=False)), (True, False, False, False))

    def test_who_can_is_asked_once(self):
        """With --version an old one takes any option: it is the value that it has to know."""
        asked, says = [], {"new": mock.Mock(returncode=1, stderr="error: option '--thinking-display <display>' argument '?' is invalid. Allowed choices are summarized, omitted."),
                           "old": mock.Mock(returncode=0, stderr=""), "strict": mock.Mock(returncode=1, stderr="error: unknown option '--thinking-display'"), "gone": None}

        def ask(binary, timeout, *args):
            asked.append((binary, *args))
            return says[binary]
        self.addCleanup(access._summaries_cache.clear)
        access._summaries_cache.clear()
        with mock.patch.object(access, "_claude_says", ask):
            self.assertEqual([access.thinking_shown(b) for b in (*says, *says)], [True, False, False, False] * 2)
        self.assertEqual(asked, [(b, "--thinking-display", "?", "--version") for b in says])
        access._summaries_cache.clear()
        self.assertFalse(access.thinking_shown("c"))  # under the test runner nothing is started


class PageTests(only_fixture(twb.Case)):
    """The window's server hands it on."""

    def test_while_it_lasts_and_afterwards(self):
        m = self.say("看看")
        m.line.on_session("thought", {"text": "先列一下", "done": False})
        self.assertTrue(twb.until(lambda: self.page.of("thought")), "the page was not told")
        self.assertEqual({k: self.page.of("thought")[0][k] for k in ("line", "id", "text", "from", "done")}, {"line": self.first, "id": 0, "text": "先列一下", "from": 0, "done": False})
        turn = self.page("history?line=" + self.first)["turns"][-1]
        self.assertEqual((turn["thinking"]["text"], turn.get("thoughts")), ("先列一下", None))
        m.says("好")
        m.done()
        self.voice(busy=False)
        turn = self.page("history?line=" + self.first)["turns"][-1]
        self.assertEqual(([t["text"] for t in turn["thoughts"]], turn.get("thinking")), (["先列一下"], None))
        self.assertEqual(self.ctrl.voice()["state"], "idle")

    def test_picked(self):
        self.sb.lines[self.first].engine = "native"
        self.assertEqual(self.page("depth", {"line": self.first, "level": "max"}), {"ok": True, "message": "思考改成「最深」。"})
        self.assertTrue(twb.until(lambda: any(c["line"] == self.first and c["effort"] == "max" for c in (self.page.of("chats") or [{"chats": []}])[-1]["chats"])))
        self.assertFalse(self.page("depth", {"line": self.first, "level": "medium"})["ok"])


class WordsTests(unittest.TestCase):
    def test_phrases(self):
        want = {"think_deeper": ("思考调深一点", "把思考再调深一点吧", "好，把思考调深一点", "思考调得深一些"), "think_less": ("把思考调浅一点", "思考调浅", "思考调浅点"), "think_deep": ("打开深度思考", "帮我开启深度思考。", "深度思考模式"),
                "think_on": ("打开思考", "把思考打开"), "think_off": ("关掉深度思考", "不要深度思考", "把思考关了")}
        for key, some in want.items():
            for w in some:
                self.assertEqual(text.fixed_phrase(w), key, w)
        for w in ("想深一点", "思考深一点", "不对，思考再深一点", "你思考深一点", "思考浅点", "再想想", "思考", "深度思考", "思考一下", "思考深", "思考再深", "把思考写深一点", "思考题", "打开思考题", "别打开深度思考", "要不要打开深度思考", "深度思考是什么", "写一段关于深度思考的话", "关掉思考的窗口"):
            self.assertNotIn(text.fixed_phrase(w), depths.PHRASES, w)

    def test_the_tool(self):
        tool = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}["switch_model"]
        self.assertEqual((list(tool.parameters["properties"]), tool.parameters.get("required")), (["model", "thinking"], None))
        for name in depths.NAMES.values():
            self.assertIn(name, tool.description)
        with mock.patch.object(mcp_server, "call") as call_:
            mcp_server.switch_model(thinking="深")
        call_.assert_called_once_with("switch_model", model="", thinking="深")


if __name__ == "__main__":
    unittest.main()
