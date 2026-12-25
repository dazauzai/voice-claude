"""native_api.py: the vendor's stream, a connection that goes, and an answer brought to its end all the same."""
from __future__ import annotations

import http.server
import json
import queue
import threading
import time
import unittest
import urllib.request

from voiceclaude import access, config, native_api as api, native_calls

USAGE = {"input": 5, "output": 2, "cache_read": 1, "cache_write": 0}
DSML = '<｜DSML｜tool_calls><｜DSML｜invoke name="list_dir"><｜DSML｜parameter name="path" string="true">a</｜DSML｜parameter></｜DSML｜invoke></｜DSML｜tool_calls>'


def delta(finish=None, **d):
    return {"choices": [{"delta": d, "finish_reason": finish}]}


def line(chunk):
    return b"data: " + json.dumps(chunk).encode() + b"\n"


class StreamTests(unittest.TestCase):
    def parse(self, *chunks, stop=None):
        q, said = queue.Queue(), []
        for c in chunks:
            q.put(c if c is None or isinstance(c, (Exception, bytes)) else line(c))
        return api.parse_stream(q, said.append, stop or threading.Event()), said

    def test_words_calls_and_usage_are_put_together(self):
        r, said = self.parse(b": keep-alive\n", delta(reasoning_content="想"), delta(content="你"), delta(content="好"),
                             delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": ""}}]),
                             delta(tool_calls=[{"index": 0, "function": {"arguments": '{"path":'}}]),
                             delta(tool_calls=[{"index": 0, "function": {"arguments": '"a"}'}}, {"index": 1, "id": "c2", "function": {"name": "list_dir", "arguments": "{}"}}]),
                             {**delta("tool_calls"), "usage": {"prompt_tokens": 100, "completion_tokens": 7, "prompt_cache_hit_tokens": 60}},
                             b"data: [DONE]\n", None)
        self.assertEqual((r["content"], r["reasoning"], said, r["finish"]), ("你好", "想", ["你", "好"], "tool_calls"))
        self.assertEqual([(c["id"], c["function"]["arguments"]) for c in r["tool_calls"]], [("c1", '{"path":"a"}'), ("c2", "{}")])
        self.assertEqual(r["usage"], {"input": 40, "output": 7, "cache_read": 60, "cache_write": 0})

    def test_a_connection_that_drops_is_an_error_with_what_was_thought(self):
        with self.assertRaises(api.ApiError) as e:
            self.parse(delta(reasoning_content="想了一半"), delta(content="半句"), None)
        self.assertEqual((e.exception.status, e.exception.reasoning), (0, "想了一半"))

    def test_an_answer_the_vendor_gave_up_is_asked_for_again(self):
        for why in ("insufficient_system_resource", "aborted"):
            with self.assertRaises(api.ApiError) as e:
                self.parse(delta(content="半句"), delta(why), b"data: [DONE]\n")
            self.assertIn(e.exception.status, api.RETRY_STATUS)

    def test_a_stop_does_not_wait_for_the_network(self):
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        t0 = time.time()
        self.assertEqual(self.parse(delta(content="半"), stop=stop)[0]["content"], "半")
        self.assertLess(time.time() - t0, 2)

    def test_the_address(self):
        self.assertEqual(api.chat_url("deepseek"), "https://api.deepseek.com/v1/chat/completions")
        cfg = config.Config()
        cfg.providers = {"kimi": {"base_url": "https://api.moonshot.ai/anthropic"}}
        self.assertEqual(api.chat_url("kimi", cfg), "https://api.moonshot.ai/v1/chat/completions")

    def test_model_ids_effort_and_eyes(self):
        self.assertEqual(api.chat_model("kimi-k3[1m]"), "kimi-k3")
        self.assertEqual(api.request_options("deepseek", "deepseek-flash", "low", True), {"reasoning_effort": "low"})
        self.assertEqual(api.request_options("deepseek", "deepseek-flash", "low", False), {"thinking": {"type": "disabled"}, "max_tokens": 65536})
        self.assertEqual([api.request_options("kimi", "kimi-k3[1m]", how, True) for how in ("xhigh", "")], [{"reasoning_effort": "high"}, {"reasoning_effort": "low"}])
        self.assertEqual(api.request_options("openai", "gpt-6", "low", True), {"reasoning": {"effort": "low", "summary": "auto"}})
        self.assertTrue(api.sees_images("deepseek", "deepseek-flash"))
        self.assertFalse(api.sees_images("deepseek", "deepseek-v4-pro"))
        cfg = config.Config()
        cfg.providers = {"deepseek": {"vision": True}}
        self.assertTrue(api.sees_images("deepseek", "deepseek-v4-pro", cfg))
        self.assertEqual([api.request_options("kimi", "kimi-k2.6", "low", on) for on in (True, False)], [{}, {"thinking": {"type": "disabled"}}])

    def test_what_a_code_means_and_what_only_a_word_does(self):
        e = api.ApiError(400, "Invalid schema for function 'mcp__aws__put_bucket_policy': In context=('properties', 'tokens'), no type", "invalid_request_error")
        self.assertEqual((e.refused, e.picture, e.too_long), (False, False, False))
        self.assertTrue(api.ApiError(400, "no", "invalid_request_error bio_policy").refused)
        e = api.ApiError(400, "The image is too large: the maximum is 30000 patches", "invalid_request_error image_too_large")
        self.assertEqual((e.refused, e.picture, e.too_long), (True, True, False))
        self.assertEqual(api.ApiError(400, "this model does not read an image_url").picture, False)
        self.assertFalse(api.ApiError(429, "Rate limit reached on tokens per min", "tokens rate_limit_exceeded").too_long)  # nothing is cut away for it

    def test_a_page_in_place_of_an_error(self):
        self.assertEqual(api.error_text("<html>Bad gateway</html>"), ("<html>Bad gateway</html>", "", ""))

    def test_what_a_refusal_means(self):
        for text, kind, refused, long in (("Content Exists Risk", "invalid_request_error", True, False),
                                          ("The request was rejected because it was considered high risk", "content_filter", True, False),
                                          ("This model's maximum context length is 1048576 tokens", "", False, True),
                                          ("Input token length too long", "", False, True), ("messages: field required", "", False, False)):
            e = api.ApiError(400, text, kind)
            self.assertEqual((e.refused, e.too_long), (refused, long), text)
        self.assertIn("内容审查", access.api_error_line("deepseek", 400, "", "Content Exists Risk", method="deepseek_key"))


