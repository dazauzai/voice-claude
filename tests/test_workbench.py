"""workbench.py and workbench_server.py: the page's requests and events against the real service (daemon, switchboard,
client) with a scripted model, and once with the real DeepSeek engine behind it. No window, no sound."""
from __future__ import annotations

import http.client
import json
import re
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import test_deletes, word_lists
from tests.test_task_runs import Clock
from tests.test_transcripts import FakeDesk
from tests.test_voice_asks import SAMPLES, Mouth
from voiceclaude import access, alarm, config, daemon, native_api, notify, paths, session_store, testing, transcripts, tts, voice_loop, web_search, webwindow, words, workbench, workbench_server
from voiceclaude.app_quit import IDLE, RECORDING
from voiceclaude.switchboard import MANAGER

KEY = "sk-test-0123456789abcdef0123456789abcd"


def until(what, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.01)
    return what()


class Page:
    """The page's side: the event stream, and requests."""

    def __init__(self, port: int, token: str):
        self.port, self.token, self.events = port, token, []
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", f"/api/events?token={token}")
        self.sock = conn.sock  # the response takes it over
        self.res = conn.getresponse()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        name = ""
        try:
            while raw := self.res.readline():
                line = raw.decode("utf-8").rstrip("\n")
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    self.events.append((name, json.loads(line[6:])))
        except (OSError, ValueError, AttributeError):
            pass

    def of(self, kind: str) -> list[dict]:
        return [d for k, d in list(self.events) if k == kind]

    def got(self, kind: str, n: int = 1) -> dict:
        """The n-th event of this kind: they come on a connection of their own, a moment after the answer to a request."""
        until(lambda: len(self.of(kind)) >= n)
        return self.of(kind)[n - 1]

    def kinds(self, *wanted: str) -> list[str]:
        return [k for k, _ in list(self.events) if k in wanted]

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def raw(self, path: str, body=None, token: str | None = None, data: bytes | None = None):
        """(status, headers, text)"""
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     headers={"X-VC-Token": self.token if token is None else token})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.headers, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read().decode("utf-8")

    def __call__(self, path: str, body=None) -> dict:
        return json.loads(self.raw("/api/" + path, body)[2])


class HttpTests(unittest.TestCase):
    """The server alone."""

    def setUp(self):
        self.ctrl = SimpleNamespace(token="secret-token", bus=workbench_server.EventBus(), closing=False, routes=lambda: {
            "GET /api/hi": lambda d: {"ok": True, "got": d}, "POST /api/hi": lambda d: {"ok": True, "got": d},
            "POST /api/break": lambda d: 1 / 0, "POST /api/none": lambda d: None})
        srv = workbench_server.make_http_server(self.ctrl)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(setattr, self.ctrl, "closing", True)
        self.assertEqual(srv.server_address[0], "127.0.0.1")
        self.page = Page(srv.server_address[1], "secret-token")
        self.addCleanup(self.page.close)

    def test_nothing_without_the_token(self):
        for path, body in (("/", None), ("/index.html", None), ("/api/hi", None), ("/api/events", None), ("/api/hi", {"a": 1}), ("/api/nope", None)):
            for token in ("", "wrong", "错的"):
                code, _, text = self.page.raw(path + ("" if token != "错的" else "?token=%E9%94%99"), body, token="" if token == "错的" else token)
                self.assertEqual(code, 403, path)
                self.assertNotIn("secret-token", text)
        self.assertEqual(self.page.raw("/api/hi")[0], 200)
        self.assertEqual(json.loads(self.page.raw("/api/hi?token=secret-token&line=a%20b", token="")[2])["got"], {"line": "a b"})

    def test_the_page_runs_only_its_own_script(self):
        code, headers, html = self.page.raw("/?token=secret-token", token="")
        self.assertEqual(code, 200)
        self.assertIn('content="secret-token"', html)
        policy = headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertNotIn("unsafe-inline", re.search(r"script-src[^;]*", policy).group())
        self.assertEqual(re.findall(r"<script(?![^>]*\bsrc=)", html), [])  # the policy would block it
        self.assertEqual(re.findall(r"\son\w+=", html), [])
        self.assertNotIn("http", html)  # nothing from the network: it opens offline
        for name in ("app.js", "app.css"):
            code, headers, text = self.page.raw("/" + name, token="")
            self.assertEqual((code, headers["Cache-Control"]), (200, "no-store"))
            self.assertGreater(len(text), 1000)
            self.assertNotIn("secret-token", text)
        self.assertEqual(self.page.raw("/../workbench.py")[0], 404)
        self.assertEqual(self.page.raw("/index_before.html")[0], 404)

    def test_requests_that_make_no_sense(self):
        self.assertEqual(self.page.raw("/api/nope", {})[0], 404)
        self.assertEqual(self.page.raw("/api/hi", data=b"not json")[0], 400)
        self.assertEqual(self.page.raw("/api/hi", data=b"[1]")[0], 400)
        code, _, text = self.page.raw("/api/break", {})
        self.assertEqual((code, json.loads(text)["ok"]), (500, False))
        self.assertEqual(self.page("none", {}), {"ok": True})
        c = http.client.HTTPConnection("127.0.0.1", self.page.port, timeout=5)
        c.putrequest("POST", "/api/hi")
        c.putheader("Content-Length", str(workbench_server.MAX_BODY + 1))
        c.endheaders()
        self.assertEqual(c.getresponse().status, 413)
        c.close()

    def test_events_are_numbered_and_a_slow_page_starts_over(self):
        self.assertTrue(until(lambda: self.page.of("hello")))
        self.ctrl.bus.publish("a", {"x": "你好\n第二行"})
        self.ctrl.bus.publish("b")
        self.assertTrue(until(lambda: self.page.of("b")))
        self.assertEqual((self.page.of("a")[0], self.page.of("b")[0]), ({"x": "你好\n第二行", "seq": 1}, {"seq": 2}))
        bus = workbench_server.EventBus()
        q = bus.subscribe()
        with mock.patch.object(bus, "MAX_WAITING", 3):
            for i in range(5):
                bus.publish("t", {"i": i})
        self.assertEqual([q.get_nowait()[0] for _ in range(q.qsize())], ["reload", "t"])
        bus.unsubscribe(q)
        self.assertEqual(bus.listeners, 0)


class Scripted:
    """A session whose turns the test drives."""

    def __init__(self, line, resume):
        self.line, self.resume, self.sent, self.calls = line, resume, [], []
        self.model = "deepseek-flash"
        self.turn_active = False
        self.words_for = ""

    def start(self):
        self.line.on_session("ready", {"session_id": "s-" + self.line.id})

    def send(self, text):
        self.turn_active = True
        self.sent.append(text)

    def says(self, text):
        self.line.on_session("text", text)

    def tool(self, _id, name, output=None, ok=True, **args):
        self.line.on_session("tool", {"id": _id, "name": name, "input": args})
        if output is not None:
            self.line.on_session("tool_result", {"id": _id, "name": name, "input": args, "output": output, "ok": ok, "duration_ms": 5})

    def done(self, status="ok", **more):
        self.turn_active = False
        self.line.on_session("done", {"status": status, "message": self.line.reply, **more})

    stop_takes = 0.0

    def interrupt(self):
        self.calls.append("interrupt")
        if self.turn_active and self.stop_takes:
            threading.Timer(self.stop_takes, self.done, args=("interrupted",)).start()
        elif self.turn_active:
            self.done("interrupted")

    def restart(self, model=None, provider=None, fresh=False):
        self.calls.append(("restart", model, provider))
        self.model = model or self.model

    def close(self):
        self.calls.append("close")
        self.turn_active = False

    kill = close


class Case(unittest.TestCase):
    """The service, the controller and its HTTP server; self.page is one open page."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        for name in ("HOME_DIR", "MANAGER_DIR", "MANAGER_LOG_DIR", "SCRATCH_DIR", "JOBS_DIR", "LINES_DIR", "LINES_FILE", "PROJECTS_FILE",
                     "JOBS_FILE", "DAEMON_INFO", "DAEMON_LOG", "AUTH_FILE", "USAGE_FILE", "TASKS_FILE"):
            self.patch(mock.patch.object(paths, name, self.tmp / name.lower()))
        self.saved = []
        for target in ("voiceclaude.switchboard.config_save", "voiceclaude.config.save"):
            self.patch(mock.patch(target, lambda *a, **k: self.saved.append(a)))
        self.patch(mock.patch.object(access, "check_reach", lambda pid, cfg=None: (True, "")))  # no network in tests
        access.save_auth({"deepseek_api_key": KEY})
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.cfg = config.Config()
        self.cfg.provider, self.cfg.working_directory = "deepseek", str(self.work)
        self.sessions = {}
        self.server, self.sb, _, _ = daemon.build(
            self.cfg, session_factory=self.make_session, scan_projects=lambda: [], ask_timeout=20, patience=20,
            detect_access=lambda cmd: access.AccessStatus(True, "deepseek_key", "测试", provider="deepseek", model="deepseek-flash"))
        self.sb.SHUTDOWN_RECORD_WAIT = 0.2  # the scripted model never writes its record
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: self.assertTrue(self.server.finished.wait(15), "the service did not finish shutting down"))
        self.addCleanup(self.server.shutdown)
        self.sb.start()
        self.patch(mock.patch.object(daemon, "read_info", lambda: {"port": self.server.port, "token": self.server.token, "pid": 1}))
        self.ctrl = workbench.WorkbenchController(self.window_config())
        srv = workbench_server.make_http_server(self.ctrl)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(self.ctrl.quit)
        self.page = Page(srv.server_address[1], self.ctrl.token)
        self.addCleanup(self.page.close)
        self.assertTrue(until(lambda: self.ctrl.bus.listeners))
        self.ctrl.start()
        self.assertTrue(until(lambda: self.page.of("reload")), "the window did not get ready")
        self.first = self.page("state")["active"]

    def patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    def window_config(self):
        cfg = config.Config()  # the window reads its own copy of config.toml
        cfg.provider, cfg.working_directory = "deepseek", str(self.work)
        return cfg

    def make_session(self, line, resume):
        s = self.sessions[line.id] = Scripted(line, resume)
        return s

    def model(self, line="") -> Scripted:
        return self.sessions[line or self.ctrl.client.active]

    def say(self, text, **more):
        """Send, and wait for the model to have it."""
        m = self.model()
        n = len(m.sent)
        r = self.page("send", {"text": text, "line": self.ctrl.client.active, **more})
        self.assertTrue(r["ok"], r)
        self.assertTrue(until(lambda: len(m.sent) > n), "the message did not reach the model")
        return m

    def voice(self, **want) -> dict:
        """The latest voice snapshot, once it says this."""
        self.assertTrue(until(lambda: all(self.ctrl.voice()[k] == v for k, v in want.items())), (want, self.ctrl.voice()))
        self.assertTrue(until(lambda: (self.page.of("voice") or [{}])[-1].get("busy") == self.ctrl.voice()["busy"]))
        return self.ctrl.voice()

    @property
    def card(self) -> dict | None:
        """The question that has waited longest."""
        return next(iter(self.ctrl.cards()), None)

    def asks(self, question="打开记事本？", action="open_app", line="", **kw):
        """A line's request; (its answer, once there is one)."""
        out = []
        t = threading.Thread(target=lambda: out.append(self.sb.gate(line or self.ctrl.client.active, action, question, "细节", **kw)), daemon=True)
        t.start()
        self.assertTrue(until(lambda: any(c["question"] == question for c in self.ctrl.cards())), "the request did not come up")
        return out


