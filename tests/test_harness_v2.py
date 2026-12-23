"""Tests for v2 Base Harness components:
- China-friendly web_search (Bing CN / Baidu / Bocha / page text extraction)
- Unified SessionStore (cross-model history, tool logs, unified diff snapshots & rollback)
- ok_use_mcp high-risk gate (auto-allow safe UI/UIA/browser actions; gate commands, kills, deletes)
- NativeSession direct engine (DeepSeek / Kimi / OpenAI API key without claude.exe or LiteLLM)
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, engine_native, ok_use_mcp, session_store, web_search


class WebSearchTests(unittest.TestCase):
    BING_HTML = """
    <html><body><ol id="b_results">
      <li class="b_algo">
        <h2><a href="https://example.com/a">DeepSeek 官方文档</a></h2>
        <div class="b_caption"><p>国内直连 API 指南与模型列表。</p></div>
      </li>
      <li class="b_algo">
        <h2><a href="https://example.com/b">ok-use GitHub</a></h2>
        <p class="b_lineclamp2">Windows background computer use MCP server.</p>
      </li>
    </ol></body></html>
    """

    BAIDU_HTML = """
    <html><body>
      <h3 class="t"><a href="https://baidu.example/1">百度结果标题</a></h3>
      <span class="content-right_8Zs40">这是一段百度摘要。</span>
    </body></html>
    """

    def test_parse_bing_and_baidu(self):
        bing = web_search.parse_bing_html(self.BING_HTML, limit=5)
        self.assertEqual(len(bing), 2)
        self.assertEqual(bing[0].title, "DeepSeek 官方文档")
        self.assertEqual(bing[0].url, "https://example.com/a")
        self.assertIn("国内直连", bing[0].snippet)

        baidu = web_search.parse_baidu_html(self.BAIDU_HTML, limit=5)
        self.assertEqual(len(baidu), 1)
        self.assertEqual(baidu[0].title, "百度结果标题")
        self.assertIn("百度摘要", baidu[0].snippet)

    def test_auto_fallback_from_bing_to_baidu(self):
        calls = []

        def fake_get(url: str) -> str:
            calls.append(url)
            if "cn.bing.com" in url:
                raise OSError("bing timeout")
            return self.BAIDU_HTML

        res = web_search.search("测试查询", limit=3, getter=fake_get)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "baidu")
        self.assertEqual(len(calls), 2)
        self.assertIn("百度结果标题", res["message"])

    def test_bocha_provider(self):
        def fake_post(url, payload, headers=None):
            self.assertIn("bochaai", url)
            return {"data": {"webPages": {"value": [{"name": "Bocha Hit", "url": "https://bocha.test/1", "summary": "摘要内容"}]}}}

        res = web_search.search("DeepSeek", provider="bocha", api_key="sk-bocha-123456789012", poster=fake_post)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "bocha")
        self.assertEqual(res["results"][0]["title"], "Bocha Hit")

    def test_fetch_url_strips_scripts_and_tags(self):
        html_doc = "<html><head><script>alert(1)</script><style>body{}</style></head><body><h1>标题</h1><p>正文内容。</p></body></html>"
        res = web_search.fetch_url("https://example.com/page", getter=lambda u: html_doc)
        self.assertTrue(res["ok"])
        self.assertIn("标题", res["text"])
        self.assertIn("正文内容。", res["text"])
        self.assertNotIn("alert", res["text"])
        self.assertFalse(web_search.fetch_url("ftp://bad")["ok"])


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.store = session_store.SessionStore("proj-1", path=self.tmp / "proj-1.json")

    def test_turns_tools_diffs_and_rollback(self):
        target = self.tmp / "hello.py"
        target.write_text("x = 1\n", encoding="utf-8")
        created = self.tmp / "new.txt"

        t = self.store.begin_turn("改一下 hello.py", provider="deepseek", model="deepseek-flash")
        self.store.record_tool_call(t["id"], tool_id="c1", name="edit_file", arguments={"path": str(target)}, output="ok", ok=True, duration_ms=12)
        target.write_text("x = 2\n", encoding="utf-8")
        diff_edit = self.store.record_file_diff(t["id"], str(target), "x = 1\n", "x = 2\n")
        self.assertEqual(diff_edit["action"], "edit")
        self.assertIn("-x = 1", diff_edit["diff"])
        self.assertIn("+x = 2", diff_edit["diff"])

        created.write_text("fresh\n", encoding="utf-8")
        self.store.record_file_diff(t["id"], str(created), None, "fresh\n")
        self.store.finish_turn(t["id"], "已经改好了。")

        # Reload from disk and verify persistence + handoff
        reloaded = session_store.SessionStore("proj-1", path=self.tmp / "proj-1.json")
        self.assertEqual(len(reloaded.turns), 1)
        self.assertEqual(reloaded.turns[0]["tools"][0]["output"], "ok")
        handoff = reloaded.export_handoff_context()
        self.assertIn("改一下 hello.py", handoff)
        self.assertIn("hello.py(edit)", handoff)

        # Dry run leaves files untouched
        dry = reloaded.rollback_turn(t["id"], dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertEqual(target.read_text("utf-8"), "x = 2\n")
        self.assertTrue(created.exists())

        # Real rollback restores edited file and deletes newly created file
        rb = reloaded.rollback_turn(t["id"], dry_run=False)
        self.assertTrue(rb["ok"])
        self.assertEqual(target.read_text("utf-8"), "x = 1\n")
        self.assertFalse(created.exists())


class OkUseGateTests(unittest.TestCase):
    def test_safe_actions_auto_pass_and_high_risk_gated(self):
        # Routine UIA / observe / browser actions run without asking
        for name, args in (
            ("inspect_window", {"window": "Notepad"}),
            ("find_elements", {"window": "Notepad", "interactive_only": True}),
            ("element_text", {"window": "Notepad"}),
            ("screenshot", {"window": "Notepad"}),
            ("click", {"window": "Notepad", "x": 100, "y": 50}),
            ("element_action", {"window": "Notepad", "element": "e3", "name": "保存"}),
            ("type_text", {"window": "Notepad", "text": "hello world"}),
            ("playwright_env", {}),
            ("launch", {"target": "notepad.exe"}),
        ):
            need, _, _, _ = ok_use_mcp.classify_high_risk(name, args)
            self.assertFalse(need, f"{name} with {args} should auto-pass")

        # High-risk actions MUST be gated
        need, act, q, _ = ok_use_mcp.classify_high_risk("run_command", {"command": "dir C:\\"})
        self.assertTrue(need)
        self.assertEqual(act, "ok_use_command")
        self.assertIn("运行系统命令", q)

        need, act, q, _ = ok_use_mcp.classify_high_risk("kill_process", {"name": "notepad.exe"})
        self.assertTrue(need)
        self.assertEqual(act, "ok_use_kill")

        need, _, _, _ = ok_use_mcp.classify_high_risk("launch", {"target": "cmd.exe", "elevated": True})
        self.assertTrue(need)

        need, act, _, _ = ok_use_mcp.classify_high_risk("key", {"keys": "delete"})
        self.assertTrue(need)
        self.assertEqual(act, "ok_use_delete")

        need, act, _, _ = ok_use_mcp.classify_high_risk("element_action", {"name": "删除文件"})
        self.assertTrue(need)
        self.assertEqual(act, "ok_use_delete")

        need, _, q, _ = ok_use_mcp.classify_high_risk("batch", {"steps": [
            {"tool": "click", "x": 1, "y": 2},
            {"tool": "kill_process", "pid": 1234},
        ]})
        self.assertTrue(need)
        self.assertIn("批量操作", q)

    def test_bridge_blocks_denied_high_risk_call(self):
        asked = []
        bridge = ok_use_mcp.OkUseBridge(
            command=["fake-ok-use"],
            ask_fn=lambda a, q, d, f=None: (asked.append((a, q)), (False, "用户拒绝"))[1],
        )
        res = bridge.call_tool("run_command", {"command": "del important.txt"})
        self.assertTrue(res["isError"])
        self.assertEqual(asked[0][0], "ok_use_command")


class NativeEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = config.Config()
        self.cfg.working_directory = str(self.tmp)
        self.cfg.desktop_enabled = False
        self.store = session_store.SessionStore("native-test", path=self.tmp / "store.json")

    def test_streaming_tool_loop_edit_diff_and_rollback(self):
        sample = self.tmp / "app.txt"
        sample.write_text("hello\nworld\n", encoding="utf-8")

        calls = {"n": 0}

        def fake_llm(url, key, payload, on_delta, stop_event):
            calls["n"] += 1
            if calls["n"] == 1:
                return {
                    "content": "",
                    "tool_calls": [{
                        "id": "call_1", "type": "function",
                        "function": {
                            "name": "edit_file",
                            "arguments": json.dumps({"path": "app.txt", "old_text": "world", "new_text": "deepseek"}),
                        },
                    }],
                    "usage": {"input": 50, "output": 20, "cache_read": 0, "cache_write": 0},
                }
            on_delta("改好了。")
            return {"content": "改好了。", "tool_calls": [], "usage": {"input": 60, "output": 10, "cache_read": 0, "cache_write": 0}}

        events = []
        done = threading.Event()

        def on_ev(kind, data):
            events.append((kind, data))
            if kind == "done":
                done.set()

        sess = engine_native.NativeSession(
            self.cfg, "system", on_ev, cwd=str(self.tmp), line_id="native-test",
            provider="deepseek", store=self.store, llm_call=fake_llm,
        )
        sess.start()
        sess.send("把 world 改成 deepseek")
        self.assertTrue(done.wait(5.0))

        self.assertEqual(sample.read_text("utf-8"), "hello\ndeepseek\n")
        kinds = [k for k, _ in events]
        self.assertIn("tool", kinds)
        self.assertIn("tool_result", kinds)
        self.assertIn("diff", kinds)
        self.assertIn("text", kinds)
        self.assertIn("usage", kinds)

        # Rollback via NativeSession.rewind_files restores app.txt
        rb = sess.rewind_files()
        self.assertTrue(rb["ok"])
        self.assertEqual(sample.read_text("utf-8"), "hello\nworld\n")

    def test_native_chat_url_conversion(self):
        self.assertEqual(engine_native.native_chat_url("deepseek"), "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(engine_native.native_chat_url("kimi"), "https://api.moonshot.cn/v1/chat/completions")
        cfg = config.Config()
        cfg.providers = {"kimi": {"base_url": "https://api.moonshot.ai/anthropic"}}
        self.assertEqual(engine_native.native_chat_url("kimi", cfg), "https://api.moonshot.ai/v1/chat/completions")


if __name__ == "__main__":
    unittest.main()