class ServerTests(unittest.TestCase):
    """The same over a real connection, to a small server of our own."""

    def setUp(self):
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                test.reply(self)

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, stop=None, said=None, timeout=5.0):
        lines, held = queue.Queue(), {}
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/", data=b"{}", method="POST")
        threading.Thread(target=api._read, args=(req, timeout, lines, held), daemon=True).start()
        return api.parse_stream(lines, (said if said is not None else []).append, stop or threading.Event(), lambda: api._hang_up(held))

    @staticmethod
    def begin(h, length=0):
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        if length:
            h.send_header("Content-Length", str(length))
        h.end_headers()

    def test_a_busy_server_says_how_long_to_wait(self):
        def reply(h):
            body = b'{"error": {"message": "slow down", "type": "rate_limit_reached_error"}}'
            h.send_response(429)
            h.send_header("Retry-After", "7")
            h.send_header("Content-Length", str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        self.reply = reply
        with self.assertRaises(api.ApiError) as e:
            self.ask()
        self.assertEqual((e.exception.status, e.exception.raw, e.exception.kind, e.exception.wait), (429, "slow down", "rate_limit_reached_error", 7.0))

    def test_a_server_that_goes_silent_is_given_up(self):
        def reply(h):
            self.begin(h)
            h.wfile.write(line(delta(content="你好")))
            h.wfile.flush()
            time.sleep(3)
        self.reply, said, t0 = reply, [], time.time()
        with self.assertRaises(api.ApiError) as e:
            self.ask(said=said, timeout=0.5)
        self.assertEqual((e.exception.status, said), (0, ["你好"]))
        self.assertLess(time.time() - t0, 2.5)

    def test_a_connection_cut_in_the_middle(self):
        def reply(h):
            self.begin(h, length=5000)
            h.wfile.write(line(delta(content="你好")))
            h.wfile.flush()
            h.close_connection = True
        self.reply, said = reply, []
        with self.assertRaises(api.ApiError) as e:
            self.ask(said=said)
        self.assertEqual((e.exception.status, said), (0, ["你好"]))

    def test_a_stop_hangs_up(self):
        gone = threading.Event()

        def reply(h):
            self.begin(h)
            try:
                for _ in range(300):
                    h.wfile.write(line(delta(content="字")))
                    h.wfile.flush()
                    time.sleep(0.02)
            except OSError:
                gone.set()
        self.reply, stop = reply, threading.Event()
        threading.Timer(0.3, stop.set).start()
        self.assertEqual(self.ask(stop=stop)["finish"], "stopped")
        self.assertTrue(gone.wait(4), "the server went on writing")

    def test_nobody_there(self):
        self.server.shutdown()
        self.server.server_close()
        self.reply = None
        with self.assertRaises(api.ApiError) as e:
            self.ask()
        self.assertEqual(e.exception.status, 0)


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.asked, self.said, self.busy, self.stop = [], [], [], threading.Event()

    def answer(self, *script, waits=(0.01,) * 3):
        script = list(script)

        def ask(messages, say):
            self.asked.append(messages)
            words, end = script.pop(0)
            for i in range(0, len(words), 2):
                say(words[i:i + 2])
            if isinstance(end, Exception):
                raise end
            return {"content": words, "reasoning": "", "tool_calls": [], "usage": USAGE, "finish": "stop", **end}
        self.left = script
        return api.answer(ask, [{"role": "user", "content": "问"}], ["list_dir"], self.said.append, self.stop, waits, self.busy.append)

    def drop(self, thought=""):
        e = api.ApiError(0, "断了")
        e.reasoning = thought
        return e

    def test_it_goes_on_where_the_connection_went(self):
        r = self.answer(("第一段写完了，第二段写到", self.drop("想过了")), ("第二段写到这里，全部写完了。", {"reasoning": "接着想"}))
        self.assertTrue(self.asked[1][2]["content"].endswith("\n第一段写完了，第二段写到"))
        self.assertEqual("".join(self.said), "第一段写完了，第二段写到这里，全部写完了。")  # nothing twice
        self.assertEqual((r["content"], r["reasoning"], r["finish"]), ("第一段写完了，第二段写到这里，全部写完了。", "想过了接着想", "stop"))
        self.assertEqual(self.asked[1][1:], [{"role": "assistant", "content": "第一段写完了，第二段写到", "reasoning_content": "想过了"},
                                             {"role": "user", "content": native_calls.go_on("第一段写完了，第二段写到")}])
        self.assertEqual(r["usage"], USAGE)
        self.assertEqual(self.busy, [])  # the words go on: nothing to tell

    def test_one_that_begins_all_over_is_not_heard_twice(self):
        r = self.answer(("一共有三个办法：第一", self.drop()), ("一共有三个办法：第一，重启；第二，重装；第三，换一台。", {}))
        self.assertEqual("".join(self.said), "一共有三个办法：第一，重启；第二，重装；第三，换一台。")
        self.assertEqual(r["content"], "".join(self.said))

    def test_thoughts_that_led_to_nothing_are_thought_again(self):
        r = self.answer(("", self.drop("想了很久")), ("好。", {"reasoning": "想"}))
        self.assertEqual((r["reasoning"], self.asked[1]), ("想", self.asked[0]))

    def test_a_long_answer_comes_in_pieces(self):
        r = self.answer(("甲", {"finish": "length"}), ("乙", {"finish": "length"}), ("丙", {}))
        self.assertEqual((r["content"], r["finish"], r["usage"]["output"]), ("甲乙丙", "stop", 6))

    def test_but_not_without_end(self):
        r = self.answer(*[(f"第{i}段。", {"finish": "length"}) for i in range(9)])
        self.assertEqual((r["finish"], len(self.asked)), ("length", api.PIECES + 1))

    def test_a_call_that_was_cut_off_is_not_taken_up(self):
        r = self.answer(("我来写。", {"finish": "length", "tool_calls": [{"id": "c1", "function": {"name": "write_file", "arguments": '{"path": "a'}}]}))
        self.assertEqual((r["finish"], len(r["tool_calls"]), len(self.asked)), ("length", 1, 1))

    def test_it_gives_up_in_the_end_with_what_there_was(self):
        with self.assertRaises(api.ApiError) as e:
            self.answer(("说了一半", self.drop("想过")), *[("", self.drop("又想"))] * 9)
        self.assertEqual((e.exception.said, e.exception.reasoning, len(self.asked)), ("说了一半", "想过", 4))

    def test_a_busy_vendor_is_asked_again_and_told_of_once_it_lasts(self):
        busy = api.ApiError(503, "busy")
        self.assertEqual(self.answer(("", busy), ("", busy), ("好", {}))["content"], "好")
        self.assertEqual(self.busy, [busy])

    def test_no_credit_is_not_asked_again(self):
        with self.assertRaises(api.ApiError):
            self.answer(("", api.ApiError(429, "please top up", "exceeded_current_quota_error")), ("好", {}))
        self.assertEqual(len(self.asked), 1)

    def test_a_stop_ends_the_waiting(self):
        threading.Timer(0.2, self.stop.set).start()
        t0 = time.time()
        self.assertEqual(self.answer(("", self.drop()), ("好", {}), waits=(30.0,))["finish"], "stopped")
        self.assertLess(time.time() - t0, 3)

    def test_a_call_written_into_the_answer_is_a_call(self):
        r = self.answer(("我看一下。" + DSML, {}))
        self.assertEqual(("".join(self.said), r["content"], r["garbled"]), ("我看一下。", "我看一下。", False))
        self.assertEqual([(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in r["tool_calls"]], [("list_dir", {"path": "a"})])

    def test_one_that_cannot_be_read_is_said_to_be(self):
        r = self.answer(("我看一下。" + DSML[:60], {}))
        self.assertEqual(("".join(self.said), r["tool_calls"], r["garbled"]), ("我看一下。", [], True))


if __name__ == "__main__":
    unittest.main()