class TalkTests(Case):
    def test_it_opens_in_a_conversation(self):
        st = self.page("state")
        self.assertTrue(st["ready"])
        self.assertNotEqual(st["active"], "manager")
        self.assertEqual([c["line"] for c in st["chats"] if c["active"]], [st["active"]])
        self.assertEqual((st["history"]["turns"], st["asks"], st["dialogs"], st["attachments"]), ([], [], [], []))
        self.assertEqual((st["voice"]["busy"], st["voice"]["ready"], st["theme"]), (False, False, "auto"))
        self.assertIn("deepseek", [p["id"] for p in st["providers"]["providers"]])
        self.assertNotIn(KEY, json.dumps(st))

    def test_a_turn_as_it_happens_and_as_it_is_kept(self):
        m = self.say("你好")
        self.voice(busy=True)
        m.says("先看看。\n")
        m.tool("c1", "read_file", "1\tx", path="a.txt")
        m.says("看完了😀。")
        running = self.page("history?line=" + self.first)["turns"][-1]
        self.assertEqual((running["status"], running["assistant"]), ("running", "先看看。\n看完了😀。"))
        m.says("好了。")
        self.assertTrue(until(lambda: len(self.page.of("text")) == 3))
        # a page that loaded the answer so far knows where the next piece goes (counted in characters, not UTF-16)
        self.assertEqual([d["at"] for d in self.page.of("text")], [0, 5, 10])
        self.assertEqual(len(running["assistant"]), 10)
        m.done()
        self.voice(busy=False)
        self.assertEqual(self.page.kinds("turn_start", "text", "tool", "tool_result", "done"), ["turn_start", "text", "tool", "tool_result", "text", "text", "done"])
        ids = {d["turn"] for k, d in self.page.events if k in ("turn_start", "text", "tool", "tool_result", "done")}
        turn = self.page("state")["history"]["turns"][-1]
        self.assertEqual(ids, {turn["id"]})
        self.assertEqual((turn["user"], turn["status"], turn["tools"][0]["at"], turn["tools"][0]["output"]), ("你好", "ok", 5, "1\tx"))
        self.assertEqual({d["line"] for k, d in self.page.events if k in ("turn_start", "text", "done")}, {self.first})

    def test_the_minutes_of_a_meeting(self):
        """A card of their own: it comes as an event, and stands in the history of a page that is opened later. 「存成 Word」 beside it is the program's."""
        (self.work / "周会.txt").write_text("周会.m4a（04:48）\n\n[00:55] 那开业时间就定在下个月18号。\n", "utf-8")
        self.say("写会议纪要")
        self.sb.control_request(self.first, "minutes", {"files": ["周会.txt"], "title": "新店开业周会", "about": "开业在赶。", "decided": [{"what": "开业定在 18 号", "said": "开业时间就定在下个月18号"}]})
        self.assertTrue(until(lambda: self.page.of("minutes")))
        [d] = self.page.of("minutes")
        [t] = self.page("history?line=" + self.first)["turns"]
        self.assertEqual((d["line"], d["turn"], d["title"], t["minutes"]), (self.first, t["id"], "新店开业周会", [{k: d[k] for k in ("title", "text", "plain", "key", "call")}]))
        self.assertIn("1. 开业定在 18 号。（00:55）", d["text"])
        self.sessions[self.first].says("定了一件事。")
        self.sessions[self.first].done()
        self.voice(busy=False)
        (self.work / "报价.xlsx").write_bytes(b"PK")
        self.ctrl.attach_paths([str(self.work / "报价.xlsx")])  # it is there for the next question
        self.assertTrue(self.page("send", {"text": f"把《{d['title']}》存成 Word", "line": self.first, "keep": True})["ok"])
        self.assertTrue(until(lambda: len(self.page.of("done")) == 2))
        self.voice(busy=False)
        self.assertEqual((self.page.of("text")[-1]["text"], len(self.sessions[self.first].sent)), ("存好了：新店开业周会.docx，在work里。", 1))
        self.assertEqual([a["name"] for a in self.page("state")["attachments"]], ["报价.xlsx"])
        self.assertTrue((self.work / "新店开业周会.docx").exists())

    def test_said_while_it_works_waits_and_can_be_taken_back(self):
        m = self.say("第一句")
        for t in ("第二句", "第三句", "第四句"):
            self.assertTrue(self.page("send", {"text": t, "line": self.first})["ok"])
        self.assertEqual(self.ctrl.voice()["queue"], ["第二句", "第三句", "第四句"])
        self.assertEqual(self.page("queue/drop", {"text": "第三句"}), {"ok": True, "text": "第三句"})
        self.assertFalse(self.page("queue/drop", {"text": "第三句"})["ok"])
        self.assertEqual(m.sent, ["第一句"])
        m.says("好。")
        m.done()
        self.assertTrue(until(lambda: len(m.sent) == 2))
        self.assertEqual(m.sent[1], "第二句\n第四句")
        self.assertEqual(self.page.got("turn_start", 2)["parts"], ["第二句", "第四句"])

    def test_stop(self):
        m = self.say("写一篇长的")
        m.says("从前")
        self.page("send", {"text": "还有", "line": self.first})
        self.assertTrue(self.page("stop", {})["ok"])
        self.voice(busy=False, queue=[])
        self.assertEqual((m.calls, m.sent), (["interrupt"], ["写一篇长的"]))
        self.assertEqual(self.page("state")["history"]["turns"][-1]["status"], "interrupted")
        self.say("换一个")  # and the next one goes out at once
        self.voice(busy=True)

    def test_the_next_sentence_before_the_stopped_turn_has_ended(self):
        """Esc and at once the next sentence; the vendor takes a moment to stop. Each turn gets what is its own."""
        m = self.say("第一句")
        m.says("从前")
        m.stop_takes = 0.4
        self.page("stop", {})
        self.assertTrue(self.page("send", {"text": "第二句", "line": self.first})["ok"])
        self.voice(busy=True)
        self.page("send", {"text": "第三句", "line": self.first})  # waits like after any other
        m.says("有座山")  # the last of the first one
        self.assertTrue(until(lambda: len(m.sent) == 2))
        m.stop_takes = 0
        self.assertEqual((m.sent, self.voice(busy=True)["queue"]), (["第一句", "第二句"], ["第三句"]))
        m.says("答二")
        first, second = [d["turn"] for d in self.page.of("turn_start")]
        self.assertEqual([(d["turn"], d["status"]) for d in self.page.of("done")], [(first, "interrupted")])
        self.assertTrue(until(lambda: self.ctrl.reply == "答二"), self.ctrl.reply)
        self.assertEqual([(t["id"], t["status"], t["assistant"]) for t in self.page("state")["history"]["turns"]],
                         [(first, "interrupted", "从前有座山"), (second, "running", "答二")])
        self.page("stop", {})  # and this one can be stopped as well
        self.assertEqual(self.page("state")["history"]["turns"][-1]["status"], "interrupted")
        self.voice(busy=False, queue=[])

    def test_stopped_before_it_reached_the_model(self):
        m = self.say("第一句")
        m.stop_takes = 0.4
        self.page("stop", {})
        self.page("send", {"text": "第二句", "line": self.first})
        self.assertTrue(until(lambda: self.sb.lines[self.first]._waiting))
        self.page("stop", {})
        d = self.page.got("turn_failed")
        self.assertEqual((d["text"], d["message"], m.sent), ("第二句", "停了，这句没有发出去", ["第一句"]))
        self.voice(busy=False)
        self.assertTrue(until(lambda: not self.ctrl.lines[self.first]["busy"]))

    def test_the_name_of_a_kept_text_sends_all_of_it(self):
        """常用语 (shortcuts.py): typed here or said to the microphone, one name is one text."""
        weekly = "照这周的日报写周报，存成 Word。"
        self.assertEqual(self.page("state")["shortcuts"], [])
        self.assertTrue(self.page("shortcuts/save", {"name": "周报", "text": weekly})["ok"])
        self.assertEqual([s["name"] for s in self.page.got("shortcuts")["list"]], ["周报"])
        self.assertEqual(self.page("state")["shortcuts"][0]["text"], weekly)
        self.assertEqual(self.page("shortcuts/save", {"name": "周报", "text": "x"})["message"], "没有存：已经有一条叫「周报」。")
        self.assertTrue(self.page("shortcuts/save", {"name": "交周报", "text": "周报", "was": ""})["ok"])
        self.assertTrue(self.page("shortcuts/save", {"name": "夜里模式", "text": "不要朗读", "was": ""})["ok"])
        m = self.say("帮我做一下周报")
        self.assertEqual((m.sent, self.page.got("turn_start")["parts"]), ([weekly], [weekly]))
        self.page("send", {"text": "/周报", "line": self.first})  # while it works
        self.assertEqual(self.ctrl.voice()["queue"], [weekly])
        self.page("queue/drop", {"text": weekly})
        m.done()
        self.voice(busy=False)
        self.assertEqual(self.page("state")["chats"][0]["title"], "周报")
        self.assertEqual(self.say("交周报").sent[-1], "周报")  # and not on to the next one
        m.done()
        self.voice(busy=False)
        self.page("send", {"text": "夜里模式", "line": self.first})  # something voice-claude itself does
        self.assertTrue(until(lambda: self.page.of("order")))
        self.assertEqual((self.page.of("order")[-1]["text"], self.ctrl.cfg.read_aloud, len(m.sent)), ("夜里模式", False, 2))
        self.assertTrue(self.page("shortcuts/drop", {"name": "交周报"})["ok"])
        self.assertEqual([s["name"] for s in self.page("state")["shortcuts"]], ["夜里模式", "周报"])

    def test_a_name_ends_what_is_said_by_itself(self):
        """说完了模式: nothing more is waited for after one of them, but it is only words behind others that are held."""
        self.page("shortcuts/save", {"name": "周报", "text": "写周报"})
        self.ctrl.cfg.end_by = "phrase"
        with self.ctrl.lock:
            self.assertEqual(self.ctrl._collect("周报"), "周报")
            self.assertIsNone(self.ctrl._collect("先看日报"))
            self.assertIsNone(self.ctrl._collect("周报"))
            self.assertEqual(self.ctrl._collect("说完了"), "先看日报\n周报")

    def test_a_queued_sentence_keeps_its_file(self):
        """It goes to its own conversation, also when you are in another one by then."""
        f, g = self.work / "图.png", self.work / "表.csv"
        f.write_bytes(b"\x89PNG")
        g.write_text("a", "utf-8")
        a = self.say("第一句")
        self.ctrl.attach_paths([str(f)])
        self.page("send", {"text": "看这张图", "line": self.first})
        self.assertEqual((self.ctrl.voice()["queue"], self.page("state")["attachments"]), (["看这张图（附 图.png）"], []))
        self.ctrl.attach_paths([str(g)])  # for what you write next
        r = self.page("queue/drop", {"text": "看这张图（附 图.png）", "back": True})
        self.assertEqual(r, {"ok": True, "text": "看这张图"})
        self.assertEqual([x["name"] for x in self.page("state")["attachments"]], ["图.png", "表.csv"])
        self.page("attach/remove", {"path": str(g)})
        self.page("send", {"text": "看这张图", "line": self.first})
        self.page("send", {"text": "还有这句", "line": self.first})
        self.page("chats/new", {})
        a.done()
        self.assertTrue(until(lambda: len(a.sent) == 2))
        self.assertEqual(a.sent[1], f"看这张图\n还有这句\n附件（文件路径，用读文件的工具打开）：\n{f}")
        b = self.say("别的事")
        self.assertEqual(b.sent, ["别的事"])

    def test_words_for_a_model_at_work(self):
        """It hears that they wait, and ends its turn for them, also in a conversation you have left. If you have taken
        them back in that moment, it goes on by itself."""
        a = self.say("整理一下")
        turn = self.ctrl._turn_id
        self.page("send", {"text": "标题用红色", "line": self.first})
        self.assertTrue(until(lambda: a.words_for == turn), a.words_for)
        self.page("queue/drop", {"text": "标题用红色"})
        self.assertTrue(until(lambda: a.words_for == ""))
        a.says("先看看。")
        a.done(goes_on=True)
        self.assertTrue(until(lambda: len(a.sent) == 2))
        self.assertEqual(a.sent[1], "（接着做）")
        self.page("send", {"text": "标题用红色", "line": self.first})
        self.page("chats/new", {})
        self.assertTrue(until(lambda: a.words_for not in ("", turn)))
        a.done(goes_on=True)
        self.assertTrue(until(lambda: len(a.sent) == 3))
        self.assertEqual(a.sent[2], "标题用红色")
        a.done(goes_on=True)  # nothing waits for it here
        self.assertTrue(until(lambda: len(a.sent) == 4))
        self.assertEqual(a.sent[3], "（接着做）")
        self.assertEqual([m for m in self.sb.lines[self.first].mailbox if m["kind"] != "info"], [])  # no news: it is still at work

    def test_the_steps_of_a_work(self):
        a = self.say("做三件事")
        self.assertEqual(self.page("history?line=" + self.first)["todos"], {})
        row = lambda text, status: {"content": text, "status": status}
        a.tool("c1", "todo_write", output="记下了", todos=[row("读表", "in_progress"), row("画图", "pending"), row("写结论", "pending")])
        a.tool("c2", "run_shell", command="dir")
        d = self.page.got("todos")
        self.assertEqual((d["now"], d["line"], [t["state"] for t in d["todos"]]), ("第 1 步，共 3 步：读表", self.first, ["doing", "todo", "todo"]))
        self.assertEqual([t["input"]["now"] for t in self.page.of("tool") if t["name"] == "todo_write"], [d["now"]])
        self.page("send", {"text": "做到哪了？", "line": self.first})  # answered by the service, at once
        n = self.page.got("note")["text"]
        self.assertRegex(n, r"^第 1 步，共 3 步：读表。后面是画图、写结论。正在跑命令。这一轮已经做了 \d+ 秒。$")
        out = self.asks()
        self.page("send", {"text": "卡住了吗", "line": self.first})
        self.assertEqual(self.page.got("note", 2)["text"], "第 1 步，共 3 步：读表。后面是画图、写结论。在等你回答。")
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: out))
        self.assertIn("第 1 步，共 3 步：读表", self.sb.background_status_text() + self.sb.lines[self.first].status_text())
        a.tool("c3", "todo_write", output="记下了", todos=[row("读表", "completed"), row("画图", "cancelled"), row("写结论", "in_progress")])
        self.assertEqual(self.page.got("todos", 2)["now"], "第 2 步，共 2 步：写结论")
        self.assertEqual(self.page("history?line=" + self.first)["todos"]["now"], "第 2 步，共 2 步：写结论")
        a.says("好了。")
        a.done()
        self.assertNotIn("now", self.page.got("todos", 3))  # over
        self.voice(busy=False)
        self.assertEqual(a.sent, ["做三件事"])
        self.assertIn("做到哪了", self.say("做到哪了").sent)  # nothing runs: a question for the model
        a.done()
        self.voice(busy=False)

    def test_the_same_steps_again_after_going_back(self):
        steps = [{"content": "读表", "status": "in_progress"}, {"content": "画图", "status": "pending"}]
        a = self.say("做两件事")
        a.tool("c1", "todo_write", output="记下了", todos=steps)
        a.says("读哪张表？")
        a.done()
        self.assertEqual(self.page.got("todos")["now"], "第 1 步，共 2 步：读表")
        self.voice(busy=False)
        self.assertTrue(self.page("rewind", {"line": self.first, "turn": self.page.of("turn_start")[-1]["turn"]})["ok"])
        self.assertNotIn("now", self.page.got("todos", 2))
        self.say("做两件事").tool("c2", "todo_write", output="记下了", todos=steps)
        self.assertEqual(self.page.got("todos", 3)["now"], "第 1 步，共 2 步：读表")

    def test_a_word_to_stop(self):
        a = self.say("做三件事")
        self.page("send", {"text": "标题用红色", "line": self.first})
        self.page("send", {"text": "先停一下", "line": self.first})
        self.voice(busy=False)
        self.assertTrue(until(lambda: "interrupt" in a.calls))
        self.assertEqual((a.sent, self.ctrl.queued), (["做三件事"], []))
        self.assertIn("先停一下", [d["text"] for d in self.page.of("order")])
        self.assertEqual(self.say("停一下").sent[-1], "停一下")  # nothing to stop: a message

    def test_after_an_emergency_stop_nothing_goes_on(self):
        a = self.say("做三件事")
        self.page("send", {"text": "标题用红色", "line": self.first})
        self.page("chats/new", {})
        self.assertTrue(until(lambda: self.ctrl.parked))
        self.page("stop_all", {})
        self.assertTrue(until(lambda: not a.turn_active))
        time.sleep(0.3)
        self.assertEqual((self.ctrl.parked, a.sent), ({}, ["做三件事"]))

    def test_an_order_is_not_a_message(self):
        self.page("send", {"text": "打开设置", "line": self.first})
        self.page("send", {"text": "取消排队", "line": self.first})
        self.assertTrue(until(lambda: "取消排队" in [d["text"] for d in self.page.of("order")]))
        self.assertNotIn("取消排队", self.model().sent)

    def test_files_go_with_the_message_and_show_as_names(self):
        f = self.work / "图.png"
        f.write_bytes(b"\x89PNG")
        self.assertTrue(self.ctrl.attach_paths([str(f)])["ok"])
        self.assertTrue(until(lambda: self.page.of("attachments")))
        self.assertEqual(self.page("state")["attachments"], [{"path": str(f), "name": "图.png", "sound": False}])
        self.assertFalse(self.ctrl.attach_paths([str(self.work)])["ok"])  # a folder
        m = self.say("看这个")
        self.assertIn(str(f), m.sent[0])
        d = self.page.got("turn_start")
        self.assertEqual((d["parts"], d["files"]), (["看这个"], ["图.png"]))
        t = self.page("state")["history"]["turns"][-1]
        self.assertEqual((t["user"], t["files"]), ("看这个", ["图.png"]))
        self.assertTrue(until(lambda: self.page("state")["attachments"] == []))

    def test_a_recording_as_text(self):
        """From the file above the box to the text, stopped once: the model hears nothing of it."""
        self.sb.sounds.desk = desk = FakeDesk()
        f = self.work / "周会.m4a"
        f.write_bytes(b"sound")
        self.assertTrue(self.ctrl.attach_paths([str(f)])["ok"])
        self.assertTrue(self.page("state")["attachments"][0]["sound"])
        desk.go.clear()
        self.assertTrue(self.page("send", {"text": "转成文字", "line": self.first})["ok"])
        self.assertEqual((self.page.got("progress")["text"], self.page.got("tool")["name"]), ("23:10 / 58:12", transcripts.TOOL))
        self.assertEqual(self.page("history?line=" + self.first)["turns"][-1]["progress"], "23:10 / 58:12")
        self.voice(busy=True)
        self.page("stop", {})
        d = self.page.got("done")
        self.assertEqual(d["status"], "interrupted")
        self.assertTrue(until(lambda: not self.sb.lines[self.first].in_turn))
        t = self.page("history?line=" + self.first)["turns"][-1]
        self.assertEqual((t["status"], t["assistant"].split("\n")[-1], self.page.of("note")), ("interrupted", "说「继续」接着转。", []))
        desk.go.set()
        self.assertTrue(self.page("send", {"text": "继续", "line": self.first})["ok"])
        self.assertEqual(self.page.got("done", 2)["status"], "ok")
        self.assertEqual(self.page.got("delivery", 2)["note"]["files"][0]["name"], "周会.txt")
        self.assertEqual((self.model().sent, [a[0] for a in desk.asked]), ([], [["周会.m4a"]] * 2))

    def rec(self, name):
        (f := self.work / name).write_bytes(b"sound")
        self.assertTrue(self.ctrl.attach_paths([str(f)])["ok"])

    def test_recordings_that_wait(self):
        """Two sentences and one piece of work; what is for the model comes after it, and it hears of it. In this conversation, and when you are in another one."""
        self.sb.sounds.desk = desk = FakeDesk()
        for n, elsewhere in enumerate((False, True), 1):
            with self.subTest(elsewhere=elsewhere):
                m = self.say("第一句")
                line, sent = self.ctrl.client.active, len(m.sent)
                for name, said in ((f"甲方{n}.m4a", "转成文字"), (f"乙方{n}.m4a", f"把乙方{n}转成文字"), ("", "再写周报")):
                    if name:
                        self.rec(name)
                    self.assertTrue(self.page("send", {"text": said, "line": line})["ok"])
                self.assertEqual(len(self.ctrl.queued), 3)
                if elsewhere:
                    self.page("chats/new", {})
                    self.assertTrue(until(lambda: self.ctrl.parked))
                m.done()
                self.assertTrue(until(lambda: len(m.sent) > sent))
                self.assertEqual((desk.asked[-1][0], len(desk.asked)), ([f"甲方{n}.m4a", f"乙方{n}.m4a"], n))
                self.assertEqual((m.sent[-1].split("\n")[-1], f"甲方{n}.txt" in m.sent[-1], len(m.sent)), ("再写周报", True, sent + 1))
                self.assertEqual((self.ctrl.queued, self.ctrl.parked), ([], {}))
                self.assertEqual([t["user"].split("\n")[0] for t in self.sb.lines[line].store.turns[-3:]], ["第一句", "转成文字", "再写周报"])
                m.done()
                self.assertTrue(until(lambda: not self.sb.lines[line].in_turn))

    def test_the_first_that_waited_elsewhere_does_not_go_out(self):
        self.sb.sounds.desk = desk = FakeDesk()
        m = self.say("第一句")
        self.page("send", {"text": "写周报", "line": self.first})
        self.rec("甲方.m4a")
        self.page("send", {"text": "转成文字", "line": self.first})
        self.page("chats/new", {})
        self.assertTrue(until(lambda: self.ctrl.parked))
        real, first = self.ctrl.client.say, iter([{"ok": False, "message": "没有余额"}])
        with mock.patch.object(self.ctrl.client, "say", lambda *a, **k: next(first, None) or real(*a, **k)):
            m.done()
            self.assertTrue(until(lambda: desk.asked))
        self.assertEqual((desk.asked[0][0], len(m.sent), self.ctrl.parked), (["甲方.m4a"], 1, {}))

    def test_words_right_after_the_stop(self):
        """马上发, while a recording is made into text."""
        self.sb.sounds.desk = desk = FakeDesk()
        desk.go.clear()
        self.rec("周会.m4a")
        self.page("send", {"text": "转成文字", "line": self.first})
        self.page.got("progress")
        self.page("send", {"text": "先看昨天的邮件", "line": self.first})
        self.assertEqual(self.ctrl.voice()["queue"], ["先看昨天的邮件"])
        self.page("stop", {})
        self.page("send", {"text": "先看昨天的邮件", "line": self.first})
        self.assertTrue(until(lambda: self.model().sent))
        self.assertTrue(self.model().sent[0].endswith("先看昨天的邮件"))
        self.assertEqual(self.page.of("turn_failed"), [])

    def test_a_recording_as_text_without_an_ai(self):
        self.sb.sounds.desk = FakeDesk()
        self.say("你好").done()  # (an empty conversation would be used again)
        self.page.got("done")
        with mock.patch.object(self.sb, "session_factory", mock.Mock(side_effect=RuntimeError("还没有 API key"))):
            self.assertFalse(self.page("send", {"text": "你好", "line": ""})["ok"])
            f = self.work / "周会.m4a"
            f.write_bytes(b"sound")
            self.ctrl.attach_paths([str(f)])
            r = self.page("send", {"text": "把周会.m4a转成文字", "line": ""})
            self.assertTrue(r["ok"], r)
            d = self.page.got("done", 2)
            self.assertEqual((d["status"], d["line"] != self.first), ("ok", True))
        self.assertTrue((self.work / "周会.txt").exists())

    def test_a_message_that_did_not_go_out(self):
        with mock.patch.object(self.ctrl.client, "say", return_value={"ok": False, "message": "没有余额"}):
            self.assertTrue(self.page("send", {"text": "你好", "line": self.first})["ok"])
            self.assertTrue(until(lambda: self.page.of("turn_failed")))
        d = self.page.of("turn_failed")[0]
        self.assertEqual((d["line"], d["text"], d["turn"]), (self.first, "你好", self.page.of("turn_start")[0]["turn"]))
        self.assertIn("没有余额", d["message"])
        self.voice(busy=False)

    def test_what_did_not_go_out_stays_until_it_is_taken_back(self):
        f = self.work / "图.png"
        f.write_bytes(b"\x89PNG")
        self.say("第一句").done()
        self.voice(busy=False)
        for text, files in (("看这个", [str(f)]), ("算了", [])):
            self.ctrl.attach_paths(files)
            with mock.patch.object(self.ctrl.client, "say", return_value={"ok": False, "message": "没有余额"}):
                self.page("send", {"text": text, "line": self.first})
                self.assertTrue(until(lambda: text in [d["text"] for d in self.page.of("turn_failed")]))
            self.assertEqual([x["path"] for x in self.page("state")["attachments"]], files)  # ready for the next try
            self.page("attach/remove", {"path": str(f)})
        self.voice(busy=False)
        self.say("第二句").done()
        turns = self.page("state")["history"]["turns"]
        self.assertEqual([(t["user"], t["status"], t["files"]) for t in turns],
                         [("第一句", "ok", []), ("看这个", "failed", ["图.png"]), ("算了", "failed", []), ("第二句", "ok", [])])
        self.assertEqual(turns[1]["message"], "没有余额")
        self.assertEqual(self.page("unsent/take", {"line": self.first, "turn": turns[1]["id"]}), {"ok": True, "text": "看这个"})
        self.assertEqual([x["name"] for x in self.page("state")["attachments"]], ["图.png"])
        self.assertTrue(self.page("unsent/take", {"line": self.first, "turn": turns[2]["id"], "drop": True})["ok"])
        self.assertFalse(self.page("unsent/take", {"line": self.first, "turn": turns[2]["id"]})["ok"])
        self.assertEqual([t["user"] for t in self.page("state")["history"]["turns"]], ["第一句", "第二句"])

    def test_nothing_is_lost_while_it_cannot_be_sent(self):
        self.ctrl.ready = False
        self.assertEqual(self.page("send", {"text": "你好", "line": self.first})["ok"], False)
        self.ctrl.ready = True
        self.ctrl.daemon_gone = "关了"
        r = self.page("send", {"text": "你好", "line": self.first})
        self.assertEqual((r["ok"], "关了" in r["message"]), (False, True))
        self.ctrl.daemon_gone = ""
        self.assertFalse(self.page("send", {"text": "  ", "line": self.first})["ok"])
        self.assertEqual(self.model().sent, [])

    def test_going_back_to_before_a_sentence(self):
        m = self.say("第一句")
        m.says("好。")
        m.done()
        self.voice(busy=False)
        turn = self.page("state")["history"]["turns"][-1]["id"]
        with mock.patch.object(self.ctrl.client, "rewind", return_value={"ok": True, "message": "撤回了", "text": "第一句"}) as rewind:
            self.assertTrue(self.page("rewind", {"line": self.first, "turn": turn, "text": "第一句"})["ok"])
            self.assertTrue(until(lambda: self.page.of("draft")))
        self.assertEqual(rewind.call_args.kwargs, {"line": self.first, "turn": turn})
        self.assertEqual(self.page.of("draft")[0]["text"], "第一句")
        self.assertTrue(until(lambda: self.first in [d.get("line") for d in self.page.of("reload")]))
        self.assertFalse(self.page("rewind", {"line": self.first})["ok"])  # not known yet


