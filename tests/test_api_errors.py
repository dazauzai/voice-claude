"""A vendor refusing the request (DeepSeek's 402 for no balance, a bad key's 401, a rate limit's 429): Claude Code
streams no text then, so the turn ended empty. The stream shapes below are what Claude Code 2.1 emits in stream-json
against an endpoint answering with DeepSeek's error bodies (probed against a local fake endpoint)."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, network, paths
from voiceclaude.claude import ClaudeSession
from voiceclaude.line import Line


def synthetic(text):
    return {"type": "assistant", "error": "unknown", "is_api_error_message": True, "parent_tool_use_id": None,
            "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": text}]}}


def result(text, status, interrupted=False):
    return {"type": "result", "subtype": "success", "is_error": True, "terminal_reason": "api_error",
            "api_error_status": status, "result": text, "usage": {}, "modelUsage": {}, "total_cost_usd": 0}


def retry(status, error, attempt):
    return {"type": "system", "subtype": "api_retry", "attempt": attempt, "max_retries": 10, "retry_delay_ms": 500,
            "error_status": status, "error": error}


class Pipe:
    def __init__(self):
        self.lines = []

    def write(self, t):
        self.lines.append(t)

    def flush(self):
        pass


class Proc:
    def __init__(self):
        self.stdin = Pipe()

    def poll(self):
        return None


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        mock.patch.object(paths, "LINES_DIR", self.tmp / "lines").start()
        self.events = []

    def tearDown(self):
        mock.patch.stopall()

    def session(self, provider="deepseek", method="key"):
        s = ClaudeSession(config.Config(), "P", lambda k, d: self.events.append((k, d)), line_id="l1", provider=provider)
        s.access_method = method
        s.proc = Proc()
        s.turn_active = True
        return s

    def kinds(self):
        return [k for k, d in self.events]

    def test_nobody_answered(self):
        asked = []
        with mock.patch.object(network, "explain", lambda *a: asked.append(a) or "电脑没有联网：看看 Wi-Fi 或者网线。"):
            for provider, text in (("claude", "API Error: Unable to connect to API (ConnectionRefused)"), ("deepseek", "API Error: Request timed out"), ("claude", "API Error: odd")):
                self.session(provider)._handle(result(text, None))
        self.assertEqual([d["text"] for k, d in self.events if k == "api_error"], ["电脑没有联网：看看 Wi-Fi 或者网线。"] * 2 + ["Claude 出错了：API Error: odd"])
        self.assertEqual([a[:2] + a[3:4] for a in asked], [("https://api.anthropic.com", "Claude", False), ("https://api.deepseek.com/v1/chat/completions", "DeepSeek", True)])

    def test_stopped_while_it_is_looked_at(self):
        """That takes seconds. 停 counts in the meantime, and after 全部停下 the end is not the next process's."""
        nobody = result("API Error: Unable to connect to API (ConnectionRefused)", None)
        for how, want in (("interrupt", [("done", "interrupted")]), ("kill", []), ("close", [])):
            self.events.clear()
            s, going, go = self.session("claude"), threading.Event(), threading.Event()
            s.proc.pid, s.proc.wait, s.proc.kill = 0, lambda *a, **k: None, lambda *a, **k: None
            with mock.patch.object(network, "look", lambda url, windows, stop: going.set() or go.wait(5) or network.Found(network.Stop("there", "silent"), level=1)), \
                    mock.patch("subprocess.run"):
                reading = threading.Thread(target=s._handle, args=(nobody,))
                reading.start()
                self.assertTrue(going.wait(5))
                getattr(s, how)()
                go.set()
                reading.join(5)
            self.assertEqual([(k, d.get("status")) for k, d in self.events], want, how)

    def test_while_it_tries_again(self):
        off = network.Found(network.Stop("proxy", "refused"), network.Way("127.0.0.1", 7890), level=3)
        looked = []
        with mock.patch.object(network, "look", lambda *a: looked.append(a) or off):
            s = self.session("claude", "subscription")
            s.turn_active = False
            s.send("你好")
            for n in range(1, 5):
                s._handle(retry(None, "unknown", n))
                time.sleep(0.05)
            until = time.monotonic() + 5
            while not self.events and time.monotonic() < until:
                time.sleep(0.01)
        ((kind, told),) = self.events
        self.assertEqual((kind, told["final"], told["text"].split("（")[0], told["text"][-5:]), ("api_error", False, "代理开着，可是代理软件没开", "正在重试。"))
        self.assertEqual((looked[0][:2], s.api_status, s.turn_active), (("https://api.anthropic.com", False), 0, True))

    def test_no_balance_becomes_the_answer(self):
        s = self.session()
        s._handle(synthetic("API Error: 402 Insufficient Balance"))
        s._handle(result("API Error: 402 Insufficient Balance", 402))
        self.assertEqual(self.kinds(), ["api_error", "done"])
        self.assertEqual(self.events[0][1]["text"], "DeepSeek 余额不足，充值后再说。")
        self.assertTrue(self.events[0][1]["final"])
        self.assertEqual((self.events[1][1]["status"], self.events[1][1]["api_status"]), ("error", 402))

    def test_a_bad_key_is_told_at_once_and_its_retries_stopped(self):
        s = self.session()
        s._handle(retry(401, "authentication_failed", 1))
        self.assertEqual(self.events[0][1]["text"], "DeepSeek 的 API key 无效：设置 → AI 服务商，换一个。")
        self.assertIn('"interrupt"', "".join(s.proc.stdin.lines))  # not ten retries over three minutes
        s._handle(retry(401, "authentication_failed", 2))  # one already on its way: nothing more said
        s._handle({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "", "usage": {}})
        self.assertEqual(self.kinds(), ["api_error", "done"])
        self.assertEqual((self.events[1][1]["status"], self.events[1][1]["api_status"]), ("error", 401))

    def test_a_turn_that_fails_for_another_reason_brings_it_along(self):
        s = self.session()
        s._handle({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": ["spawn failed", "EPERM"], "usage": {}})
        self.assertEqual((self.kinds(), self.events[-1][1]["message"]), (["done"], "spawn failed；EPERM"))

    def test_a_rate_limit_is_told_once_and_retried(self):
        s = self.session()
        for n in (1, 2, 3):
            s._handle(retry(429, "rate_limit", n))
        self.assertEqual([d["text"] for k, d in self.events], ["DeepSeek 限流了，正在重试。"])
        self.assertFalse(self.events[0][1]["final"])
        self.assertEqual(s.proc.stdin.lines, [])  # the retries go on
        s._handle({"type": "result", "subtype": "success", "is_error": False, "result": "好的。", "usage": {}})
        self.assertEqual((self.events[-1][1]["status"], self.events[-1][1]["api_status"]), ("ok", 0))

    def test_a_claude_login_gets_one_retry_first(self):
        s = self.session("claude", "subscription")
        s._handle(retry(401, "authentication_failed", 1))
        self.assertEqual(self.events, [])  # its token may just have been refreshed
        s._handle(retry(401, "authentication_failed", 2))
        self.assertEqual(self.events[0][1]["text"], "Claude 登录失效：设置 → AI 服务商，重新登录。")

    def test_the_next_turn_starts_clean(self):
        s = self.session()
        s._handle(result("API Error: 402 Insufficient Balance", 402))
        s.turn_done.set()
        s.send("再试一次")
        self.assertEqual((s.api_status, s.api_retry_said), (0, False))


    def test_what_follows_a_turn_may_be_sent_from_inside_its_end(self):
        """The record nudge before a switch: the reader thread must not wait for itself."""
        s = self.session()
        s.turn_done.clear()
        s.on_event = lambda k, d: s.send("记一条") if k == "done" else None
        t0 = time.monotonic()
        s._handle({"type": "result", "subtype": "success", "is_error": False, "result": "好的。", "usage": {}})
        self.assertLess(time.monotonic() - t0, 1)
        self.assertIn("记一条", "".join(s.proc.stdin.lines))
        self.assertTrue(s.turn_active)


class WordsTests(unittest.TestCase):
    def test_label_state_action(self):
        line = access.api_error_line
        self.assertEqual(line("deepseek", 402), "DeepSeek 余额不足，充值后再说。")
        self.assertEqual(line("kimi", 400, raw="API Error: 400 Insufficient Balance"), "Kimi 余额不足，充值后再说。")
        for status in (403, 429):  # Kimi's own pages name both
            self.assertEqual(line("kimi", status, "exceeded_current_quota_error", "You exceeded your current token quota: <org> 0, please check your account balance"),
                             "Kimi 余额不足，充值后再说。")
        self.assertEqual(line("kimi", 429, "rate_limit_reached_error", "request reached max request: 3, please try again after 1 seconds"), "Kimi 限流了：过一会儿再说。")
        self.assertEqual(line("openai", 401, method="key"), "GPT 的 API key 无效：设置 → AI 服务商，换一个。")
        self.assertEqual(line("claude", 401, method="api_key"), "Claude 的 API key 无效：设置 → AI 服务商，换一个。")
        self.assertEqual(line("deepseek", 429), "DeepSeek 限流了：过一会儿再说。")
        self.assertEqual(line("deepseek", 529, retrying=True), "DeepSeek 服务器忙，正在重试。")
        self.assertEqual(line("deepseek", 400, raw="API Error: 400 model not found"), "DeepSeek 出错了：API Error: 400 model not found")


class LineTests(unittest.TestCase):
    def setUp(self):
        self.events = []

        class Session:
            def __init__(s, line, resume):
                s.turn_active = False

            def start(s):
                pass

            def send(s, text):
                pass

        self.line = Line("p-1", "日常", "C:/x", "project", Session, lambda i, k, d: self.events.append((k, d)))
        self.line.start()

    def test_the_refusal_is_said_shown_and_kept(self):
        self.line.say("画一只鲸鱼")
        self.line.on_session("api_error", {"status": 402, "text": "DeepSeek 余额不足，充值后再说。", "final": True})
        self.line.on_session("done", {"status": "error", "message": "API Error: 402 Insufficient Balance", "api_status": 402})
        self.assertIn(("text", {"text": "DeepSeek 余额不足，充值后再说。", "at": 0}), self.events)
        done = [d for k, d in self.events if k == "done"][-1]
        why = "DeepSeek 余额不足，充值后再说。"
        self.assertEqual(done, {"status": "error", "last": why, "why": why, "kind": "error", "api_status": 402})
        self.assertEqual(self.line.reply, "DeepSeek 余额不足，充值后再说。")
        self.assertIn("DeepSeek 余额不足，充值后再说。", str(self.line.mailbox[-1]))  # not "出错了：API Error: 402 ..."

    def test_a_retry_notice_before_the_answer(self):
        self.line.say("x")
        self.line.on_session("api_error", {"status": 429, "text": "DeepSeek 限流了，正在重试。", "final": False})
        self.line.on_session("text", "好的。")
        self.line.on_session("done", {"status": "ok", "message": ""})
        self.assertEqual(self.line.reply, "DeepSeek 限流了，正在重试。\n好的。")
        self.assertEqual([d for k, d in self.events if k == "done"][-1]["status"], "ok")

    def test_a_quiet_turn_says_nothing(self):
        self.line.quiet = True
        self.line.on_session("api_error", {"status": 402, "text": "DeepSeek 余额不足，充值后再说。", "final": True})
        self.assertNotIn("text", [k for k, d in self.events])


if __name__ == "__main__":
    unittest.main()
