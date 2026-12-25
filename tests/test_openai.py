"""GPT with an API key: OpenAI's Responses API, asked of a server of our own that is as strict as its pages (fake_openai.py)."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, depths, engine_native as en, native_api as api, native_context, native_responses as nr, session_store

from .fake_openai import Server, answer, call, refusal, refuse, say, think
from .test_thinking import Ear

KEY = "sk-0123456789abcdef0123456789"
SOL = "gpt-6.1-sol"
TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "读一个文件", "parameters": {
    "type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}}, "required": ["path"]}}}]
ASKED = [{"role": "system", "content": "系统提示"}, {"role": "user", "content": "看看 a.txt"}]


def page(server, h, body):
    """A page for people, as many relays give for an address they do not know."""
    h.send_response(200)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.end_headers()
    h.wfile.write(b"\xef\xbb\xbf\r\n  <!doctype html>\n<html></html>")


class Case(unittest.TestCase):
    def serve(self, *script, **kw):
        self.server = Server(*script, **kw)
        self.addCleanup(self.server.close)
        return self.server

    def ask(self, *script, url="", stop=None, timeout=5.0, bite=0, messages=ASKED, **payload):
        self.serve(*script, bite=bite)
        self.ear = Ear()
        return api._stream(url or self.server.url, KEY, {"model": SOL, "messages": messages, "reasoning": {"effort": "low", "summary": "auto"}, "tools": TOOLS,
                                                         **payload}, self.ear, stop or threading.Event(), timeout)

    def refused(self, *script, **kw):
        with self.assertRaises(api.ApiError) as e:
            self.ask(*script, **kw)
        return e.exception


class RequestTests(Case):
    def test_what_is_sent(self):
        self.ask(answer(say("好")))
        body = self.server.asked[0]
        self.assertEqual(body, {
            "model": SOL, "input": [{"role": "developer", "content": "系统提示"}, {"role": "user", "content": "看看 a.txt"}],
            "tools": [{"type": "function", "name": "read_file", "description": "读一个文件", "parameters": TOOLS[0]["function"]["parameters"], "strict": False}],
            "store": False, "reasoning": {"effort": "low", "summary": "auto"}, "stream": True})
        self.assertEqual((self.server.keys, self.server.paths), ([f"Bearer {KEY}"], ["/v1/responses"]))

    def test_pictures_and_answers_of_another_time(self):
        old = {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}}
        self.ask(answer(say("好")), messages=[
            *ASKED, {"role": "assistant", "content": "我看看", "reasoning_content": "想过", "tool_calls": [old]}, {"role": "tool", "tool_call_id": "c1", "content": ""},
            {"role": "user", "content": [{"type": "text", "text": "这张"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}])
        self.assertEqual(self.server.asked[0]["input"][2:], [
            {"role": "assistant", "content": "我看看"}, {"type": "function_call", "call_id": "c1", "name": "read_file", "arguments": '{"path": "a.txt"}'},
            {"type": "function_call_output", "call_id": "c1", "output": ""},
            {"role": "user", "content": [{"type": "input_text", "text": "这张"}, {"type": "input_image", "image_url": "data:image/png;base64,AAAA", "detail": "auto"}]}])

    def test_how_hard_it_thinks(self):
        for model, effort, thinking, want in ((SOL, "low", True, {"effort": "low", "summary": "auto"}), (SOL, "off", False, {"effort": "low", "summary": "auto"}),
                                              (SOL, "", True, {"summary": "auto"}), ("gpt-6-luna", "off", False, {"effort": "none"}),
                                              ("gpt-6-luna", "max", True, {"effort": "max", "summary": "auto"}), ("gpt-5.4", "max", True, {"effort": "xhigh", "summary": "auto"}),
                                              ("gpt-5.4-pro", "minimal", True, {"effort": "low", "summary": "auto"}), ("gpt-4.1", "low", True, {}), ("gpt-9", "low", True, {})):
            self.assertEqual(api.request_options("openai", model, effort, thinking), {"reasoning": want} if want else {}, (model, effort))
            if want:
                self.ask(answer(say("好")), model=model, reasoning=want)
                self.assertEqual(self.server.wrong, [], (model, effort))
        cfg = config.Config()
        cfg.providers = {"openai": {"extra_body": {"reasoning": {"effort": "high"}}}}
        self.assertEqual(api.request_options("openai", SOL, "low", True, cfg), {"reasoning": {"effort": "high"}})
        self.ask(answer(say("好")), reasoning=None, reasoning_effort="high")  # (by its name at the other interface)
        self.assertEqual(self.server.asked[0]["reasoning"], {"effort": "high"})

    def test_what_can_be_picked(self):
        cfg = config.Config()
        self.assertEqual([depths.levels("native", "openai", m, cfg) for m in (SOL, "gpt-6-luna", "gpt-4.1")],
                         [("low", "medium", "high", "xhigh", "max"), ("off", "low", "medium", "high", "xhigh", "max"), ()])
        cfg.providers = {"openai": {"base_url": "https://relay.example.com/v1"}}  # asked by Chat Completions
        self.assertEqual((depths.levels("native", "openai", SOL, cfg), api.request_options("openai", SOL, "low", True, cfg)), ((), {}))
        cfg.providers = {"openai": {"extra_body": {"reasoning": {"effort": "high"}}}}  # settled in the file
        self.assertEqual(depths.levels("native", "openai", SOL, cfg), ())

    def test_the_address(self):
        cfg = config.Config()
        for over, want in (({}, "https://api.openai.com/v1/responses"), ({"base_url": "https://api.openai.com/v1/"}, "https://api.openai.com/v1/responses"),
                           ({"base_url": "https://relay.example.com/v1"}, "https://relay.example.com/v1/chat/completions"),
                           ({"openai_base_url": "https://relay.example.com/v1"}, "https://relay.example.com/v1/chat/completions"),
                           ({"base_url": "https://relay.example.com/v1/responses"}, "https://relay.example.com/v1/responses"),
                           ({"chat_url": "https://relay.example.com/x/responses"}, "https://relay.example.com/x/responses")):
            cfg.providers = {"openai": over}
            self.assertEqual(api.chat_url("openai", cfg), want, over)


class AnswerTests(Case):
    def test_words_come_as_they_are_written(self):
        r = self.ask(answer(think("先看一眼"), say("你好，世界。")))
        self.assertEqual(self.ear, [("thinks", "先看一"), ("thinks", "眼"), ("thinks", ""), "你好", "，世", "界。"])
        self.assertEqual((r["content"], r["reasoning"], r["tool_calls"], r["finish"]), ("你好，世界。", "先看一眼", [], "stop"))
        self.assertEqual(r["usage"], {"input": 10, "output": 47, "cache_read": 60, "cache_write": 30})
        self.assertEqual((r["reasoning_tokens"], [i["type"] for i in r["items"]]), (40, ["reasoning", "message"]))
        self.assertTrue(r["items"][0]["encrypted_content"].startswith("gAAAA") and "not-whole" not in r["items"][0]["encrypted_content"])

    def test_however_the_network_cuts_them(self):
        want = None
        for bite in (0, 1, 7, 100, 4096):
            r = self.ask(answer(think("想想看", "再想想"), say("你好，世界。"), call("read_file", "c1", path="说明 📄.txt")), bite=bite)
            got = ("".join(x for x in self.ear if isinstance(x, str)), r["content"], r["reasoning"], r["tool_calls"], r["finish"])
            self.assertEqual(got, want := want or got, bite)
        self.assertEqual(want, ("你好，世界。", "你好，世界。", "想想看\n\n再想想", [
            {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "说明 📄.txt"}'}}], "tool_calls"))

    def test_its_headings_are_plain_words(self):
        for most in (1, 2, 3, 5, 100):
            def cut(server, h, body, most=most):
                text = "**先看看**\n\n有 2*3 个，**都**要。"
                server.stream(h, iter([{"type": "response.reasoning_summary_text.delta", "output_index": 0, "delta": text[i:i + most]} for i in range(0, len(text), most)]
                                      + list(server.events((say("好"),), body))))
            r = self.ask(cut)
            self.assertEqual(("".join(x[1] for x in self.ear if isinstance(x, tuple)), r["reasoning"]), ("先看看\n\n有 2*3 个，都要。",) * 2)
            self.assertEqual([x for x in self.ear if x == ("thinks", "")], [("thinks", "")])  # only once, when it is over

    def test_a_call_is_heard_being_written(self):
        r = self.ask(answer(think("看"), call("read_file", "c1", path="a.txt"), call("read_file", "c2", path="b.txt")))
        self.assertEqual(self.ear[:5], [("thinks", "看"), ("thinks", ""), ("read_file", 0), ("read_file", 5), ("read_file", 10)])
        self.assertEqual(([c["id"] for c in r["tool_calls"]], r["finish"], r["content"]), (["c1", "c2"], "tool_calls", ""))
        self.assertEqual([set(i) for i in r["items"][1:]], [{"type", "id", "call_id"}] * 2)

    def test_a_word_before_the_work_stands_by_itself(self):
        r = self.ask(answer(say("我先看看。", "commentary"), say("好了。", "final_answer")))
        self.assertEqual((r["content"], "".join(self.ear)), ("我先看看。\n\n好了。",) * 2)
        self.assertEqual([i["phase"] for i in r["items"]], ["commentary", "final_answer"])

    def test_a_refusal_is_an_answer(self):
        r = self.ask(answer(refuse("这个我不能帮。")))
        self.assertEqual((r["content"], "".join(self.ear), r["finish"]), ("这个我不能帮。", "这个我不能帮。", "stop"))

    def test_one_that_is_not_whole(self):
        for why, finish in (("max_output_tokens", "length"), ("content_filter", "content_filter"), ("reasoning_deadline_exceeded", "length")):
            r = self.ask(answer(think("想"), say("说到一半"), why=why))
            self.assertEqual((r["content"], r["finish"], r["items"], r["usage"]["output"]), ("说到一半", finish, [], 47))
        r = self.ask(answer(call("write_file", "c1", _raw='{"path": "a'), why="max_output_tokens"))
        self.assertEqual((r["finish"], r["tool_calls"][0]["function"]["arguments"]), ("length", '{"path": "a'))

    def test_one_that_is_told_only_as_a_whole(self):
        def whole(server, h, body):
            *_, last = server.events((say("好。"), call("read_file", "c1", path="a")), body)
            server.stream(h, iter([last]))
        r = self.ask(whole)
        self.assertEqual((r["content"], list(self.ear), [c["id"] for c in r["tool_calls"]]), ("好。", ["好。"], ["c1"]))

    def test_what_did_not_come_sealed_does_not_go_back(self):
        def open_(server, h, body):
            events = list(server.events((think("想"), say("好。")), body))
            for e in events:
                e.get("item", {}).pop("encrypted_content", None)
            server.stream(h, iter(events))
        r = self.ask(open_)
        self.assertEqual((r["content"], r["items"], r["reasoning_tokens"]), ("好。", [], 0))


class ErrorTests(Case):
    def test_refused_at_once(self):
        for step, want, words in (
                (refusal(401, "invalid_api_key", "Incorrect API key provided"), (401, False), "GPT 的 API key 无效：设置 → AI 服务商，换一个。"),
                (refusal(403, "", "Country, region, or territory not supported"), (403, False), "GPT 在这个地区用不了：设置 → AI 服务商，换一家。"),
                (refusal(403, "misalignment_policy_violation", "stopped"), (403, False), "GPT 的安全审查停掉了这个对话：看看它做过什么，要接着做就开新对话。"),
                (refusal(404, "model_not_found", "The model does not exist or you do not have access to it."), (404, False),
                 "GPT 没有这个模型，或者你的账号用不了它：换一个模型。"),
                (refusal(429, "credit_balance_exhausted", "x", type="insufficient_quota"), (429, False), "GPT 余额不足，充值后再说。"),
                (refusal(429, "project_spend_limit_exceeded", "x", type="insufficient_quota"), (429, False), "GPT 的用量到了上限：在它的网站上调高后再说。"),
                (refusal(429, "organization_usage_limit_exceeded", "x"), (429, False), "GPT 的用量到了上限：在它的网站上调高后再说。"),
                (refusal(429, "slow_down", "x", type="rate_limit_error"), (429, True), "GPT 限流了：过一会儿再说。"),
                (refusal(503, "server_is_overloaded", "x", type="service_unavailable_error"), (503, True), "GPT 服务器忙：过一会儿再说。"),
                (refusal(400, "invalid_prompt", "x"), (400, False), "GPT 不收这段内容（内容审查），换个说法再试。")):
            e = self.refused(step)
            asked = []

            def again(messages, say_, e=e):
                asked.append(1)
                raise e
            with self.assertRaises(api.ApiError):
                api.answer(again, [], [], lambda s: None, threading.Event(), (0.0,))
            self.assertEqual((e.status, len(asked) > 1), want, words)
            self.assertEqual(access.api_error_line("openai", e.status, e.kind, e.raw, method="openai_key"), words)

    def test_how_long_to_wait_and_when_not_to_ask_again(self):
        e = self.refused(refusal(429, "rate_limit_exceeded", **{"Retry-After-Ms": "1500", "Retry-After": "9"}))
        self.assertEqual((e.wait, e.final), (1.5, False))
        e = self.refused(refusal(503, "server_is_overloaded", **{"Retry-After": "9", "x-should-retry": "false"}))
        self.assertEqual((e.wait, e.final), (9.0, True))
        asked = []

        def ask(messages, say_):
            asked.append(1)
            raise e
        with self.assertRaises(api.ApiError):
            api.answer(ask, [], [], lambda s: None, threading.Event(), (0.0,) * 3)
        self.assertEqual(len(asked), 1)
        date = {"Date": "Sat, 26 Dec 2026 05:00:00 GMT"}
        for headers, want in (({**date, "Retry-After": "Sat, 26 Dec 2026 05:01:30 GMT"}, 90.0), ({**date, "Retry-After": "Sat, 26 Dec 2026 04:00:00 GMT"}, 0.0),
                              ({"Retry-After": "Sat, 26 Dec 2026 04:00:00 GMT"}, None), ({**date, "Retry-After": "soon"}, 0.0), (date, 0.0), ({}, 0.0), (None, 0.0)):
            self.assertEqual(api._wait(headers), api._wait(headers) if want is None else want, headers)
        for wait, tries, waited, told in ((90.0, 2, [90.0], 1), (0.0, 2, [1.0], 0), (121.0, 1, [], 0)):  # a long one is said; one still longer is not waited for
            asked.clear()
            e = api.ApiError(429, "slow down", "rate_limit_exceeded", wait=wait)
            stop, busy = mock.Mock(is_set=lambda: False), mock.Mock()
            with self.assertRaises(api.ApiError):
                api.answer(ask, [], [], lambda s: None, stop, (1.0,), busy)
            self.assertEqual((len(asked), [c.args[0] for c in stop.wait.call_args_list], busy.call_count), (tries, waited, told))

    def test_what_is_said_while_it_is_asked_again(self):
        """A relay that has no free place for a model for a moment says that there is none: 503, model_not_found."""
        self.assertIn("没有这个模型", access.api_error_line("openai", 404, "", "The model `x` does not exist", method="openai_key"))
        for retrying, words in ((True, "GPT 服务器忙，正在重试。"), (False, "GPT 没有这个模型，或者你的账号用不了它：换一个模型。")):
            self.assertEqual(access.api_error_line("openai", 503, "new_api_error model_not_found", "No available channel for model x", method="openai_key", retrying=retrying), words)

    def test_refused_in_the_middle_of_the_stream(self):
        for code, status in (("server_error", 500), ("rate_limit_exceeded", 429), ("invalid_prompt", 400), ("server_is_overloaded", 503), ("bio_policy", 400),
                             ("misalignment_policy_violation", 403), ("image_parse_error", 400), ("whatever", 500)):
            e = self.refused(answer(think("想到"), say("说"), error={"code": code, "message": "为什么"}))
            self.assertEqual((e.status, e.raw, e.kind, e.reasoning), (status, "为什么", code, "想到"))

        def event(server, h, body):
            server.stream(h, iter([{"type": "error", "code": "slow_down", "message": "慢点", "param": None, "sequence_number": 1}]))
        e = self.refused(event)
        self.assertEqual((e.status, e.raw, e.kind), (429, "慢点", "slow_down"))
        e = self.refused(lambda server, h, body: server.stream(h, iter([{"type": "error", "code": None, "message": "坏了", "param": None}])))
        self.assertEqual((e.status, e.raw), (500, "坏了"))

    def test_a_connection_that_goes(self):
        for most in (0, 2, 6, 12):
            e = self.refused(lambda server, h, body: server.stream(h, server.events((think("想"), say("说到一半")), body), most))
            self.assertEqual(e.status, 0)
        e = self.refused(lambda server, h, body: server.stream(h, list(server.events((say("都说了"),), body))[:-1]))  # it ends as if nothing were missing
        self.assertEqual((e.status, "".join(self.ear)), (0, "都说了"))

    def test_a_silent_one_is_given_up(self):
        def silent(server, h, body):
            server.stream(h, server.events((say("喂"),), body), 6)
            time.sleep(3)
        t0 = time.monotonic()
        self.assertEqual(self.refused(silent, timeout=0.5).status, 0)
        self.assertLess(time.monotonic() - t0, 2.5)

    def test_a_stop_hangs_up(self):
        gone, stop = threading.Event(), threading.Event()

        def endless(server, h, body):
            server.begin(h)
            try:
                for _ in range(300):
                    h.wfile.write(server.raw({"type": "response.output_text.delta", "output_index": 0, "delta": "字"}))
                    h.wfile.flush()
                    time.sleep(0.02)
            except OSError:
                gone.set()
        threading.Timer(0.3, stop.set).start()
        self.assertEqual(self.ask(endless, stop=stop)["finish"], "stopped")
        self.assertTrue(gone.wait(4), "the server went on writing")

    def test_an_organisation_that_is_not_verified_gets_no_summaries(self):
        no = refusal(400, "unsupported_value", "Your organization must be verified to generate reasoning summaries.", "reasoning.summary")
        r = self.ask(no, answer(think("想"), say("好")), answer(say("好")))
        self.assertEqual((r["content"], r["reasoning"], [b["reasoning"] for b in self.server.asked]), ("好", "", [{"effort": "low", "summary": "auto"}, {"effort": "low"}]))
        api._stream(self.server.url, KEY, {"model": SOL, "messages": ASKED, "reasoning": {"effort": "low", "summary": "auto"}}, Ear(), threading.Event())
        self.assertEqual(self.server.asked[2]["reasoning"], {"effort": "low"})  # not tried again

    def test_a_depth_the_model_does_not_know(self):
        r = self.ask(answer(say("好")), answer(say("好")), reasoning={"effort": "ultra", "summary": "auto"})
        self.assertEqual((r["content"], self.server.asked[1]["reasoning"]), ("好", {"summary": "auto"}))
        api._stream(self.server.url, KEY, {"model": SOL, "messages": ASKED, "reasoning": {"effort": "max"}}, Ear(), threading.Event())
        self.assertEqual(self.server.asked[2]["reasoning"], {"effort": "max"})  # another one is
        r = self.ask(answer(say("好")), model="gpt-4.1")
        self.assertEqual((r["content"], self.server.asked[-1].get("reasoning")), ("好", None))

    def test_another_mistake_is_told(self):
        e = self.refused(messages=[*ASKED, {"role": "tool", "tool_call_id": "c9", "content": "x"}])
        self.assertEqual((e.status, len(self.server.asked)), (400, 1))
        self.assertIn("c9", e.raw)
        for no, more in ((refusal(400, "unsupported_parameter", "Unsupported parameter: 'store'.", "store"), {}),
                         (refusal(400, "", "This model does not support reasoning items."), {"reasoning": None})):  # none was asked for
            e = self.refused(no, answer(say("好")), **more)
            self.assertEqual((e.status, len(self.server.asked)), (400, 1))


class RelayTests(Case):
    """An address of one's own is asked by Chat Completions, as ever, until it says that it wants the other way."""
    CHAT = [{"choices": [{"delta": {"content": "好"}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}]

    def chat(self, server, h, body):
        server.begin(h)
        for c in self.CHAT:
            h.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
        h.wfile.write(b"data: [DONE]\n\n")

    def test_it_is_asked_as_before(self):
        self.serve(self.chat)
        kept = {"role": "assistant", "content": "早先的", "items": [{"type": "message"}], "reasoning_tokens": 9}  # from when the address was OpenAI's own
        payload = {"model": SOL, "messages": [*ASKED, kept], "tools": TOOLS}
        self.assertEqual(api._stream(self.server.base + api.CHAT, KEY, payload, Ear(), threading.Event())["content"], "好")
        self.assertEqual(self.server.asked, [{**payload, "messages": [*ASKED, {"role": "assistant", "content": "早先的"}], "stream": True, "stream_options": {"include_usage": True}}])

    def test_until_it_wants_the_other_way(self):
        no = refusal(400, "", "Function tools are not supported for this model in /v1/chat/completions. Please use /v1/responses instead.")
        self.serve(no, answer(say("好")), answer(say("又好")))
        for want in ("好", "又好"):
            self.assertEqual(api._stream(self.server.base + api.CHAT, KEY, {"model": SOL, "messages": ASKED, "tools": TOOLS}, Ear(), threading.Event())["content"], want)
        self.assertEqual(self.server.paths, ["/v1/chat/completions", "/v1/responses", "/v1/responses"])
        for address, step in (("/other", no), (api.CHAT, refusal(400, "invalid_request_error", "messages: too many"))):  # nothing it could mean
            self.serve(step)
            with self.assertRaises(api.ApiError):
                api._stream(self.server.base + address, KEY, {"model": SOL, "messages": ASKED}, Ear(), threading.Event())
            self.assertEqual(len(self.server.asked), 1)

    def test_an_address_without_v1_that_shows_its_own_page(self):
        self.serve(page, page)
        asked = []

        def ask(messages, say_):
            asked.append(1)
            return api._stream(self.server.base[:-3] + api.CHAT, KEY, {"model": SOL, "messages": messages}, say_, threading.Event())
        with self.assertRaises(api.ApiError) as e:
            api.answer(ask, ASKED, [], Ear(), threading.Event(), (0.0,) * 3)
        self.assertEqual((len(asked), access.api_error_line("openai", e.exception.status, e.exception.kind, e.exception.raw, method="openai_key")),
                         (1, "GPT 的地址给回来的是网页，不是接口：看看配置里的 base_url，一般以 /v1 结尾。"))

        def careless(server, h, body):  # one that answers, and only calls it a page
            h.send_header = lambda k, v, to=h.send_header: to(k, "text/html" if k == "Content-Type" else v)
            self.chat(server, h, body)
        self.serve(careless)
        self.assertEqual(api._stream(self.server.base + api.CHAT, KEY, {"model": SOL, "messages": ASKED}, Ear(), threading.Event())["content"], "好")

    def test_one_that_does_not_have_the_other_way(self):
        no = refusal(400, "", "Function tools are not supported for this model in /v1/chat/completions. Please use /v1/responses instead.")
        for other in (refusal(404, "", "Invalid URL (POST /v1/responses)"), refusal(405, "", "Method Not Allowed"), refusal(500, "convert_request_failed", "not implemented"), page):
            self.serve(no, other, self.chat)
            address, payload = self.server.base + api.CHAT, {"model": SOL, "messages": ASKED, "tools": TOOLS}
            with mock.patch.object(self.server, "mistake", lambda body: None), self.assertRaises(api.ApiError) as e:
                api._stream(address, KEY, payload, Ear(), threading.Event())
            self.assertIn("Please use /v1/responses", e.exception.raw)  # what the vendor said, and not what the relay makes of an address nobody wrote
            self.assertEqual(access.api_error_line("openai", e.exception.status, e.exception.kind, e.exception.raw, method="openai_key"),
                             "GPT 这个模型要用新接口，你的中转站没有：换一个模型，或者换一家中转站。")
            self.assertEqual(api._stream(address, KEY, payload, Ear(), threading.Event())["content"], "好")  # asked as before the next time
            self.assertEqual(self.server.paths, ["/v1/chat/completions", "/v1/responses", "/v1/chat/completions"])
        self.serve(no, refusal(429, "slow_down", "x"), answer(say("好")))  # one that is only busy has it
        with self.assertRaises(api.ApiError) as e:
            api._stream(self.server.base + api.CHAT, KEY, payload, Ear(), threading.Event())
        self.assertEqual(e.exception.status, 429)
        self.assertEqual(api._stream(self.server.base + api.CHAT, KEY, payload, Ear(), threading.Event())["content"], "好")
        self.assertEqual(self.server.paths, ["/v1/chat/completions", "/v1/responses", "/v1/responses"])

    def test_the_others_are_asked_to_the_letter_as_before(self):
        sent, waits = [], []
        with mock.patch.object(api.threading, "Thread", side_effect=lambda target, args, **kw: sent.append(args[0]) or waits.append(args[1]) or mock.Mock(start=lambda: args[2].put(None))):
            for url, model in ((api.URLS["deepseek"], "deepseek-flash"), (api.URLS["kimi"], "kimi-k3")):
                payload = {"model": model, "messages": [*ASKED, {"role": "assistant", "content": "", "reasoning_content": "想"}], "reasoning_effort": "low", "tools": TOOLS}
                with self.assertRaises(api.ApiError):
                    api._stream(url, KEY, payload, Ear(), threading.Event())
                self.assertEqual((sent[-1].full_url, sent[-1].data),
                                 (url, json.dumps({**payload, "stream": True, "stream_options": {"include_usage": True}}, ensure_ascii=False).encode()))
            with self.assertRaises(api.ApiError):
                api._stream(api.URLS["openai"], KEY, {"model": SOL, "messages": ASKED}, Ear(), threading.Event())
        self.assertEqual(waits, [90.0, 300.0, 600.0])  # so long nobody has to say a word


class EngineTests(Case):
    """The whole engine, over a real connection."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name) / "work"
        self.tmp.mkdir()
        (self.tmp / "a.txt").write_text("一二三", "utf-8")
        (self.tmp / "b.txt").write_text("四五六", "utf-8")
        self.store = session_store.SessionStore("o1", path=Path(t.name) / "o1.json")
        self.events = []
        for p in (mock.patch.object(en, "RETRY_WAITS", (0.01, 0.01, 0.01)), mock.patch.object(access, "provider_key", lambda pid, *a: KEY)):
            p.start()
            self.addCleanup(p.stop)

    def session(self, *script, model=SOL, effort="low", server=None):
        self.server = server or self.serve(*script)
        self.cfg = config.Config()
        self.cfg.working_directory, self.cfg.providers = str(self.tmp), {"openai": {"chat_url": self.server.url}}
        s = en.NativeSession(self.cfg, "系统提示", lambda k, d: self.events.append((k, d)), cwd=str(self.tmp), line_id="o1", provider="openai", model=model,
                             store=self.store, ask=lambda *a, **kw: (True, ""), llm_call=api._stream, effort=effort)
        s.start()
        self.addCleanup(s.close)
        self.s = s
        return s

    def turn(self, text):
        n, end = len(self.of("done")), time.monotonic() + 20
        self.s.send(text)
        while len(self.of("done")) == n and time.monotonic() < end:
            time.sleep(0.005)
        self.assertGreater(len(self.of("done")), n, "the turn did not end")
        return self.of("done")[-1]

    def of(self, kind):
        return [d for k, d in self.events if k == kind]

    def shapes(self, n=-1):
        """What stood in a request: the kinds of its items, after the system prompt."""
        return [i.get("type") or i["role"] for i in self.server.asked[n]["input"][1:]]

    def test_it_goes_on_after_a_tool_with_what_it_thought(self):
        self.session(answer(think("先看文件"), say("我看一下。", "commentary"), call("read_file", "c1", path="a.txt")), answer(think("看到了"), say("里面是一二三。", "final_answer")),
                     answer(say("不客气。", "final_answer")))
        done = self.turn("a.txt 里写了什么")
        self.assertEqual((done["status"], done["message"], self.server.wrong), ("ok", "我看一下。\n里面是一二三。", []))
        self.assertEqual(self.shapes(), ["user", "reasoning", "message", "function_call", "function_call_output"])
        self.assertIn("一二三", self.server.asked[1]["input"][-1]["output"])
        self.turn("谢谢")
        self.assertEqual((self.shapes(), self.server.wrong), (["user", "reasoning", "message", "function_call", "function_call_output", "reasoning", "message", "user"], []))
        self.assertEqual([i["phase"] for i in self.server.asked[2]["input"] if i.get("type") == "message"], ["commentary", "final_answer"])
        self.assertEqual("".join(d["text"] for d in self.of("thought")), "先看文件看到了")
        self.assertNotIn("思考过程", self.server.asked[0]["input"][0]["content"])
        self.assertEqual(self.server.asked[0]["reasoning"], {"effort": "low", "summary": "auto"})
        self.assertEqual(self.server.asked[0]["input"], self.server.asked[1]["input"][:2])  # the cache holds what begins the same

    def test_two_calls_at_once_and_one_that_is_mended(self):
        self.session(answer(think("都看"), call("read_file", "c1", path="a.txt"), call("Read", "c2", file_path="b.txt")), answer(say("看完了。")))
        self.assertEqual((self.turn("看看两个文件")["status"], self.server.wrong), ("ok", []))
        self.assertEqual(self.shapes(), ["user", "reasoning", "function_call", "function_call", "function_call_output", "function_call_output"])
        self.assertEqual([(i["name"], json.loads(i["arguments"])) for i in self.server.asked[1]["input"] if i.get("type") == "function_call"],
                         [("read_file", {"path": "a.txt"}), ("read_file", {"path": "b.txt"})])

    def test_it_is_still_there_after_a_restart(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt"), seal="-sk-" + "a1B2" * 9 + "-AKIA" + "Z9" * 9), answer(think("好"), say("看完了。")), answer(say("在。")))
        self.turn("看 a.txt")
        self.s.close()
        self.session(server=self.server)
        self.turn("还在吗")
        self.assertEqual((self.server.wrong, self.shapes()), ([], ["user", "reasoning", "function_call", "function_call_output", "reasoning", "message", "user"]))

    def test_a_key_in_an_answer_is_not_kept_with_it(self):
        self.session(answer(say(f"你的 key 是 {KEY} 。")))
        self.turn("我的 key")
        kept = self.store.context_file.read_text("utf-8")
        self.assertIn('"items"', kept)
        self.assertNotIn(KEY, kept)

    def test_what_was_sealed_for_another_account(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt")), answer(say("看完了。")), answer(say("在。")))
        self.turn("看 a.txt")
        self.server.given.clear()  # it cannot open any of it now
        self.assertEqual((self.turn("还在吗")["message"], len(self.server.wrong)), ("在。", 1))
        self.assertEqual(self.shapes(), ["user", "function_call", "function_call_output", "assistant", "user"])

    def test_and_after_a_restart_it_is_not_asked_with_it_again(self):
        self.session(answer(think("想到"), say("记住了。")), answer(say("在。")), answer(say("还在。")))
        self.turn("记住 7")
        self.server.given.clear()
        self.assertEqual((self.turn("在吗")["message"], len(self.server.wrong)), ("在。", 1))
        self.s.close()
        self.session(server=self.server)
        self.assertEqual((self.turn("还在吗")["message"], len(self.server.wrong)), ("还在。", 1))

    def test_what_was_sealed_for_another_account_when_it_is_too_long(self):
        """The summary is asked for first then, and it is not to be lost; nor is anything when the vendor is busy just then."""
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt")), answer(think("好", tokens=9000), say("看完了。")),
                     refusal(503, "server_is_overloaded", type="service_unavailable_error"), answer(say("前面看过 a.txt。")), answer(say("在。")))
        self.turn("看 a.txt")
        self.server.given.clear()
        with mock.patch.object(native_context, "LIMIT", 9000), mock.patch.object(native_context.Context, "seam", lambda s, keep=0: len(s.items) - 1):
            self.assertEqual(self.turn("还在吗")["message"], "在。")
        self.assertEqual([w[:21] for w in self.server.wrong], ["The encrypted content"] * 2)
        self.assertIn("前面看过 a.txt。", self.server.asked[-1]["input"][1]["content"])

    def test_a_stop_after_a_picture_leaves_no_call_without_a_result(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "p.png")
        self.session(answer(call("read_file", "c1", path="p.png"), call("read_file", "c2", path="a.txt"), call("read_file", "c3", path="b.txt")), answer(say("好。")))
        run = self.s._call

        def stopped(turn, ctx, cid, *a, **kw):
            r = run(turn, ctx, cid, *a, **kw)
            if cid == "c2":
                turn.stop.set()
            return r
        self.s._call = stopped
        self.assertEqual(self.turn("看看")["status"], "interrupted")
        self.assertEqual((self.turn("接着")["message"], self.server.wrong), ("好。", []))
        self.assertEqual(self.shapes(), ["user"] + ["function_call"] * 3 + ["function_call_output"] * 3 + ["user", "user"])

    def test_a_picture_it_does_not_take_makes_room(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "p.png")
        no = refusal(400, "image_too_large", "The image is too large: the maximum is 30000 patches.")
        self.session(answer(say("在。")), answer(call("read_file", "c1", path="p.png"), call("read_file", "c2", path="a.txt")), no, answer(say("这张看不了。")), answer(say("在。")))
        self.turn("在吗")
        self.assertEqual((self.turn("看图")["message"], self.turn("还在吗")["message"], self.server.wrong), ("这张看不了。", "在。", []))
        body = self.server.asked[3]["input"]
        self.assertEqual((body[1]["content"][-2:], body[-1]["content"][:12]), ("在吗", "（GPT 不收这张图，已"))  # nothing else is gone
        self.assertTrue(any("一二三" in i["output"] for i in body if i.get("type") == "function_call_output"))
        self.server.script += [answer(call("read_file", "c3", path="p.png")), no, no, answer(say("在。"))]  # and when it was not only the picture
        self.assertEqual((self.turn("看图")["status"], self.turn("在吗")["message"], self.server.wrong), ("error", "在。", []))

    def test_nor_does_an_older_one_that_another_model_took_stand_in_the_way(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "p.png")
        no = refusal(400, "image_too_large", "The image is too large: the maximum is 1536 patches.")
        self.session(answer(call("read_file", "c1", path="p.png")), answer(say("红的。")), no, answer(say("在。")))
        self.turn("看图")
        self.s.restart("gpt-6-luna")
        self.assertEqual((self.turn("在吗")["message"], self.server.wrong), ("在。", []))
        self.assertNotIn("input_image", json.dumps(self.server.asked[-1]))
        self.assertIn("红的。", json.dumps(self.server.asked[-1], ensure_ascii=False))

    def test_a_picture_that_moves_is_shown_as_one_that_does_not(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "m.gif", save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")])
        Image.new("RGB", (8, 8), "red").save(self.tmp / "s.gif")
        self.session(answer(call("read_file", "c1", path="m.gif"), call("read_file", "c2", path="s.gif")), answer(say("好。")))
        self.assertEqual(self.turn("看图")["status"], "ok")
        self.assertEqual([p["image_url"].split(";")[0] for p in self.server.asked[1]["input"][-1]["content"][1:]], ["data:image/jpeg", "data:image/gif"])

    def test_what_a_filter_has_stopped_is_not_carried_out(self):
        self.session(answer(say("我来写。"), call("write_file", "c1", path="n.txt", content="x"), why="content_filter"), answer(say("在。")))
        self.assertEqual(self.turn("写一个")["message"], "我来写。（GPT 不肯回答这个。）")
        self.assertFalse((self.tmp / "n.txt").exists())
        self.assertEqual((self.turn("在吗")["message"], self.server.wrong), ("在。", []))

    def test_a_picture_is_seen(self):
        from PIL import Image
        Image.new("RGB", (8, 8), "red").save(self.tmp / "p.png")
        self.session(answer(call("read_file", "c1", path="p.png")), answer(say("一张图。")))
        self.assertEqual((self.turn("看图")["status"], self.server.wrong), ("ok", []))
        picture = self.server.asked[1]["input"][-1]["content"][-1]
        self.assertEqual((picture["type"], picture["image_url"][:22]), ("input_image", "data:image/png;base64,"))

    def test_an_answer_in_pieces(self):
        self.session(answer(think("长"), say("第一段。"), why="max_output_tokens"), answer(say("第二段。")), answer(say("在。")))
        self.assertEqual(self.turn("写长一点")["message"], "第一段。第二段。")
        self.assertEqual(self.shapes(), ["user", "assistant", "user"])
        self.turn("在吗")
        self.assertEqual((self.shapes(), self.server.asked[2]["input"][2]["content"], self.server.wrong), (["user", "assistant", "user"], "第一段。第二段。", []))

    def test_a_busy_one_is_asked_again(self):
        self.session(refusal(503, "server_is_overloaded", type="service_unavailable_error"), refusal(429, "slow_down", type="rate_limit_error"), answer(say("好。")))
        self.assertEqual((self.turn("你好")["message"], [d["text"] for d in self.of("api_error")]), ("好。", ["GPT 限流了，正在重试。"]))

    def test_no_credit_is_said_once(self):
        self.session(refusal(429, "credit_balance_exhausted", type="insufficient_quota"))
        done = self.turn("你好")
        self.assertEqual((done["status"], done["message"], len(self.server.asked)), ("error", "GPT 余额不足，充值后再说。", 1))

    def test_words_it_does_not_take_make_room(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt")), refusal(400, "invalid_prompt", "flagged"), answer(say("这份看不了。")))
        self.assertEqual((self.turn("看 a.txt")["message"], self.server.wrong), ("这份看不了。", []))
        self.assertIn("GPT 不收这段内容", self.server.asked[2]["input"][-1]["output"])

    def test_one_it_has_stopped_is_not_tried_again(self):
        self.session(answer(call("read_file", "c1", path="a.txt")), refusal(403, "misalignment_policy_violation", "stopped"))
        done = self.turn("看 a.txt")
        self.assertEqual((done["status"], len(self.server.asked)), ("error", 2))
        self.assertIn("安全审查停掉了这个对话", done["message"])

    def test_too_long_is_cut(self):
        long = refusal(400, "context_length_exceeded", "Your input exceeds the context window of this model. Please adjust your input and try again.")
        self.session(answer(think("看"), say("一。" * 300)), answer(say("二。" * 300)), long, answer(say("好。")))
        for text in ("甲", "乙"):
            self.turn(text)
        self.assertEqual((self.turn("丙")["message"], self.server.wrong), ("好。", []))
        self.assertLess(len(json.dumps(self.server.asked[3])), len(json.dumps(self.server.asked[2])))

    def test_a_long_conversation_is_summed_up(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt")), answer(think("好", tokens=9000), say("看完了。")), answer(say("前面看过 a.txt。")), answer(say("在。")))
        self.turn("看 a.txt")
        with mock.patch.object(native_context, "LIMIT", 9000), mock.patch.object(native_context.Context, "seam", lambda s, keep=0: len(s.items) - 1):
            self.assertEqual((self.turn("还在吗")["message"], self.server.wrong), ("在。", []))
        self.assertEqual((self.shapes(2)[-2:], self.shapes()), (["message", "user"], ["user", "user"]))  # it is asked with all of it, sealed parts too
        self.assertIn("前面看过 a.txt。", self.server.asked[3]["input"][1]["content"])

    def test_another_vendor_gets_the_words(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt")), answer(say("看完了。")))
        self.turn("看 a.txt")
        self.s.restart("deepseek-flash", provider="deepseek")
        self.assertEqual([m["role"] for m in self.s.context.messages], ["user", "assistant"])
        self.assertNotIn("encrypted_content", self.store.context_file.read_text("utf-8"))

    def test_the_test_button(self):
        for step, ok, words in ((answer(say("好")), True, "接通了，GPT 用"), (refusal(401, "invalid_api_key"), False, "GPT 的 API key 无效：设置 → AI 服务商，换一个。")):
            self.serve(step)
            cfg = config.Config()
            cfg.providers = {"openai": {"chat_url": self.server.url}}
            with mock.patch.object(api, "testing", mock.Mock(under_test_runner=lambda: False)):
                r = api.probe("openai", cfg, 5.0)
            self.assertEqual((r["ok"], r["message"][:len(words)], self.server.wrong), (ok, words, []))

    def test_a_connection_that_goes_in_the_middle(self):
        self.session(lambda server, h, body: server.stream(h, server.events((think("想"), say("说到一半就断了，")), body), 17), answer(say("接着说完。")))
        self.assertEqual((self.turn("说吧")["status"], self.server.wrong), ("ok", []))
        self.assertTrue(self.of("done")[-1]["message"].endswith("接着说完。"))

    def test_a_stop_before_the_tool_has_answered(self):
        self.session(answer(think("看"), call("read_file", "c1", path="a.txt"), call("read_file", "c2", path="b.txt")), answer(say("好。")))
        run = self.s._call

        def stopped(turn, *a, **kw):
            r = run(turn, *a, **kw)
            turn.stop.set()
            return r
        self.s._call = stopped
        self.assertEqual(self.turn("看看")["status"], "interrupted")
        self.s._call = run
        self.turn("接着")
        self.assertEqual((self.server.wrong, self.shapes()),
                         ([], ["user", "reasoning", "function_call", "function_call", "function_call_output", "function_call_output", "user"]))

    def test_the_depth_picked_goes_with_the_next_question(self):
        self.session(answer(say("一")), answer(say("二")), model="gpt-6-luna")
        self.turn("甲")
        self.s.effort = "off"
        self.turn("乙")
        self.assertEqual([b["reasoning"] for b in self.server.asked], [{"effort": "low", "summary": "auto"}, {"effort": "none"}])


class ContextTests(unittest.TestCase):
    def test_what_is_sealed_counts_by_what_it_took(self):
        m = {"role": "assistant", "content": "好"}
        self.assertEqual(native_context.weight({**m, "reasoning_tokens": 500, "items": [{"type": "reasoning", "encrypted_content": "x" * 9000}]}) - native_context.weight(m), 500)

    def test_an_answer_that_was_changed_goes_back_in_words(self):
        item = {"type": "message", "id": "m1", "role": "assistant", "content": [{"type": "output_text", "text": "好 的"}]}
        self.assertEqual(nr.items([{"role": "assistant", "content": "好的", "items": [item]}]), [item])
        self.assertEqual(nr.items([{"role": "assistant", "content": "好的（没说完）", "items": [item]}]), [{"role": "assistant", "content": "好的（没说完）"}])
        call_ = {"type": "function_call", "id": "f1", "call_id": "c1"}  # one that was not carried out: it has no result either
        self.assertEqual(nr.items([{"role": "assistant", "content": "好的", "items": [item, call_]}]), [{"role": "assistant", "content": "好的"}])


if __name__ == "__main__":
    unittest.main()