class NobodyTests(Case):
    """No AI is connected, and there has never been one: no conversation either."""

    def make_session(self, line, resume):
        if line.id != "manager":
            raise RuntimeError("还没有 API key")
        return super().make_session(line, resume)

    def test_a_recording_becomes_text_when_you_say_so(self):
        self.sb.sounds.desk = FakeDesk()
        self.assertEqual((self.first, self.page("state")["chats"]), ("", []))
        for said, mode, n in (("转成文字。", "pause", 1), ("重新转，说完了。", "phrase", 2)):
            with self.subTest(said):
                self.ctrl.cfg.end_by = mode
                f = self.work / f"周会{n}.m4a"
                f.write_bytes(b"sound")
                self.ctrl.attach_paths([str(f)])
                self.ctrl.recognizer = mock.Mock(**{"transcribe.return_value": said})
                with self.ctrl.lock:
                    self.ctrl.state = workbench.VoiceLoop.__init__.__globals__["BUSY"]
                    self.ctrl._start_utterance(SAMPLES)
                d, st = self.page.got("done", n), self.page("state")
                self.assertEqual((d["status"], d["line"], [c["line"] for c in st["chats"]]), ("ok", st["active"], [st["active"]]))
                self.assertEqual((st["history"]["turns"][-1]["user"], st["history"]["turns"][-1]["heard"]), (said.split("，")[0], True))
                self.assertTrue((self.work / f"周会{n}.txt").exists())
                self.voice(busy=False)


class WordTests(Case):
    """认错的词 (words.py), from the microphone to the page and back."""

    def setUp(self):
        super().setUp()
        word_lists.use(self)

    def window_config(self):
        cfg = super().window_config()
        cfg.replacements = self.cfg.replacements = {"Cloud": "Claude"}
        return cfg

    def speaks(self, raw):
        """With the microphone; the turn as the page has it."""
        self.ctrl.recognizer = mock.Mock(**{"transcribe.return_value": raw})
        self.ctrl.state = workbench.VoiceLoop.__init__.__globals__["BUSY"]
        m, n = self.model(), len(self.model().sent)
        self.ctrl._utterance(SAMPLES)
        self.assertTrue(until(lambda: len(m.sent) > n), "the message did not reach the model")
        m.done()
        self.voice(busy=False)
        return self.page("state")["history"]["turns"][-1]

    def test_corrected_once_and_right_from_then_on(self):
        turn = self.speaks("帮我查一下裴听兰的资料")
        self.assertEqual((turn["user"], turn["heard"], self.page.got("turn_start")["heard"]), ("帮我查一下裴听兰的资料", True, True))
        r = self.page("words/fix", {"line": self.first, "turn": turn["id"], "text": "帮我查一下裴听澜的资料"})
        self.assertEqual(r, {"ok": True, "message": "", "text": "帮我查一下裴听澜的资料"})
        self.assertEqual({k: v for k, v in self.page.got("word").items() if k != "seq"},
                         {"heard": "裴听兰", "means": "裴听澜", "kept": True, "message": "以后「裴听兰」都写成「裴听澜」", "before": []})
        self.assertEqual(self.page("state")["history"]["turns"][-1]["user"], "帮我查一下裴听澜的资料")
        self.assertEqual(self.speaks("裴听兰来了吗")["user"], "裴听澜来了吗")
        self.assertEqual(self.speaks("裴婷兰来了吗")["user"], "裴听澜来了吗")  # misheard in another way
        self.say("裴听兰").done()  # typed: left as it is
        self.voice(busy=False)
        turn = self.page("state")["history"]["turns"][-1]
        self.assertEqual((turn["user"], turn["heard"]), ("裴听兰", False))

    def test_taken_back_and_said_again(self):
        turn = self.speaks("帮我查一下裴听兰的资料")
        self.page("rewind", {"line": self.first, "turn": turn["id"], "text": turn["user"]})
        self.assertEqual(self.page.got("draft")["text"], "帮我查一下裴听兰的资料")
        self.say("帮我查一下裴听澜的资料，要最近的")
        self.assertEqual(self.page.got("word")["means"], "裴听澜")
        self.assertEqual(self.ctrl._in_box, [])

    def test_corrected_once_more(self):
        """The second wrong word of a sentence that has been put right in the box."""
        turn = self.speaks("把裴听兰的图放到飞叔")
        self.page("rewind", {"line": self.first, "turn": turn["id"], "text": turn["user"]})
        self.page.got("draft")
        self.say("把裴听澜的图放到飞叔").done()
        self.voice(busy=False)
        self.assertEqual(self.page.got("word")["means"], "裴听澜")
        turn = self.page("state")["history"]["turns"][-1]
        self.assertTrue(turn["heard"])  # 改错字 is under it
        self.page("words/fix", {"line": self.first, "turn": turn["id"], "text": "把裴听澜的图放到飞书"})
        self.assertEqual([d["means"] for d in self.page.got("word", 2) and self.page.of("word")], ["裴听澜", "飞书"])

    def test_the_box_was_emptied_first(self):
        """Another person whose name sounds the same: nothing was misheard."""
        turn = self.speaks("问一下张伟")
        with mock.patch.object(self.sb, "learn_words", wraps=self.sb.learn_words) as learn:
            self.page("rewind", {"line": self.first, "turn": turn["id"], "text": turn["user"]})
            self.page.got("draft")
            self.assertTrue(self.page("send", {"text": "问一下张薇", "line": self.first, "anew": True})["ok"])
            self.assertTrue(until(lambda: self.model().sent[-1] == "问一下张薇"))
            time.sleep(0.05)
        learn.assert_not_called()

    def test_not_wanted_and_said_again_as_it_was(self):
        turn = self.speaks("帮我查一下裴听兰的资料")
        self.page("words/fix", {"line": self.first, "turn": turn["id"], "text": "帮我查一下裴听澜的资料"})
        self.assertTrue(self.page("words/drop", {"heard": "裴听兰", "means": "裴听澜", "before": []})["ok"])
        self.page("rewind", {"line": self.first, "turn": turn["id"], "text": "帮我查一下裴听澜的资料"})
        self.assertEqual(self.page.got("draft")["text"], "帮我查一下裴听澜的资料")
        with mock.patch.object(self.sb, "learn_words", wraps=self.sb.learn_words) as learn:
            self.say("帮我查一下裴听澜的资料")
            self.assertTrue(until(lambda: learn.called))
        self.assertEqual(learn.call_args.args, ("帮我查一下裴听兰的资料", "帮我查一下裴听澜的资料", "帮我查一下裴听澜的资料"))
        self.assertEqual([w["heard"] for w in self.page("settings")["words"]], ["Cloud"])

    def test_it_waited_while_you_were_elsewhere(self):
        self.say("第一句")
        self.ctrl.recognizer = mock.Mock(**{"transcribe.return_value": "找裴听兰"})
        self.ctrl._utterance(SAMPLES)
        m = self.model()
        self.page("chats/new", {})
        m.done()
        self.assertTrue(until(lambda: len(m.sent) > 1))
        self.assertTrue(until(lambda: self.sb.lines[self.first].store.turns[-1].get("heard") or self.sb.lines[self.first].store.turns[-1]["user"] != "找裴听兰"))
        self.assertEqual((m.sent[-1], self.sb.lines[self.first].store.turns[-1]["heard"]), ("找裴听兰", "找裴听兰"))

    def test_taken_out_of_the_queue(self):
        self.say("第一句")
        self.ctrl.recognizer = mock.Mock(**{"transcribe.return_value": "找裴听兰"})
        self.ctrl._utterance(SAMPLES)
        self.assertEqual(self.page("queue/drop", {"text": "找裴听兰", "back": True}), {"ok": True, "text": "找裴听兰"})
        self.page("send", {"text": "找裴听澜", "line": self.first})
        self.assertEqual(self.page.got("word")["heard"], "裴听兰")

    def test_what_did_not_go_out(self):
        with mock.patch.object(self.ctrl.client, "say", return_value={"ok": False, "message": "没有余额"}):
            self.ctrl.recognizer = mock.Mock(**{"transcribe.return_value": "找裴听兰"})
            self.ctrl.state = workbench.VoiceLoop.__init__.__globals__["BUSY"]
            self.ctrl._utterance(SAMPLES)
            self.page.got("turn_failed")
        turn = self.page("state")["history"]["turns"][-1]
        self.assertEqual((turn["status"], turn["heard"]), ("failed", True))
        self.page("unsent/take", {"line": self.first, "turn": turn["id"]})
        self.say("找裴听澜")
        self.assertEqual(self.page.got("word")["heard"], "裴听兰")

    def test_on_the_settings_page(self):
        rows = lambda: [(w["heard"], w["means"], w.get("given", False)) for w in self.page("settings")["words"]]
        self.assertEqual(rows(), [("Cloud", "Claude", True)])
        self.assertTrue(self.page("words/save", {"heard": "飞叔", "means": "飞书", "was": ""})["ok"])
        self.assertTrue(self.page("words/save", {"heard": "飞数", "means": "飞书", "was": "飞叔"})["ok"])
        self.assertEqual(self.page("words/save", {"heard": "可以", "means": "刻意"}), {"ok": False, "message": "没有记：「可以」说出来有别的意思。"})
        self.assertEqual(rows(), [("飞数", "飞书", False), ("Cloud", "Claude", True)])
        self.page("words/drop", {"heard": "飞数"})
        self.page("words/drop", {"heard": "Cloud"})
        self.assertEqual(rows(), [("Cloud", "Cloud", False)])
        self.assertEqual(self.page.got("words", 4)["list"], self.page("settings")["words"])
        self.assertEqual(self.ctrl._put_right("用Cloud写"), "用Cloud写")


class RequestTests(Case):
    def test_answered_with_a_click(self):
        self.say("打开记事本")
        got = self.asks()
        card = self.page.of("ask")[0]
        self.assertEqual((card["question"], card["detail"], card["kind"], card["line"]), ("打开记事本？", "细节", "approve", self.first))
        self.assertEqual([c["id"] for c in self.page("state")["asks"]], [card["id"]])  # a page opened now shows it too
        self.assertFalse(self.page("answer", {"id": "other", "yes": True})["ok"])
        self.assertTrue(self.page("answer", {"id": card["id"], "yes": True})["ok"])
        self.assertTrue(until(lambda: got))
        self.assertTrue(got[0][0])
        self.assertTrue(until(lambda: self.page.of("ask_over")))
        self.assertEqual((self.page.of("ask_over")[0]["id"], self.page("state")["asks"]), (card["id"], []))
        self.assertFalse(self.page("answer", {"id": card["id"], "yes": True})["ok"])
        got = self.asks("再打开一个？")
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: got))
        self.assertFalse(got[0][0])

    def test_answered_in_the_text_box(self):
        self.say("打开记事本")
        got = self.asks()
        self.assertTrue(self.page("send", {"text": "可以", "line": self.first, "answering": self.card["id"]})["ok"])
        self.assertTrue(until(lambda: got))
        self.assertTrue(got[0][0])

    def test_what_you_were_already_typing_is_no_answer(self):
        m = self.say("打开记事本")
        got = self.asks()
        self.page("send", {"text": "可以", "line": self.first, "answering": ""})  # begun before the request came up
        self.page("send", {"text": "顺便看看天气", "line": self.first, "answering": self.card["id"]})  # no yes or no
        time.sleep(0.2)
        self.assertEqual(got, [])
        self.assertEqual(self.ctrl.voice()["queue"], ["可以", "顺便看看天气"])
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: got))
        self.assertEqual(m.sent, ["打开记事本"])  # still in the turn

    def test_a_question_wants_words(self):
        self.say("起个名字")
        out = []
        threading.Thread(target=lambda: out.append(self.sb.ask_frontend(self.first, "", "叫什么？", kind="question")), daemon=True).start()
        self.assertTrue(until(lambda: self.card))
        self.assertFalse(self.page("answer", {"id": self.card["id"], "yes": True, "text": " "})["ok"])
        self.assertTrue(self.page("answer", {"id": self.card["id"], "yes": True, "text": "待办.md"})["ok"])
        self.assertTrue(until(lambda: out))
        self.assertEqual((out[0].yes, out[0].text), (True, "待办.md"))

    def test_options_and_several_of_them(self):
        self.say("画一张图")
        out = []

        def ask(**kw):
            n = len(out) + 1
            threading.Thread(target=lambda: out.append(self.sb.control_request(self.first, "ask_user", kw)), daemon=True).start()
            self.assertTrue(until(lambda: self.card or len(out) == n))
            return self.card
        card = ask(question="用哪种颜色？", options=["红：热烈", "蓝", "绿"])
        self.assertEqual((card["kind"], card["options"], card["many"]), ("choose", ["红：热烈", "蓝", "绿"], False))
        self.assertFalse(self.page("answer", {"id": card["id"], "yes": True})["ok"])  # nothing chosen
        self.assertTrue(self.page("answer", {"id": card["id"], "yes": True, "picked": [1]})["ok"])
        self.assertTrue(until(lambda: out))
        self.assertIn("「蓝」", out[0]["message"])
        card = ask(question="要哪些？", options=["红", "蓝", "绿"], many=True)
        self.page("answer", {"id": card["id"], "yes": True, "picked": [0, 2, 7, "x"], "text": "红的大一点"})
        self.assertTrue(until(lambda: len(out) == 2))
        self.assertEqual(out[1]["message"], "用户选了：「红」、「绿」。用户说：「红的大一点」")
        card = ask(question="哪天？", options=["周一", "周二"])
        self.assertTrue(self.page("send", {"text": "第二个", "line": self.first, "answering": card["id"]})["ok"])  # in the text box
        self.assertTrue(until(lambda: len(out) == 3))
        self.assertIn("「周二」", out[2]["message"])
        card = ask(question="哪天？", options=["周一", "周二"])
        self.page("answer", {"id": card["id"], "yes": False})
        self.assertTrue(until(lambda: len(out) == 4))
        self.assertIn("没有回答", out[3]["message"])

    def test_a_no_with_words_and_everything_like_it_allowed(self):
        self.say("打开几个程序")
        got = self.asks(facts={"name": "notepad"})
        self.assertEqual(self.card["always"], "打开程序都允许")
        self.page("answer", {"id": self.card["id"], "yes": False, "text": "改成画图"})
        self.assertTrue(until(lambda: got))
        self.assertIn("改成画图", got[0][1])
        got = self.asks(facts={"name": "mspaint"})
        self.page("answer", {"id": self.card["id"], "yes": True, "always": True})
        self.assertTrue(until(lambda: got))
        self.assertTrue(until(lambda: "以后不问：打开程序" in [d["text"] for d in self.page.of("note")]))
        self.assertTrue(self.sb.gate(self.first, "open_app", "再打开一个？", facts={"name": "calc"})[0])  # not asked any more
        s = self.page("settings")
        self.assertEqual([a["name"] for a in s["allowed"]], ["打开程序"])
        self.assertTrue(self.page("settings", {"name": "forget_allowed", "value": s["allowed"][0]["what"]})["ok"])
        self.assertEqual(self.page("settings")["allowed"], [])
        got = self.asks("又问了？", facts={"name": "calc"})
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: got))

    def test_a_list_of_files_and_the_way_back(self):
        """What you say of the list is to be changed in it. 放回原处 is about what was moved last, 把文件改回去 about what was changed last."""
        for n in ("a.jpg", "b.jpg", "c.pdf"):
            (self.work / n).write_text(n, "utf-8")
        there = lambda: sorted(str(p.relative_to(self.work)).replace("\\", "/") for p in self.work.rglob("*") if p.is_file())  # noqa: E731
        m, out = self.say("整理一下"), []

        def tidy(**rules):
            n = len(out)
            rules = {"files": "*.jpg", "to": "图片", **rules}
            threading.Thread(target=lambda: out.append(self.sb.control_request(self.first, "move_files", {"path": ".", "rules": [rules]})), daemon=True).start()
            self.assertTrue(until(lambda: self.card or len(out) > n), "no list came up")
            return self.card
        for said in ("PDF 不要动", "按年份分就行", "可以，但是 b 不要动", "图片放哪了？"):
            card = tidy()
            self.assertEqual((card["action"], card["kind"], card["question"]), ("move_files", "approve", "要把「work」里的 2 个文件移到里面的「图片」，可以吗？"))
            self.assertTrue(self.page("send", {"text": said, "line": self.first, "answering": card["id"]})["ok"])
            self.assertTrue(until(lambda: len(out) == 1), said)
            self.assertFalse(out[0]["ok"])
            self.assertIn(f"没有同意这张清单，一个文件也没有动。用户说：「{said}」", out.pop()["message"])
        card = tidy()
        for n, said in enumerate(("等一下，我看看", "可以吗？"), 1):  # neither: the card stays
            self.page("send", {"text": said, "line": self.first, "answering": card["id"]})
            self.assertEqual((self.page.got("ask_heard", n)["text"], self.card["id"]), (said, card["id"]))
        self.assertEqual((there(), self.ctrl.voice()["queue"], len(m.sent)), (["a.jpg", "b.jpg", "c.pdf"], [], 1))
        self.page("send", {"text": "好的", "line": self.first, "answering": card["id"]})
        self.assertTrue(until(lambda: out))
        self.assertTrue(out.pop()["ok"])
        self.assertEqual(there(), ["c.pdf", "图片/a.jpg", "图片/b.jpg"])
        m.done()
        # the next turn changes a file
        m = self.say("改一下 c.pdf")
        store = self.sb.lines[self.first].store
        store.record_file_diff(store.turns[-1]["id"], str(self.work / "c.pdf"), b"c.pdf", b"new", existed=True)
        (self.work / "c.pdf").write_bytes(b"new")
        m.done()
        self.voice(busy=False)
        text = lambda: (self.work / "c.pdf").read_text("utf-8")  # noqa: E731
        self.page("send", {"text": "放回原处", "line": self.first})
        self.assertTrue(until(lambda: self.card))  # it is not the last thing that was done to files
        self.assertEqual((self.card["action"], self.card["question"]), ("rewind_files", "要把 a.jpg、b.jpg 放回原处吗？"))
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: there() == ["a.jpg", "b.jpg", "c.pdf"]))
        self.assertEqual(text(), "new")
        self.page("send", {"text": "放回原处", "line": self.first})  # said once more: nothing older goes back
        self.assertTrue(until(lambda: any("已经放回去了" in d["text"] for d in self.page.of("note"))), self.page.of("note"))
        self.page("send", {"text": "把文件改回去", "line": self.first})
        self.assertTrue(until(lambda: self.card))
        self.assertEqual(self.card["question"], "要把文件改回去吗？恢复 c.pdf。")
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: text() == "c.pdf"))
        # what was moved last goes back at once
        m = self.say("再来")
        self.page("answer", {"id": tidy()["id"], "yes": True})
        self.assertTrue(until(lambda: out))
        m.done()
        self.voice(busy=False)
        self.page("send", {"text": "把文件都放回去", "line": self.first})
        self.assertTrue(until(lambda: there() == ["a.jpg", "b.jpg", "c.pdf"]))
        self.assertIsNone(self.card)

    def test_files_that_are_deleted_and_come_back(self):
        test_deletes.bin_in(self, self.tmp)
        for n in ("a.tmp", "b.tmp", "c.pdf"):
            (self.work / n).write_text(n, "utf-8")
        there = lambda: sorted(str(p.relative_to(self.work)).replace("\\", "/") for p in self.work.rglob("*") if p.is_file())  # noqa: E731
        m, out = self.say("清一下"), []

        def delete(files):
            threading.Thread(target=lambda: out.append(self.sb.control_request(self.first, "delete_files", {"path": ".", "files": files})), daemon=True).start()
            self.assertTrue(until(lambda: self.card or out), "no list came up")
            return self.card
        card = delete("*")
        self.assertEqual((card["action"], card["kind"], card["question"], card["always"]), ("delete_files", "approve", "要把「work」里的 1 个文件放进回收站，可以吗？".replace("1 个文件", "c.pdf "), ""))
        self.assertIn("不动：没下载完的 2 个（a.tmp、b.tmp）", card["detail"])
        self.page("send", {"text": "PDF 不要删", "line": self.first, "answering": card["id"]})
        self.assertTrue(until(lambda: out))
        self.assertIn("一个文件也没有动。用户说：「PDF 不要删」", out.pop()["message"])
        card = delete("*.tmp")
        self.page("send", {"text": "都删了吧", "line": self.first, "answering": card["id"]})
        self.assertTrue(until(lambda: out))
        self.assertTrue(out.pop()["ok"])
        self.assertEqual(there(), ["c.pdf"])
        m.done()
        self.voice(busy=False)
        self.page("send", {"text": "把删掉的文件拿回来", "line": self.first})
        self.assertTrue(until(lambda: there() == ["a.tmp", "b.tmp", "c.pdf"]))
        self.assertTrue(until(lambda: any("a.tmp、b.tmp 放回了原处。" in d["text"] for d in self.page.of("note"))), self.page.of("note"))
        self.assertEqual((self.card, len(m.sent)), (None, 1))

    def test_a_notification_while_you_look_at_something_else(self):
        self.say("第一句")
        self.page("chats/new", {})
        with mock.patch.object(notify, "in_sight", return_value=False), mock.patch.object(notify, "main_window", return_value=0), \
                mock.patch.object(self.ctrl.notifier, "show") as show, mock.patch.object(self.ctrl.notifier, "clear") as clear:
            got = self.asks("删掉它？", action="native_shell", line=self.first)
            title, text = show.call_args.args
            self.assertEqual((title.split(" · ")[0], text, show.call_args.kwargs), ("等你回答", "删掉它？", {"sound": True}))
            self.assertNotEqual(self.ctrl.client.active, self.first)
            self.ctrl._notice_clicked()
            self.assertTrue(until(lambda: self.ctrl.client.active == self.first))
            self.page("answer", {"id": self.card["id"], "yes": False})
            self.assertTrue(until(lambda: got))
            clear.assert_not_called()
            got = self.asks("也删掉？", action="native_shell", line=self.first)
        with mock.patch.object(self.ctrl.notifier, "clear") as clear:
            self.assertTrue(until(lambda: clear.called))  # the window is looked at again
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: got))
        self.assertEqual(self.page("settings", {"name": "notify", "value": False})["message"], "通知关掉了。")
        self.assertFalse(self.page("settings")["notify"])

    def test_the_text_box_answers_one_of_several(self):
        """Another conversation's question stays where it is while you answer the one in front."""
        self.say("第一句")
        first = self.asks("删掉它？")
        self.page("chats/new", {})
        there = self.ctrl.client.active
        self.say("第二句")
        second = self.asks("也删掉？", line=there)
        self.assertEqual([c["line"] for c in self.ctrl.cards()], [self.first, there])
        self.assertTrue(self.page("send", {"text": "可以", "line": there, "answering": self.ctrl.cards()[1]["id"]})["ok"])
        self.assertTrue(until(lambda: second))
        self.assertEqual((second[0][0], first, len(self.ctrl.cards())), (True, [], 1))
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: first))

    def test_a_request_nobody_waits_for_any_more_goes_away(self):
        """Its conversation was deleted: the card goes, and the next request is asked, not refused behind your back."""
        self.say("打开记事本")
        old = self.first
        got = self.asks()
        self.assertTrue(self.page("chats/delete", {"line": old}).get("busy"))
        self.assertTrue(self.page("chats/delete", {"line": old, "force": True})["ok"])
        self.assertTrue(until(lambda: got))
        self.assertFalse(got[0][0])
        self.assertTrue(until(lambda: self.page("state")["asks"] == []))
        self.assertTrue(until(lambda: self.page.of("ask_over")))
        self.voice(busy=False, state="idle")
        self.assertNotIn(self.ctrl.client.active, ("", "manager", old))  # there is always a conversation
        self.say("新的一件事")
        got = self.asks("再问一次？")
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: got))
        self.assertTrue(got[0][0])

    def test_two_requests_one_after_the_other(self):
        self.say("做两件事")
        first = self.asks("第一件？")
        second = []
        threading.Thread(target=lambda: second.append(self.sb.gate(self.first, "open_app", "第二件？")), daemon=True).start()
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: self.card and self.card["question"] == "第二件？"))
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: second))
        self.assertEqual((first[0][0], second[0][0]), (False, True))


class ConversationTests(Case):
    def test_a_new_one_reuses_the_empty_one(self):
        self.assertEqual(self.page("chats/new", {})["line"], self.first)
        self.say("你好").done()
        r = self.page("chats/new", {})
        self.assertNotEqual(r["line"], self.first)
        self.assertEqual((r["history"]["turns"], self.ctrl.client.active), ([], r["line"]))
        there = self.tmp / "别处"
        there.mkdir()
        r = self.page("chats/new", {"cwd": str(there)})
        self.assertEqual(Path(r["history"]["chat"]["cwd"]), there)
        self.assertEqual(len(self.page("state")["chats"]), 3)

    def test_leaving_one_that_is_working(self):
        """It goes on in the background; the other one takes what you say at once; back in the first, the rest waits."""
        a = self.say("慢慢来")
        a.says("开始")
        self.page("send", {"text": "做完再做这个", "line": self.first})
        other = self.page("chats/new", {})["line"]
        self.voice(busy=False, queue=[])
        b = self.say("快的")
        self.assertEqual(b.sent, ["快的"])
        b.says("好。")
        b.done()
        a.says("，还在做")
        self.assertEqual(a.sent, ["慢慢来"])
        a.done()  # its waiting sentence goes to it, not to the one in front
        self.assertTrue(until(lambda: len(a.sent) == 2))
        self.assertEqual((a.sent[1], b.sent), ("做完再做这个", ["快的"]))
        a.says("第二件")
        r = self.page("chats/select", {"line": self.first})
        self.assertEqual([(t["user"], t["status"], t["assistant"]) for t in r["history"]["turns"]],
                         [("慢慢来", "ok", "开始，还在做"), ("做完再做这个", "running", "第二件")])
        self.voice(busy=True)
        self.page("send", {"text": "第三件", "line": self.first})
        self.assertEqual((len(a.sent), self.ctrl.voice()["queue"]), (2, ["第三件"]))
        a.done()
        self.assertTrue(until(lambda: len(a.sent) == 3))
        self.assertEqual((a.sent[2], b.sent, other in self.sessions), ("第三件", ["快的"], True))

    def test_leaving_one_that_asks(self):
        """It waits for your answer in the middle of its turn: what you said to it still goes out after that turn."""
        a = self.say("第一句")
        self.page("send", {"text": "第二句", "line": self.first})
        out = self.asks(line=self.first)
        self.page("chats/new", {})
        time.sleep(0.2)
        self.assertEqual(a.sent, ["第一句"])
        self.assertTrue(self.page("answer", {"id": self.card["id"], "yes": True})["ok"])
        self.assertTrue(until(lambda: out))
        a.done()
        self.assertTrue(until(lambda: len(a.sent) == 2))
        self.assertEqual(a.sent[1], "第二句")

    def test_coming_back_to_one_that_asks(self):
        a = self.say("第一句")
        b = self.page("chats/new", {})["line"]
        out = self.asks("跑一遍测试？", "background_job", self.first)
        self.page("chats/select", {"line": self.first})
        self.page("send", {"text": "再加一句", "line": self.first})
        self.voice(busy=True, queue=["再加一句"])
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: out))
        time.sleep(0.2)
        self.assertEqual((a.sent, self.ctrl.state), (["第一句"], "busy"))
        a.says("好了。")
        a.done()
        self.assertTrue(until(lambda: len(a.sent) == 2))
        self.assertEqual((a.sent[1], self.sessions[b].sent), ("再加一句", []))

    def test_a_late_failure_belongs_to_its_own_conversation(self):
        go, real = threading.Event(), self.ctrl.client.say

        def say(line, text, turn=""):
            if line != self.first:
                return real(line, text, turn)
            go.wait(15)
            return {"ok": False, "message": "连不上 DeepSeek"}
        with mock.patch.object(self.ctrl.client, "say", say):
            self.page("send", {"text": "给A的", "line": self.first})
            self.assertTrue(until(lambda: self.page.of("turn_start")))
            self.assertEqual([(t["user"], t["status"]) for t in self.page("state")["history"]["turns"]], [("给A的", "running")])  # on its way
            other = self.page("chats/new", {})["line"]
            b = self.say("给B的")
            go.set()
            d = self.page.got("turn_failed")
        self.assertEqual((d["line"], d["text"], d["message"]), (self.first, "给A的", "连不上 DeepSeek"))
        self.voice(busy=True)  # B goes on
        b.says("好。")
        self.assertTrue(until(lambda: self.ctrl.reply == "好。"), self.ctrl.reply)
        self.assertEqual(len(self.page.of("turn_failed")), 1)
        r = self.page("chats/select", {"line": self.first})
        self.assertEqual([(t["user"], t["status"]) for t in r["history"]["turns"]], [("给A的", "failed")])
        self.assertNotEqual(other, self.first)

    def test_a_refused_one_keeps_its_reason_and_its_buttons_when_the_page_is_loaded_again(self):
        """The record has it, too, as not sent: that one was shown."""
        self.say("第一句").done()
        self.voice(busy=False)
        with mock.patch.object(self.model(), "send", side_effect=RuntimeError("程序退出了，这句没有发出去")):
            self.page("send", {"text": "第二句", "line": self.first})
            d = self.page.got("turn_failed")
        self.assertEqual(self.sb.lines[self.first].store.turns[-1]["assistant"], "（没有发出去）")
        self.voice(busy=False)
        self.say("第三句").done()
        now = self.page("state")["history"]["turns"]
        self.assertEqual([(t["user"], t["status"], t.get("message", "")) for t in now], [("第一句", "ok", ""), ("第二句", "failed", "程序退出了，这句没有发出去"), ("第三句", "ok", "")])
        self.assertEqual(now[1]["id"], d["turn"])

    def test_a_new_one_is_empty(self):
        with mock.patch.object(self.ctrl.client, "say", return_value={"ok": False, "message": "没有余额"}):
            self.page("send", {"text": "你好", "line": self.first})
            self.page.got("turn_failed")
        self.voice(busy=False)
        self.assertNotEqual(self.page("chats/new", {})["line"], self.first)  # what did not go out is still in that one

    def test_the_first_turns_of_a_long_one(self):
        self.patch(mock.patch.object(session_store, "MAX_STORED_TURNS", 2))
        for i in range(4):
            self.say(f"第{i}句").done()
            self.voice(busy=False)
        h = self.page("history?line=" + self.first)
        self.assertEqual((h["earlier"], [t["user"] for t in h["turns"]]), (2, ["第2句", "第3句"]))
        h = self.page(f"history?line={self.first}&earlier=1")
        self.assertEqual((h["earlier"], [t["user"] for t in h["turns"]]), (0, ["第0句", "第1句"]))

    def test_a_new_one_by_voice(self):
        self.say("你好").done()
        self.voice(busy=False)
        self.page("send", {"text": "开个新对话", "line": self.first})
        self.assertTrue(until(lambda: self.ctrl.client.active not in ("", self.first)))
        self.assertTrue(until(lambda: self.page.of("chats") and self.page.of("chats")[-1]["active"] == self.ctrl.client.active))
        self.assertEqual(self.model(self.first).sent, ["你好"])

    def test_back_to_the_manager(self):
        """回到总机: the manager is on the page while you are on it, and stays out of the list."""
        self.say("你好").done()
        self.voice(busy=False)
        self.page("send", {"text": "回到总机", "line": self.first})
        self.assertTrue(until(lambda: self.page.of("chats") and self.page.of("chats")[-1]["active"] == "manager"))
        st = self.page("state")
        self.assertEqual((st["active"], st["history"]["chat"]["title"], st["history"]["chat"]["kind"]), ("manager", "总机", "manager"))
        self.assertEqual([c["line"] for c in st["chats"]], [self.first])
        m = self.say("有哪些项目")
        self.assertIs(m, self.sessions["manager"])
        m.says("还没有项目。")
        m.done()
        self.assertTrue(until(lambda: [d["line"] for d in self.page.of("done")][-1:] == ["manager"]))
        self.voice(busy=False)
        self.assertEqual([t["user"] for t in self.page("state")["history"]["turns"]], ["有哪些项目"])
        self.assertTrue(self.page("chats/select", {"line": self.first})["ok"])
        self.assertEqual(self.page("state")["active"], self.first)

    def test_sending_goes_to_the_conversation_on_the_page(self):
        """The page still shows A while a voice command has already brought B to the front."""
        self.say("你好").done()
        b = self.page("chats/new", {})["line"]
        self.voice(busy=False)
        self.page("send", {"text": "这是给第一个的", "line": self.first})
        self.assertTrue(until(lambda: len(self.sessions[self.first].sent) == 2))
        self.assertEqual((self.sessions[b].sent, self.ctrl.client.active), ([], self.first))

    def test_names_and_deleting(self):
        self.say("你好").done()
        self.voice(busy=False)
        self.assertTrue(self.page("chats/rename", {"line": self.first, "title": "论文"})["ok"])
        self.assertEqual(self.page("state")["chats"][0]["title"], "论文")
        self.assertTrue(self.page("chats/delete", {"line": self.first})["ok"])
        st = self.page("state")  # the last one is gone: an empty one is there
        self.assertEqual((len(st["chats"]), st["history"]["turns"]), (1, []))
        self.assertNotEqual(st["active"], self.first)
        for line in (self.first, "nope", ""):  # a page that still showed it must not bring it back empty
            self.assertFalse(self.page("chats/select", {"line": line})["ok"], line)
            self.assertFalse(self.page("send", {"text": "还在吗", "line": line})["ok"] if line else False)
        self.assertFalse(self.page(f"history?line={self.first}")["ok"])
        self.assertEqual([c["line"] for c in self.page("state")["chats"]], [st["active"]])

    def test_the_list_follows(self):
        n = len(self.page.of("chats"))
        self.say("帮我写一个待办清单")
        self.assertTrue(until(lambda: len(self.page.of("chats")) > n and self.page.of("chats")[-1]["chats"][0]["state"] == "working"))
        self.assertEqual(self.page.of("chats")[-1]["chats"][0]["title"], "帮我写一个待办清单")
        self.model().done()
        self.assertTrue(until(lambda: self.page.of("chats")[-1]["chats"][0]["state"] == "idle"))
        self.assertEqual(self.page.of("chats")[-1]["active"], self.first)


class SettingsTests(Case):
    def test_what_the_page_shows_has_no_keys(self):
        access.set_fish_key("fish-0123456789abcdef0123456789abcdef")
        access.set_search_api_key("sk-bocha-0123456789abcdef")
        s = self.page("settings")
        self.assertNotIn("0123456789", json.dumps(s))
        self.assertTrue(s["keys"]["fish"] and s["keys"]["search"])
        self.assertEqual((s["theme"], s["end_by"], s["read_aloud"], s["engine"]), ("auto", "pause", True, "kokoro"))
        self.assertIn(s["voice"], [v["id"] for v in s["voices"]])
        self.assertEqual({p["id"] for p in s["permissions"]}, set(config.PERMISSION_LABELS))

    def test_every_control_of_the_page_is_known_here(self):
        js = (workbench_server.UI_DIR / "app.js").read_text("utf-8")
        names = re.findall(r"change\('(\w+)'", js)
        self.assertGreater(len(names), 12)
        for name in names:
            self.assertTrue(hasattr(self.ctrl, "_change_" + name), name)
        for name in re.findall(r"action\('(\w+)'", js):
            self.assertIn(name, self.ctrl.ACTIONS)
        routes = {r.split(" /api/")[1] for r in self.ctrl.routes()}
        asked = set(re.findall(r"(?:api|act)\('([\w/]+)", js))
        self.assertGreater(len(asked), 20)
        self.assertEqual(asked - routes, set())

    def test_every_event_is_listened_to(self):
        js = (workbench_server.UI_DIR / "app.js").read_text("utf-8")
        of_turns = set(re.findall(r"^  (\w+)\(d\) \{", re.search(r"^const ON = \{(.*?)^\};", js, re.S | re.M).group(1), re.M))
        others = set(re.findall(r"'(\w+)'", re.search(r"for \(const n of \[\.\.\.Object\.keys\(ON\)(.*?)\]\) events", js, re.S).group(1)))
        here = Path(workbench.__file__).parent
        sent = {n for f in ("workbench.py", "workbench_server.py") for n in re.findall(r'(?:bus\.publish\(|q\.put\(\()"(\w+)"', (here / f).read_text("utf-8"))}
        self.assertGreater(len(sent), 20)
        self.assertEqual((sent | workbench.LINE_EVENTS) - {"hello"} - of_turns - others, set())
        self.assertEqual(others - set(re.findall(r"^    case '(\w+)':", js, re.M)), set())

    def test_changing_them(self):
        self.assertTrue(self.page("settings", {"name": "theme", "value": "dark"})["ok"])
        self.assertIn(("ui", "theme", "dark"), self.saved)
        self.page("settings", {"name": "theme", "value": "pink"})
        self.assertEqual(self.ctrl.cfg.theme, "auto")
        self.page("settings", {"name": "read_aloud", "value": False})
        self.assertEqual((self.ctrl.cfg.read_aloud, self.ctrl.voice()["read_aloud"]), (False, False))
        self.assertIn(("tts", "read_aloud", False), self.saved)
        self.page("settings", {"name": "font_size", "value": 14})
        self.assertTrue(until(lambda: self.page.of("font")))
        self.assertEqual(self.page.of("font")[0]["size"], 14)
        self.page("settings", {"name": "end_by", "value": "phrase"})
        self.page("settings", {"name": "silence", "value": 3})
        self.page("settings", {"name": "speed", "value": 1.2})
        s = self.page("settings")
        self.assertEqual((s["end_by"], s["silence"], s["speed"], s["font_size"]), ("phrase", 3.0, 1.2, 14))
        self.assertFalse(self.page("settings", {"name": "nope", "value": 1})["ok"])
        self.assertFalse(self.page("settings", {"name": "microphone", "value": "x"})["ok"])  # no sound here

    def test_permissions_by_click(self):
        self.assertTrue(self.page("settings", {"name": "permission", "value": {"id": "open_app", "value": "deny"}})["ok"])
        self.assertEqual(self.sb.cfg.permissions["open_app"], "deny")
        self.assertEqual(next(p["value"] for p in self.page("settings")["permissions"] if p["id"] == "open_app"), "deny")
        self.assertFalse(self.page("settings", {"name": "permission", "value": {"id": "open_app", "value": "maybe"}})["ok"])
        self.assertFalse(self.page("settings", {"name": "permission", "value": {"id": "fly", "value": "allow"}})["ok"])
        self.assertIsNone(self.card)  # the click is the yes

    def test_what_is_remembered(self):
        self.assertEqual(self.page("settings")["memory"], {"on": True, "list": []})
        self.assertEqual(self.page("settings", {"name": "remember", "value": {"text": "报告用宋体小四"}})["message"], "记住了：报告用宋体小四")
        self.assertTrue(until(lambda: self.page.of("memory")))
        self.assertEqual(self.page.of("memory")[-1]["texts"], ["报告用宋体小四"])
        self.assertEqual(self.page(f"history?line={self.first}")["remembered"], ["报告用宋体小四"])
        self.assertTrue(self.page("settings", {"name": "remember", "value": {"text": "报告用仿宋", "instead_of": "报告用宋体小四"}})["ok"])
        self.assertEqual([(m["text"], m["folder"]) for m in self.page("settings")["memory"]["list"]], [("报告用仿宋", "")])
        self.assertFalse(self.page("settings", {"name": "remember", "value": {"text": "密码是 hunter2"}})["ok"])
        self.assertTrue(self.page("settings", {"name": "forget", "value": "报告用仿宋"})["ok"])
        self.assertFalse(self.page("settings", {"name": "forget", "value": "报告用仿宋"})["ok"])
        self.assertTrue(self.page("settings", {"name": "memory", "value": False})["ok"])
        self.assertEqual(self.page("settings")["memory"], {"on": False, "list": []})

    def test_the_computer_stays_awake_while_it_works(self):
        self.assertEqual(self.page("settings")["awake"], {"on": True, "why": ""})
        self.say("帮我写一个待办清单")
        self.assertTrue(until(lambda: self.sb.at_work()))
        self.sb.awake.look()  # (the service does so by itself every few seconds)
        self.assertEqual(self.page("settings")["awake"], {"on": True, "why": "「帮我写一个待办清单」还没做完，电脑先不睡"})
        self.assertTrue(until(lambda: len(self.page.of("awake")) == 1), "an open page is drawn anew when the reason changes")
        self.assertEqual(self.page("settings", {"name": "awake", "value": False})["message"], "好，电脑照常睡眠，干活时也一样。")
        self.assertTrue(until(lambda: len(self.page.of("awake")) > 1), "also when the switch was a sentence")
        self.assertEqual((self.page("settings")["awake"], self.ctrl.cfg.keep_awake), ({"on": False, "why": ""}, False))
        self.assertFalse(self.sb.awake.held)

    def test_what_was_said_is_found_and_exported(self):
        store = self.sb.lines[self.first].store
        turn = store.begin_turn("把工资表发我一份")
        store.finish_turn(turn["id"], "做好了。")
        r = self.page("chats/search", {"words": "工资表"})
        self.assertEqual([(c["line"], c["hits"][0]["turn"], c["hits"][0]["text"]) for c in r["chats"]], [(self.first, turn["id"], "把工资表发我一份")])
        self.assertEqual((r["cut"], self.page("chats/search", {"words": "没说过"})["chats"]), (False, []))
        with mock.patch.object(paths, "known_folders", lambda: {"文档": self.tmp}):
            r = self.page("chats/export", {"line": self.first, "title": "工资", "cwd": ""})
        self.assertEqual((r["ok"], Path(r["path"]).name, Path(r["path"]).is_file()), (True, "工资.docx", True))
        self.sb.emit("goto", {"line": self.first, "turn": turn["id"]})
        self.assertEqual({k: self.page.got("goto")[k] for k in ("line", "turn")}, {"line": self.first, "turn": turn["id"]})

    def test_what_a_work_has_come_to(self):
        """交付单: with the turn's end, in the history after that, and a click opens a file wherever it is by now."""
        m = self.say("写周报")
        (self.work / "周报.md").write_text("待补充\n", "utf-8")
        m.tool("c1", "Write", "ok", file_path="周报.md", content="待补充\n")
        m.says("写好了。")
        m.done()
        d = self.page.got("delivery")
        self.assertEqual((d["line"], [(f["name"], f["there"]) for f in d["note"]["files"]]), (self.first, [("周报.md", True)]))
        turn = self.page("state")["history"]["turns"][-1]
        self.assertEqual((turn["id"], {k: turn["note"][k] for k in d["note"]}), (d["turn"], d["note"]))
        did = []
        with mock.patch.object(workbench.opening, "open_file", lambda path, folder=False: did.append((path, folder)) or ""):
            for folder in (False, True):
                self.assertTrue(self.page("delivered", {"line": self.first, "turn": d["turn"], "n": 0, "folder": folder})["ok"])
            self.assertFalse(self.page("delivered", {"line": self.first, "turn": d["turn"], "n": 7})["ok"])
            (self.work / "周报.md").unlink()
            self.assertEqual(self.page("delivered", {"line": self.first, "turn": d["turn"], "n": 0}), {"ok": False, "message": "周报.md 不在了。"})
        self.assertEqual(did, [(str(self.work / "周报.md"), False), (str(self.work / "周报.md"), True)])
        self.page("send", {"text": "交付单", "line": self.first})
        self.assertTrue(until(lambda: any("1 个文件：周报.md。" in str(e.get("text")) for e in self.page.of("note"))), self.page.of("note"))
        self.assertEqual(len(m.sent), 1)

    def test_the_save_dialog(self):
        asked = []
        self.ctrl.window = object()
        self.ctrl._file_dialog = lambda kind, **how: asked.append((kind, how)) or []
        self.assertEqual(self.page("chats/export", {"line": self.first, "title": "a/b", "cwd": str(self.tmp)}), {"ok": True})  # cancelled
        self.assertEqual((asked[0][0], asked[0][1]["directory"], asked[0][1]["save_filename"]), ("SAVE", str(self.tmp), "a b.docx"))
        for name in asked[0][1]["file_types"]:  # as pywebview wants them
            self.assertRegex(name, r"^([\w ]+)\((\*(?:\.(?:\w+|\*))*(?:;\*(?:\.(?:\w+|\*))*)*)\)$")

    def test_the_pages_by_name(self):
        js = (workbench_server.UI_DIR / "app.js").read_text("utf-8")
        pages = dict(re.findall(r"(\w+): '([^']+)'", re.search(r"const PAGES = \{(.*?)\}", js).group(1)))
        self.assertEqual(pages, workbench.SETTINGS_PAGES)
        self.assertIn(f"页：{'、'.join(pages.values())}。", (workbench_server.UI_DIR.parent.parent / "docs" / "guide.md").read_text("utf-8"))
        self.assertEqual(self.ctrl._req_open_settings({"page": "memory"})["message"], "设置的「记忆」打开了")
        self.assertTrue(until(lambda: [d["page"] for d in self.page.of("show_page")] == ["memory"]))
        self.assertTrue(self.ctrl._req_open_settings({})["ok"])
        self.assertTrue(until(lambda: self.page.of("show_page")[-1]["page"] == "settings"))

    def test_search(self):
        self.assertEqual(self.page("settings")["search_order"], "Bing 中国、百度、Parallel（国外）")
        self.assertFalse(self.page("settings", {"name": "search", "value": "bocha"})["ok"])  # no key yet
        self.assertFalse(self.page("settings", {"name": "search_key", "value": "x"})["ok"])
        self.assertTrue(self.page("settings", {"name": "search_key", "value": "sk-bocha-0123456789abcdef"})["ok"])
        self.assertEqual(self.page("settings")["search_order"], "博查、Bing 中国、百度、Parallel（国外）")
        for one in web_search.PROVIDER_NAMES:  # the ones on the page, the last with the key just given
            self.assertTrue(self.page("settings", {"name": "search", "value": one})["ok"], one)
        self.assertEqual(self.page("settings")["search"], "bocha")
        self.sb.cfg.search = {"provider": "百度"}  # written into config.toml by hand
        self.assertEqual(self.page("settings")["search"], "baidu")
        self.assertTrue(self.page("settings", {"name": "search_key", "value": ""})["ok"])
        self.assertEqual(self.page("settings")["keys"]["search"], "")

    def test_voice_keys(self):
        self.assertTrue(self.page("settings", {"name": "fish_key", "value": "fish-0123456789abcdef0123456789abcdef"})["ok"])
        self.assertTrue(self.page("settings")["keys"]["fish"])
        self.page("settings", {"name": "fish_key", "value": ""})
        self.assertEqual(self.page("settings")["keys"]["fish"], "")

    def test_the_voice_of_deepseek(self):
        """Tried first, then read with; its price beside it; a new key is used from the next sentence on; what it reads is
        counted for the conversation in front."""
        with mock.patch.object(tts.DeepSeek, "probe", lambda e, speed=1.0: ""):
            r = self.page("settings", {"name": "engine", "value": "deepseek"})
        self.assertTrue(r["ok"], r)
        s = self.page("settings")
        self.assertEqual((s["engine"], s["engine_price"], s["voice"], [v["name"] for v in s["voices"]]), ("deepseek", "每千字约 0.3 元", "stella", ["海星（女）", "暗潮（男）"]))
        self.assertIn("暗潮", self.page("settings", {"name": "voice", "value": "tide"})["message"])
        self.assertTrue(self.page("providers/key", {"provider": "deepseek", "key": "sk-" + "n" * 32})["ok"])
        self.assertEqual((self.ctrl.speaker.online.voice, self.ctrl.speaker.online.key), ("tide", "sk-" + "n" * 32))
        self.ctrl._on_read(SimpleNamespace(provider="deepseek"), "好" * 500)
        self.assertTrue(until(lambda: self.page.of("spent")))
        self.assertEqual([(d["line"], d["spent"]) for d in self.page.of("spent")], [(self.first, "¥0.15")])
        self.ctrl._on_read(SimpleNamespace(provider=""), "好" * 500)  # nobody knows what this one costs
        self.assertIn("朗读 500 字 · 约 ¥0.15", [r["value"] for r in self.page("usage")["rows"]])
        self.page("settings", {"name": "engine", "value": "kokoro"})
        self.assertEqual(self.page("settings")["engine_price"], "")

    def test_usage_and_actions(self):
        self.assertTrue(self.page("usage")["rows"])
        with mock.patch.object(self.sb, "usage_report", return_value={"ok": True, "balances": {"deepseek": {"amount": 1.5, "currency": "CNY"}}, "top_up": {"deepseek": "https://x"}}):
            self.assertEqual(self.page("usage")["rows"][0], {"name": "DeepSeek 余额", "value": "¥1.50", "warn": True, "pay": "https://x"})
        self.assertFalse(self.page("action", {"name": "nope"})["ok"])
        with mock.patch.object(workbench.update, "check", return_value={"error": "", "newer": False, "current": "0.3.1", "latest": "0.3.1"}):
            r = self.page("action", {"name": "check_update"})
        self.assertEqual((r["ok"], r["newer"]), (True, False))
        self.assertIn("最新", r["message"])
        with mock.patch.object(workbench.os, "startfile", create=True) as start:
            self.assertTrue(self.page("action", {"name": "folder", "line": self.first})["ok"])
        self.assertEqual(Path(start.call_args.args[0]), self.work)

    def test_a_model_for_this_conversation(self):
        r = self.page("providers/switch", {"line": self.first, "provider": "deepseek", "model": "deepseek-v4-pro"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.model().model, "deepseek-v4-pro")
        self.assertTrue(until(lambda: any(c["model"] == "deepseek-v4-pro" for d in self.page.of("chats") for c in d["chats"])))
        self.assertEqual(self.cfg.provider, "deepseek")

    def test_what_is_not_read_out_is_written_for_the_page(self):
        self.assertFalse(self.sb.markdown)
        self.page("settings", {"name": "read_aloud", "value": False})
        self.assertTrue(until(lambda: self.sb.markdown))
        self.page("send", {"text": "打开朗读", "line": self.first})
        self.assertTrue(until(lambda: not self.sb.markdown))
        self.assertTrue(self.ctrl.cfg.read_aloud)
        self.assertEqual(self.page.got("order")["text"], "打开朗读")

    def test_colours_by_voice(self):
        self.assertTrue(self.sb.control_request(self.first, "set_theme", {"theme": "深色"})["ok"])
        self.assertTrue(until(lambda: self.page.of("theme")))
        self.assertEqual((self.page.of("theme")[0]["theme"], self.ctrl.cfg.theme), ("dark", "dark"))
        self.assertFalse(self.sb.control_request(self.first, "set_theme", {"theme": "粉色"})["ok"])


class TaskTests(Case):
    """定时任务, from the clock of the service to the page; the voice is one that writes down what it is given."""

    def setUp(self):
        super().setUp()
        self.clock = Clock("2027-03-03 20:10")
        self.sb.tasks.clock = self.clock
        self.sb.cfg.permissions["schedule"] = "allow"
        self.ctrl.speaker, self.ctrl._heard_aloud = Mouth(), lambda: True

    def set(self, what="查今天的天气", time="09:00", day="每天", **d):
        r = self.sb.control_request(self.first, "schedule_create", {"what": what, "time": time, "day": day, **d})
        self.assertTrue(r["ok"], r)
        return self.sb.tasks.table.tasks[str(self.sb.tasks.table.last_id)]

    def due(self, t, at) -> Scripted:
        self.clock.to(at)
        self.sb.tasks.tick()
        self.assertTrue(until(lambda: not self.sb.tasks.starting and t.chat in self.sessions and self.sessions[t.chat].turn_active), "it did not begin")
        return self.sessions[t.chat]

    def chat(self, t) -> dict:
        return next((c for c in (self.page.of("chats") or [{"chats": []}])[-1]["chats"] if c["line"] == t.chat), {})

    def read(self) -> str:
        return "".join(self.ctrl.speaker.said)

    def test_in_another_conversation_and_then_in_front(self):
        t = self.set(title="天气")
        self.assertTrue(until(lambda: self.page.of("tasks")[-1:] and self.page.of("tasks")[-1]["on"] == 1))
        m = self.due(t, "2027-03-04 09:00")
        self.assertEqual(self.ctrl.client.active, self.first)
        m.says("晴，28 度。")
        m.done()
        self.assertTrue(until(lambda: self.read() == "天气：晴，28 度。"), self.ctrl.speaker.said)
        self.assertTrue(until(lambda: self.chat(t).get("unread") == 1))
        self.assertEqual((self.chat(t)["task"], self.page("state")["tasks"], self.page("state")["active"]),
                         ("1", {"all": 1, "on": 1, "bad": 0, "closed": 0, "ask_closed": True}, self.first))
        self.page("chats/select", {"line": t.chat})
        self.assertTrue(until(lambda: self.chat(t)["unread"] == 0))

        self.ctrl.speaker = Mouth()
        m = self.due(t, "2027-03-05 09:00")  # now you look at it
        self.voice(busy=True)
        self.assertTrue(self.page("send", {"text": "明天的也说说", "line": t.chat})["ok"])
        self.assertTrue(until(lambda: self.ctrl.queued))
        m.says("雨，20 度。")
        m.done()
        self.assertTrue(until(lambda: len(m.sent) == 2), "your words did not go out after it")
        m.says("明天多云。")
        m.done()
        self.voice(busy=False)
        self.assertTrue(until(lambda: "多云" in self.read()))
        self.assertEqual((self.read().count("雨"), self.read().count("多云"), t.last["how"], t.unseen), (1, 1, "ok", False))
        turns = self.page("history?line=" + t.chat)["turns"]
        self.assertEqual([(x["user"], x["assistant"]) for x in turns], [("查今天的天气", "晴，28 度。"), ("查今天的天气", "雨，20 度。"), ("明天的也说说", "明天多云。")])

    def test_a_reminder_until_you_say_so(self):
        self.set("交表", "15:00", "明天", remind_only=True)
        self.clock.to("2027-03-04 15:00")
        self.sb.tasks.tick()
        card = {"task": "1", "text": "交表", "time": "3月4日下午3点"}
        self.assertEqual(self.page.got("reminders")["reminders"], [card])
        self.assertEqual(self.page("state")["reminders"], [card])  # a page that is opened again
        self.assertTrue(until(lambda: self.read() == "提醒你：交表。"))
        self.assertEqual(self.page("send", {"text": "知道了", "line": self.first})["ok"], True)
        self.assertTrue(until(lambda: self.page.of("reminders")[-1]["reminders"] == []))
        self.assertEqual((self.page("tasks")["tasks"], self.model().sent), ([], []))
        self.set("喝水", "16:00", "每天", remind_only=True)
        self.clock.to("2027-03-04 16:00")
        self.sb.tasks.tick()
        self.assertTrue(until(lambda: self.page.of("reminders")[-1]["reminders"]))
        self.assertTrue(self.page("tasks", {"task": "2", "do": "seen"})["ok"])  # its button
        self.assertTrue(until(lambda: self.page.of("reminders")[-1]["reminders"] == []))
        self.assertTrue(self.page("tasks")["tasks"][0]["on"])  # tomorrow again

    def test_its_page(self):
        self.set(title="天气")
        t = self.page("tasks")["tasks"][0]
        self.assertEqual({k: t[k] for k in ("title", "when", "next", "state", "last", "on", "running", "remind", "once")},
                         {"title": "天气", "when": "每天上午9点", "next": "明天（3月4日 周四）上午9点", "state": "", "last": "", "on": True, "running": False, "remind": False, "once": False})
        do = lambda what: self.page("tasks", {"task": "1", "do": what})  # noqa: E731
        self.assertTrue(do("off")["ok"])
        told = lambda: tuple(self.page.of("tasks")[-1][k] for k in ("all", "on", "bad"))  # noqa: E731
        self.assertTrue(until(lambda: told() == (1, 0, 0)))  # still in the sidebar
        self.assertTrue(do("on")["ok"])
        self.assertTrue(do("now")["ok"])
        self.assertTrue(until(lambda: self.page("tasks")["tasks"][0]["state"] == "正在做"))
        self.assertEqual(do("now"), {"ok": False, "message": "正在做。"})
        self.assertTrue(do("delete")["ok"])
        self.assertEqual((self.page("tasks")["tasks"], do("on")["message"]), ([], "这个任务已经不在了"))
        self.assertEqual(self.page("tasks")["more"], "")
        self.sb.tasks.table.others.append({"id": "9", "when": {"every": 3}})
        self.assertEqual(self.page("tasks")["more"], "还有 1 个这一版读不懂，不会做，也没有动。")
        self.sb.tasks.table.others.clear()
        with mock.patch.object(self.sb, "reach", lambda p, cfg=None: (False, "连不上")):
            self.set(title="新闻")
            self.assertTrue(self.page("tasks", {"task": "2", "do": "now"})["ok"])
            self.assertTrue(until(lambda: self.page.of("tasks")[-1]["bad"] == 1))  # nothing of it is in a conversation
        self.assertEqual(self.page("tasks")["tasks"][0]["last"], "今天晚上8点10分没做成：连不上")
        self.assertTrue(until(lambda: told() == (1, 1, 0)))

    def test_the_switch_for_the_closed_state(self):
        entry = []
        self.patch(mock.patch.object(alarm, "register", entry.append))
        self.patch(mock.patch.object(alarm, "not_registered", lambda: "" if entry[-1:] == [True] else "开机启动项不在了"))
        self.set(title="天气")
        self.assertEqual({k: self.page("tasks")[k] for k in ("closed", "startup")}, {"closed": False, "startup": ""})
        self.assertTrue(self.page("tasks", {"task": "", "do": "closed_on"})["ok"])
        self.assertTrue(until(lambda: self.page.of("tasks")[-1]["closed"]))
        self.assertEqual({k: self.page("tasks")[k] for k in ("closed", "startup")}, {"closed": True, "startup": ""})
        entry.append(None)  # somebody has tidied up that folder
        self.assertEqual(self.page("tasks")["startup"], "开机启动项不在了。电脑重启以后，要先打开一次 voice-claude 才会做。")
        self.assertTrue(self.page("tasks", {"task": "", "do": "closed_off"})["ok"])
        self.assertEqual((entry, self.page("tasks")["closed"]), ([True, None, False], False))

    def test_quitting_asks_once_about_the_closed_state(self):
        entry = []
        self.patch(mock.patch.object(alarm, "register", entry.append))
        self.patch(mock.patch.object(alarm, "not_registered", lambda: ""))
        self.set(title="天气")
        self.assertTrue(until(lambda: self.ctrl.tasks["ask_closed"]))
        up = mock.Mock()
        self.patch(mock.patch.object(workbench.notify, "unfold", up))
        self.page("action", {"name": "quit"})
        self.assertTrue(until(lambda: self.page.of("dialog")))
        d = self.page.of("dialog")[0]
        self.assertEqual((d["text"], [b["label"] for b in d["buttons"]]),
                         ("有 1 个定时任务。voice-claude 关着的时候，到点也自己打开来做吗？\n会加一个开机启动项。", ["关着也做", "关着就不做"]))
        self.page("dialog", {"id": d["id"]})  # closed: it stays, and is asked again
        self.assertTrue(until(lambda: self.page.of("dialog_over")))
        self.page("action", {"name": "quit"})
        self.assertTrue(until(lambda: len(self.page.of("dialog")) == 2))
        self.assertEqual((entry, self.ctrl.closing, up.call_count), ([], False, 2))  # not behind a minimised window
        self.page("dialog", {"id": self.page.of("dialog")[1]["id"], "button": "on"})
        self.assertTrue(until(lambda: self.ctrl.closing, 15), "it did not quit")
        self.assertEqual((entry, self.sb.tasks.table.when_closed, len(self.page.of("dialog"))), ([True], True, 2))
        self.assertEqual(self.ctrl.served_until, self.sb.tasks.looked)

    def test_the_window_does_not_open_in_a_task(self):
        t = self.set()
        self.due(t, "2027-03-04 09:00").done()
        self.assertTrue(until(lambda: t.chat not in ("", self.ctrl.client.active) and not t.running))
        self.assertTrue(self.page("chats/delete", {"line": self.first})["ok"])  # the last one of your own
        self.assertTrue(until(lambda: self.ctrl.client.active not in (self.first, t.chat)))


class WindowTests(Case):
    def test_a_question_on_the_page(self):
        out = []
        threading.Thread(target=lambda: out.append(self.ctrl._ask_ok("退回上一个版本", "确定吗？")), daemon=True).start()
        self.assertTrue(until(lambda: self.page.of("dialog")))
        d = self.page.of("dialog")[0]
        self.assertEqual(([b["label"] for b in d["buttons"]], self.page("state")["dialogs"][0]["id"]), (["取消", "确定"], d["id"]))
        self.assertFalse(self.page("dialog", {"id": "other", "button": "yes"})["ok"])
        self.assertTrue(self.page("dialog", {"id": d["id"], "button": "yes"})["ok"])
        self.assertTrue(until(lambda: out))
        self.assertEqual((out, self.page("state")["dialogs"]), ([True], []))
        threading.Thread(target=lambda: out.append(self.ctrl._ask_ok("再问", "")), daemon=True).start()
        self.assertTrue(until(lambda: len(self.page.of("dialog")) == 2))
        self.page("dialog", {"id": self.page.of("dialog")[1]["id"]})  # closed: no
        self.assertTrue(until(lambda: len(out) == 2))
        self.assertFalse(out[1])

    def test_no_page_no_question(self):
        self.leave()
        self.assertIsNone(self.ctrl._dialog("标题", "", [("yes", "确定")]))

    def test_closing_the_window(self):
        with mock.patch.object(self.ctrl, "_request_quit") as asked:
            self.assertFalse(self.ctrl.request_close())  # the page asks first
            self.assertTrue(until(lambda: asked.called))
        self.ctrl.window = window = mock.Mock()
        self.ctrl.quit()
        self.assertTrue(window.destroy.called)
        self.assertTrue(self.ctrl.request_close())  # now it may
        self.assertTrue(until(lambda: self.page.of("closing")))

    def leave(self):
        """The page is gone; the server notices when it next writes to it."""
        self.page.close()
        self.assertTrue(until(lambda: self.ctrl.bus.publish("wake") or not self.ctrl.bus.listeners))

    def test_a_page_that_never_came_up_does_not_keep_it_open(self):
        self.leave()
        self.ctrl.window = window = mock.Mock()
        self.assertFalse(self.ctrl.request_close())
        self.assertTrue(until(lambda: window.destroy.called))
        self.assertTrue(self.server.finished.wait(15))  # and the service goes with it
        self.assertEqual(self.ctrl.served_until, self.sb.tasks.looked)

    def test_quitting_asks_about_what_still_runs(self):
        self.say("慢慢来")
        self.assertTrue(self.page("action", {"name": "quit"})["ok"])
        self.assertTrue(until(lambda: self.page.of("dialog")), "it did not ask")
        d = self.page.of("dialog")[0]
        self.assertIn("正在回答", d["text"])
        self.page("dialog", {"id": d["id"], "button": "no"})
        self.assertTrue(until(lambda: self.page.of("dialog_over")))
        time.sleep(0.1)
        self.assertFalse(self.ctrl.closing or self.server.finished.is_set())
        self.page("action", {"name": "quit"})
        self.assertTrue(until(lambda: len(self.page.of("dialog")) == 2))
        self.page("dialog", {"id": self.page.of("dialog")[1]["id"], "button": "yes"})
        self.assertTrue(until(lambda: self.ctrl.closing, 15), "it did not quit")
        self.assertTrue(self.server.finished.wait(15))
        self.assertTrue(until(lambda: self.page.of("closing")))

    def test_the_service_goes_away(self):
        self.server.shutdown()
        self.assertTrue(until(lambda: self.ctrl.voice()["gone"]))
        self.assertTrue(until(lambda: (self.page.of("voice") or [{}])[-1].get("gone")))
        self.assertTrue(self.page("state")["ok"])  # the page can still be loaded
        self.assertFalse(self.page("send", {"text": "你好", "line": self.first})["ok"])

    def test_what_still_waits_when_it_goes_away_comes_back_into_the_box(self):
        self.say("第一句")
        self.page("send", {"text": "给第一个的", "line": self.first})
        self.page("chats/new", {})
        self.say("第二句")
        f = self.work / "图.png"
        f.write_bytes(b"\x89PNG")
        self.ctrl.attach_paths([str(f)])
        self.page("send", {"text": "排队的一大段", "line": self.ctrl.client.active})
        self.ctrl.held.append("说了一半")
        self.server.shutdown()
        self.assertEqual(self.page.got("draft")["text"], "排队的一大段\n说了一半\n给第一个的")
        self.assertEqual((self.ctrl.voice()["queue"], self.ctrl.parked), ([], {}))
        self.assertEqual([x["name"] for x in self.ctrl._files()], ["图.png"])

    def test_a_half_said_sentence_can_be_taken_back(self):
        self.ctrl.held[:] = ["说了一半", "又一半"]
        self.assertEqual(self.ctrl.voice()["queue"], ["（没说完）说了一半", "（没说完）又一半"])
        self.assertEqual(self.page("queue/drop", {"text": "（没说完）又一半", "back": True}), {"ok": True, "text": "又一半"})
        self.assertFalse(self.page("queue/drop", {"text": "说了一半"})["ok"])
        self.page("stop", {})
        self.assertEqual(self.ctrl.held, [])

    def test_notes_are_not_shown_twice(self):
        for text in ("· 麦克风：x", "（撤销了排队：x）", "—— 撤回 ——", ""):
            self.ctrl._note(text)
        self.ctrl._note("（换到 DeepSeek 了）")
        self.assertTrue(until(lambda: self.page.of("note")))
        self.assertEqual([d["text"] for d in self.page.of("note")], ["换到 DeepSeek 了"])  # nor the greeting of the service

    def test_the_voice_buttons_without_sound(self):
        for path in ("voice/tap", "voice/talk", "voice/mute"):
            r = self.page(path, {})
            self.assertEqual((r["ok"], "语音没有加载" in r["message"]), (False, True))

    def test_sound_that_does_not_load_leaves_a_window_to_type_in(self):
        with mock.patch.object(self.ctrl, "_open_sound", side_effect=FileNotFoundError("缺少语音模型")):
            self.ctrl._start_sound()
        v = self.ctrl.voice()
        self.assertEqual((v["ready"], v["loading"], v["problem"]), (False, False, "缺少语音模型"))
        self.say("打字还能用")

    def test_the_voice_buttons_with_it(self):
        self.ctrl.voice_ready = True
        with mock.patch.object(self.ctrl, "_on_tap") as tap, mock.patch.object(self.ctrl, "_on_double") as double:
            self.assertTrue(self.page("voice/tap", {})["ok"])
            self.assertTrue(self.page("voice/talk", {})["ok"])
        self.assertTrue(tap.called and double.called)
        self.page("voice/mute", {})
        self.assertTrue(self.ctrl.voice()["muted"])

    def test_what_you_are_saying_is_on_the_page(self):
        self.ctrl.voice_ready = True
        for text in ("帮我查一下", "帮我查一下高铁"):
            self.ctrl.ui_q.put(("hearing", text))
        self.assertTrue(until(lambda: len(self.page.of("hearing")) == 2))
        self.assertEqual([d["text"] for d in self.page.of("hearing")], ["帮我查一下", "帮我查一下高铁"])
        self.assertEqual(self.page("state")["hearing"], "帮我查一下高铁")  # for a page that is loaded meanwhile
        self.assertFalse(self.page("voice/drop", {})["ok"])  # it has been sent
        c = self.ctrl
        c.endpointer, c.recognizer, c.player, c.speaker = mock.Mock(floor=0.001, level_ratio=2.0, min_level=0.003), mock.Mock(), mock.Mock(), mock.Mock()
        c.state, c.record_buf = RECORDING, []
        with mock.patch.object(voice_loop.audio, "tone"):
            self.assertTrue(self.page("voice/drop", {})["ok"])
        self.assertEqual(self.ctrl.state, IDLE)
        self.ctrl.ui_q.put(("hearing", ""))
        self.assertTrue(until(lambda: self.page.of("hearing")[-1]["text"] == ""))

    def test_the_words_while_you_speak_are_switched(self):
        self.assertTrue(self.page("settings")["live_text"])
        self.assertEqual(self.page("settings", {"name": "live_text", "value": False})["message"], "边说边出字关掉了，说完才出字。")
        self.assertEqual((self.page("settings")["live_text"], self.ctrl.cfg.live_text), (False, False))
        self.assertIn(("audio", "live_text", False), self.saved)
        self.assertEqual(self.sb.control_request(self.first, "set_live_text", {"on": True})["message"], "边说边出字打开了。")  # as the model's tool does
        self.assertTrue(self.ctrl.cfg.live_text)
        self.assertTrue(self.page("send", {"text": "关掉边说边出字", "line": self.ctrl.client.active})["ok"])
        self.assertTrue(until(lambda: not self.ctrl.cfg.live_text))

    def test_it_never_opens_in_a_test(self):
        self.assertEqual(workbench.unavailable(), testing.REFUSAL)
        with self.assertRaises(RuntimeError):
            workbench.WorkbenchApp(self.cfg).run()

    def test_which_window_opens(self):
        from voiceclaude import __main__ as entry
        opened, said, left, crash = [], [], [], [None]

        def window(name):
            def run(*how):
                opened.append((name, *how))
                if crash[0]:
                    raise crash[0]
            return lambda cfg, woken, from_standby, by_alarm: SimpleNamespace(run=lambda: run(woken, from_standby, by_alarm), _note=said.append, served_until=5.0 * len(opened))

        def start(args, why="", standby_there=False, mutex=1):
            with mock.patch.object(workbench, "unavailable", return_value=why), mock.patch.object(workbench, "WorkbenchApp", window("workbench")), \
                    mock.patch("voiceclaude.app.App", window("classic")), mock.patch.object(entry, "end_soon"), mock.patch.object(alarm, "start", left.append), \
                    mock.patch("voiceclaude.standby.hold_mutex", return_value=mutex) as held, mock.patch("voiceclaude.standby.standby_running", return_value=standby_there), \
                    mock.patch.object(entry.logging, "FileHandler", lambda *a, **k: mock.Mock()), mock.patch.object(entry, "tell") as told, \
                    mock.patch.object(entry.logging, "basicConfig", lambda **k: None), mock.patch.object(entry.config, "load", config.Config), \
                    mock.patch("sys.argv", ["voiceclaude", *args]):
                try:
                    entry.main()
                finally:
                    self.assertEqual(held.call_args.kwargs, {"exclusive": "--alarm" in args})
                    self.told = told.call_count
        for args, why, there, want in (([], "", True, ("workbench", False, False, False)), ([], "没有 WebView2", False, ("classic", False, False, False)),
                                       (["--classic"], "", False, ("classic", False, False, False)), (["--woken", "--standby"], "", True, ("classic", True, True, False)),
                                       (["--alarm"], "", False, ("workbench", False, False, True)), (["--alarm"], "", True, ("workbench", False, True, True))):
            start(args, why, there)
            self.assertEqual(opened[-1], want, args)
        self.assertEqual(said, ["没有 WebView2"])  # by the small window, where the other one was wanted
        self.assertEqual(left[1:], [5.0, 10.0, 15.0, 20.0, 25.0])  # each leaves an alarm behind, which goes on where its service ended
        self.assertAlmostEqual(left[0], time.time(), delta=5)  # (nothing is known of that)
        opened.clear()
        start(["--alarm"])
        self.assertAlmostEqual(left.pop() - alarm.AHEAD, time.time(), delta=5)  # its service never came up: not once more for the same time
        opened.extend([("workbench",)] * 5)

        start(["--alarm"], mutex=None)  # you have opened one in this very moment
        start([], mutex=None)  # but never nothing at all when you start it yourself
        self.assertEqual(len(opened), 7)
        crash[0] = RuntimeError("no page")
        for args, told in ((["--alarm"], 0), ([], 1)):  # nobody is there to close a box of the alarm's
            with self.assertRaises(RuntimeError), mock.patch.object(entry.logging, "exception"):
                start(args)
            self.assertEqual((self.told, len(left)), (told, 8 + told))

    def test_it_does_not_even_get_that_far(self):
        """A broken file of settings, or a library that is missing: said in a box, unless the alarm has opened it, and the alarm waits on in either
        case (the box holds the window's place, and the one before has ended by then)."""
        from voiceclaude import __main__ as entry
        left, order = [], []
        for args, broken in ((["--alarm"], "config"), ([], "config"), (["--alarm"], "app"), ([], "app")):
            left.clear(), order.clear()
            with self.subTest(args=args, broken=broken), mock.patch.object(workbench, "unavailable", return_value="没有 WebView2"), \
                    mock.patch.dict("sys.modules", {"voiceclaude.app": None} if broken == "app" else {}), mock.patch.object(entry, "end_soon"), \
                    mock.patch.object(alarm, "start", lambda since: (left.append(since), order.append("alarm"))), mock.patch.object(entry, "tell", lambda text: order.append("box")), \
                    mock.patch("voiceclaude.standby.hold_mutex", return_value=1), mock.patch("voiceclaude.standby.standby_running", return_value=False), \
                    mock.patch.object(entry.logging, "FileHandler", lambda *a, **k: mock.Mock()), mock.patch.object(entry.logging, "basicConfig", lambda **k: None), \
                    mock.patch.object(entry.config, "load", side_effect=ValueError("第 3 行") if broken == "config" else config.Config), mock.patch("sys.argv", ["voiceclaude", *args]), \
                    self.assertLogs(level="ERROR"), self.assertRaises(SystemExit) as gone:
                entry.main()
            self.assertEqual((order, gone.exception.code), (["alarm"] if args else ["box", "alarm"], 1))
            self.assertAlmostEqual(left[0], time.time() + (alarm.AHEAD if args else 0), delta=5)

    def test_why_it_cannot_open(self):
        class Blocked:  # Windows does not let .NET load files that came in a zip from another computer
            def __getattr__(self, name):
                raise RuntimeError("Python.Runtime.dll")
        with mock.patch.object(testing, "under_test_runner", return_value=False), mock.patch.object(webwindow, "missing", return_value="") as missing:
            for platforms, why in ((SimpleNamespace(winforms=1), ""), (Blocked(), "Python.Runtime.dll")):
                with mock.patch.dict("sys.modules", {"webview": mock.Mock(), "webview.platforms": platforms}), mock.patch.object(workbench.log, "warning"):
                    said = workbench.unavailable()
                self.assertEqual((bool(said), why in said, "修复安装" in said), (bool(why), True, bool(why)), said)
            missing.return_value = "电脑上没有 Edge WebView2"
            self.assertEqual(workbench.unavailable(), "工作台打不开：电脑上没有 Edge WebView2。")


class AlarmTests(unittest.TestCase):
    """The page's window as the alarm opens it (more in test_voice_loop.py)."""

    def test_minimised_and_the_keyboard_stays_where_it_was(self):
        for by_alarm in (True, False):
            webview = mock.MagicMock()
            win = webview.create_window.return_value
            win.events = SimpleNamespace(closing=Event(), loaded=Event(), shown=Event())
            with mock.patch.object(testing, "under_test_runner", return_value=False), mock.patch.dict("sys.modules", {"webview": webview}), \
                    mock.patch.object(workbench, "make_http_server"), mock.patch.object(workbench.WorkbenchController, "start"), mock.patch.object(workbench.WorkbenchController, "quit"), \
                    mock.patch.object(workbench.notify, "hands_off") as hands, mock.patch.object(workbench.threading, "Timer") as later, mock.patch.object(workbench.webwindow, "start", lambda *a, **k: [f() for f in win.events.shown.calls]):
                app = workbench.WorkbenchApp(config.Config(), by_alarm=by_alarm)
                app.ctrl.served_until = 3.5
                app.run()
            self.assertEqual((webview.create_window.call_args.kwargs["minimized"], hands.called, app.served_until), (by_alarm, by_alarm, 3.5))
            self.assertEqual([c.args for c in later.call_args_list], [(0.5, hands.return_value)] * by_alarm)

    def test_gone_again_before_it_is_there(self):
        """No service: it has quit before the window was made, and one that is started then could not be closed any more."""
        webview = mock.MagicMock()

        def start(ctrl):
            ctrl._closing = True
        with mock.patch.object(testing, "under_test_runner", return_value=False), mock.patch.dict("sys.modules", {"webview": webview}), mock.patch.object(workbench, "make_http_server"), \
                mock.patch.object(workbench.WorkbenchController, "start", start), mock.patch.object(workbench.WorkbenchController, "quit"), mock.patch.object(workbench.notify, "hands_off"), \
                mock.patch.object(workbench.webwindow, "start") as shown:
            workbench.WorkbenchApp(config.Config(), by_alarm=True).run()
        shown.assert_not_called()

    def controller(self, **kw):
        c = workbench.WorkbenchController(config.Config(), **kw)
        self.addCleanup(c.client.close)
        return c

    def test_no_talk_key_until_you_look_at_it(self):
        """The workbench starts its sound in a way of its own (_start_sound), not by VoiceLoop._load."""
        c = self.controller(by_alarm=True)
        with mock.patch.object(c, "_open_sound"), mock.patch.object(c, "_open_microphone") as mic, mock.patch.object(c, "_start_hotkeys") as keys:
            c._start_sound()
            self.assertTrue(c.voice_ready)
            keys.assert_not_called()
            c._looked_at()
            self.assertTrue(until(lambda: keys.called))
            mic.assert_called_once_with()

    def test_no_microphone_when_you_look_at_it(self):
        c = self.controller(by_alarm=True)
        with mock.patch.object(c, "_open_sound"), mock.patch.object(c, "_open_microphone", side_effect=RuntimeError("没有可用的麦克风")), mock.patch.object(c, "_start_hotkeys") as keys, \
                self.assertLogs("voiceclaude", "ERROR"):
            c._start_sound()
            c._looked_at()
            self.assertTrue(until(lambda: c.voice_problem))
        self.assertEqual((c.voice_ready, c.voice_problem, keys.called), (False, "没有可用的麦克风", False))

    def test_it_stays_once_you_have_looked_at_it(self):
        """Opened while standby was listening, it takes the wake word over; but it does not close under you with what you have typed."""
        c = self.controller(by_alarm=True, from_standby=True)
        self.assertTrue(c.from_standby)
        c._looked_at()
        self.assertEqual((c.from_standby, c.by_alarm), (False, False))

    def test_without_a_service_it_goes(self):
        for by_alarm in (True, False):
            c = self.controller(by_alarm=by_alarm)
            with mock.patch.object(c, "_connect", side_effect=ConnectionError("后台服务起不来")), self.assertLogs("voiceclaude", "ERROR"):
                c._start()
            self.assertEqual((("call", c.quit) in list(c.ui_q.queue), c.problem), (by_alarm, "" if by_alarm else "后台服务起不来"))


class Event:
    def __init__(self):
        self.calls = []

    def __iadd__(self, f):
        self.calls.append(f)
        return self


class DeepSeekTests(Case):
    """The page over the real engine: only the vendor is scripted."""

    def setUp(self):
        self.script, self.payloads = [], []
        self.patch(mock.patch.object(native_api, "stream", self.llm))
        super().setUp()

    def make_session(self, line, resume):
        if line.kind == MANAGER:
            return super().make_session(line, resume)
        s = self.sessions[line.id] = self.sb._claude_session(line, resume)
        return s

    def llm(self, url, key, payload, on_delta, stop):
        self.payloads.append(json.loads(json.dumps(payload)))
        self.assertEqual(key, KEY)
        step = self.script.pop(0)
        if isinstance(step, str):
            for i in range(0, len(step), 3):
                on_delta(step[i:i + 3])
            step = {"content": step, "tool_calls": [], "finish": "stop"}
        return {"usage": {"input": 5, "output": 2, "cache_read": 0, "cache_write": 0}, **step}

    @staticmethod
    def call(name, _id="c1", **args):
        return {"content": "", "finish": "tool_calls", "tool_calls": [
            {"id": _id, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}

    def test_a_file_is_changed_only_after_the_yes_and_can_be_put_back(self):
        f = self.work / "待办.md"
        f.write_text("# 待办\n- 旧\n", "utf-8")
        edit = self.call("edit_file", path="待办.md", old_text="- 旧", new_text="- 新")
        self.script = [edit, "没有改。", {**edit}, "改好了。"]
        self.assertTrue(self.page("send", {"text": "把旧改成新", "line": self.first})["ok"])
        self.assertTrue(until(lambda: self.card), "it did not ask")
        self.assertIn("待办.md", self.card["question"])
        self.assertIn("+- 新", self.card["detail"])
        self.assertEqual(f.read_text("utf-8"), "# 待办\n- 旧\n")
        self.page("answer", {"id": self.card["id"], "yes": False})
        self.assertTrue(until(lambda: self.page.of("done")))
        self.assertEqual((f.read_text("utf-8"), self.page.of("diff")), ("# 待办\n- 旧\n", []))
        self.voice(busy=False)

        self.assertTrue(self.page("send", {"text": "改吧", "line": self.first})["ok"])
        self.assertTrue(until(lambda: self.card))
        self.page("answer", {"id": self.card["id"], "yes": True})
        self.assertTrue(until(lambda: len(self.page.of("done")) == 2))
        self.assertEqual(f.read_text("utf-8"), "# 待办\n- 新\n")
        d = self.page.of("diff")[0]
        turn = self.page("state")["history"]["turns"][-1]
        self.assertEqual((d["turn"], d["id"], d["action"]), (turn["id"], turn["diffs"][0]["id"], "edit"))
        self.assertEqual((turn["assistant"], turn["status"]), ("改好了。", "ok"))
        self.voice(busy=False)

        self.cfg.permissions["native_write"] = "deny"  # for what the model wants; this is the user's own click
        asked = len(self.page.of("ask"))
        for yes in (False, True):
            out = []
            threading.Thread(target=lambda: out.append(self.page("rollback", {"line": self.first, "turn": turn["id"]})), daemon=True).start()
            self.assertTrue(until(lambda: self.card), "it did not ask")
            self.assertEqual((self.card["question"], self.card["detail"]), (f"要把文件改回去吗？恢复 {f.name}。", str(f)))
            self.page("answer", {"id": self.card["id"], "yes": yes})
            self.assertTrue(until(lambda: out))
            self.assertEqual((out[0]["ok"], out[0]["message"]), (yes, f"恢复了 {f.name}。" if yes else "文件没有改。"))
            self.assertEqual(f.read_text("utf-8"), "# 待办\n- 旧\n" if yes else "# 待办\n- 新\n")
            self.voice(busy=False)
        self.assertEqual(len(self.page.of("ask")), asked + 2)  # once each
        self.assertEqual(f.read_text("utf-8"), "# 待办\n- 旧\n")
        self.assertTrue(self.page("state")["history"]["turns"][-1]["rolled_back"])
        self.assertTrue(until(lambda: any(d.get("line") == self.first for d in self.page.of("reload"))))  # the page shows it

    def test_going_back_drops_the_sentence_from_what_the_model_sees(self):
        self.script = ["一。", "二。", "三。"]
        for n, text in enumerate(("第一句", "第二句"), 1):
            self.page("send", {"text": text, "line": self.first})
            self.assertTrue(until(lambda: len(self.page.of("done")) == n))
            self.voice(busy=False)
        turns = self.page("state")["history"]["turns"]
        self.page("rewind", {"line": self.first, "turn": turns[1]["id"], "text": "第二句"})
        self.assertTrue(until(lambda: self.page.of("draft")))
        self.assertEqual(self.page.of("draft")[0]["text"], "第二句")
        self.assertEqual([t["user"] for t in self.page("state")["history"]["turns"]], ["第一句"])
        self.page("send", {"text": "改过的第二句", "line": self.first})
        self.assertTrue(until(lambda: len(self.page.of("done")) == 3))
        said = [m["content"] for m in self.payloads[-1]["messages"] if m["role"] == "user"]
        self.assertEqual((len(said), "第一句" in said[0], "改过的第二句" in said[1]), (2, True, True))

    def test_usage_comes_with_its_turn(self):
        self.script = ["好。"]
        self.page("send", {"text": "你好", "line": self.first})
        self.assertTrue(until(lambda: self.page.of("usage")))
        d = self.page.of("usage")[0]
        self.assertEqual((d["line"], d["turn"]), (self.first, self.page("state")["history"]["turns"][-1]["id"]))
        self.assertIn("输出 2", d["text"])
        self.assertIn("不到 1 分钱", d["text"])
        self.assertEqual((d["spent"], self.page("state")["history"]["spent"]), ("", ""))
        self.assertEqual(self.page("history?line=" + self.first)["turns"][-1]["used"], d["text"])  # still there when the page is opened again
        store = self.sb.lines[self.first].store
        store.note_used(store.turns[-1]["id"], {"input": 9, "output": 3}, None, 0.35)
        h = self.page("history?line=" + self.first)
        self.assertEqual((h["spent"], h["turns"][-1]["used"]), ("¥0.35", "输入 9 · 输出 3 · 约 ¥0.35"))


if __name__ == "__main__":
    unittest.main()
