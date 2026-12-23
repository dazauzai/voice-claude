"""ok_use_mcp.py: everyday steps pass, what can do damage is asked about, whatever way it is written."""
from __future__ import annotations

import io
import json
import threading
import unittest

from voiceclaude import mcp_client, ok_use_mcp, risk


def asks(tool, args, **kw):
    q = ok_use_mcp.questions(tool, args, **kw)
    return [r[1] for r in q]


class Fake(ok_use_mcp.OkUseBridge):
    """ok-use's answers without ok-use."""

    WINDOWS = [{"hwnd": 11, "title": "记事本", "process": "notepad.exe", "pid": 5, "foreground": True},
               {"hwnd": 12, "title": "PowerShell", "process": "WindowsTerminal.exe", "pid": 6}]

    def __init__(self, yes=True, kinds_ok=True):
        self.asked, self.checked, self.ran = [], [], []
        super().__init__(command=["ok-use"], ask_fn=lambda a, q, d, f=None: (self.asked.append((a, q, f)), (yes, "" if yes else "不同意"))[1],
                         check_fn=lambda kinds: (self.checked.append(kinds), (kinds_ok, "" if kinds_ok else "禁止"))[1])

    def start(self):
        return True

    def _rpc(self, method, params, timeout=60.0, stop=None):
        name = params["name"]
        if name == "list_windows":
            return {"content": [{"type": "text", "text": json.dumps({"windows": self.WINDOWS})}]}
        self.ran.append((name, params["arguments"]))
        if name == "find_elements":
            return {"content": [{"type": "text", "text": json.dumps({"elements": [
                'e1 pane "整个窗口" @[0, 0, 800, 600]', 'e12 button "删除" @[10, 10, 80, 30]', 'e13 button "保存" @[100, 10, 80, 30]']})}]}
        return {"content": [{"type": "text", "text": "ok"}]}


class QuestionTests(unittest.TestCase):
    def test_everyday_steps_are_not_asked_about(self):
        for tool, args in (("inspect_window", {"window": "a"}), ("find_elements", {"window": "a"}), ("screenshot", {"window": "a"}),
                           ("click", {"window": "a", "x": 1, "y": 2}), ("type_text", {"window": "a", "text": "hello"}),
                           ("playwright_env", {}), ("launch", {"target": "notepad.exe"}), ("launch", {"target": "https://a.test"}),
                           ("batch", {"steps": [{"tool": "click", "window": "a", "x": 1, "y": 1}, {"tool": "wait", "seconds": 1}]})):
            self.assertEqual(asks(tool, args), [], (tool, args))

    def test_what_can_do_damage_is(self):
        for tool, args, action in (("run_command", {"command": "dir"}, "ok_use_command"), ("kill_process", {"pid": 4}, "ok_use_kill"),
                                   ("launch", {"target": "cmd.exe", "arguments": "/c rd x"}, "ok_use_command"),
                                   ("launch", {"target": "notepad.exe", "elevated": True}, "ok_use_command"),
                                   ("launch", {"target": "a.bat"}, "ok_use_command"),
                                   ("key", {"keys": "delete", "window": "a"}, "ok_use_delete")):
            self.assertEqual(asks(tool, args), [action], (tool, args))

    def test_batch_steps_in_both_spellings(self):
        for step in ({"tool": "kill_process", "pid": 4}, {"name": "kill_process", "pid": 4}, {"tool": "kill_process", "args": {"pid": 4}},
                     {"tool": "run_command", "command": "echo harmless", "args": {"command": "x"}}):
            self.assertEqual(len(asks("batch", {"steps": [step]})), 1, step)
        # ok-use runs the nested arguments when both are there: so are they the ones asked about
        q = ok_use_mcp.questions("batch", {"steps": [{"tool": "run_command", "command": "shown", "args": {"command": "really"}}]})
        self.assertIn("really", q[0][2])

    def test_a_batch_asks_once_for_each_permission_and_names_every_step(self):
        q = ok_use_mcp.questions("batch", {"steps": [{"tool": "run_command", "command": "one"}, {"tool": "run_command", "command": "two"},
                                                     {"tool": "kill_process", "pid": 4}]})
        self.assertEqual([r[1] for r in q], ["ok_use_command", "ok_use_kill"])
        self.assertIn("one", q[0][2])
        self.assertIn("two", q[0][2])
        # in 通透模式 the worst step decides
        self.assertEqual(risk.classify("ok_use_command", "", "", {"kind": "steps", "steps": [
            {"kind": "shell", "command": "dir"}, {"kind": "shell", "command": "del a.txt"}]})[0], risk.DELETE)

    def test_who_takes_the_mouse(self):
        for tool, args, real in (("click", {"x": 1, "y": 1}, True), ("click", {"x": 1, "y": 1, "window": "a"}, False),
                                 ("click", {"window": "a", "mode": "foreground"}, True), ("drag", {"window": "a"}, True),
                                 ("drag", {"window": "a", "mode": "background"}, False), ("key", {"keys": "a"}, True),
                                 ("element_action", {"element": "e1"}, False), ("element_action", {"element": "e1", "allow_focus_change": True}, True),
                                 ("screenshot", {}, False)):
            self.assertEqual(ok_use_mcp.takes_over(tool, args), real, (tool, args))


class BridgeTests(unittest.TestCase):
    def test_no_means_it_does_not_run(self):
        b = Fake(yes=False)
        res = b.call_tool("run_command", {"command": "dir"})
        self.assertTrue(res["isError"])
        self.assertEqual(b.ran, [])

    def test_an_element_is_known_by_its_name(self):
        b = Fake()
        b.call_tool("find_elements", {"window": "记事本"})
        b.call_tool("element_action", {"element": "e13"})
        self.assertEqual(b.asked, [])
        b.call_tool("element_action", {"element": "e12"})
        self.assertEqual(b.asked[0][0], "ok_use_delete")
        self.assertIn("删除", b.asked[0][1])

    def test_so_is_the_spot_a_click_lands_on(self):
        b = Fake()
        b.call_tool("find_elements", {"window": "记事本"})
        b.call_tool("click", {"window": "记事本", "x": 120, "y": 20})
        self.assertEqual(b.asked, [])
        b.call_tool("click", {"window": "记事本", "x": 20, "y": 20})
        self.assertEqual(b.asked[0][0], "ok_use_delete")

    def test_a_command_typed_into_a_terminal(self):
        b = Fake()
        b.call_tool("type_text", {"window": "PowerShell", "text": "Get-ChildItem"})
        self.assertEqual(b.asked, [])
        b.call_tool("type_text", {"window": "PowerShell", "text": "shutdown /s"})
        self.assertEqual(b.asked[0][0], "ok_use_command")
        b.call_tool("type_text", {"window": "process:notepad", "text": "shutdown /s"})
        self.assertEqual(len(b.asked), 1)  # just words in a document

    def test_typing_into_a_claude_window_is_a_message(self):
        b = Fake()
        b.WINDOWS = [{"hwnd": 13, "title": "Claude", "process": "claude.exe", "pid": 7}]
        b.call_tool("type_text", {"window": "Claude", "text": "hi"})
        self.assertEqual(b.asked[0][0], "type")
        self.assertEqual(risk.classify("type", "", "", b.asked[0][2])[0], risk.SEND)

    def test_the_real_mouse_is_asked_for_once_in_a_while(self):
        b = Fake()
        for _ in range(3):
            b.call_tool("click", {"x": 1, "y": 1})
        self.assertEqual([a for a, _, _ in b.asked], ["ok_use_foreground"])
        b._foreground_until = 0.0
        b.call_tool("click", {"x": 1, "y": 1})
        self.assertEqual(len(b.asked), 2)

    def test_what_the_table_forbids_does_not_run(self):
        b = Fake(kinds_ok=False)
        self.assertTrue(b.call_tool("click", {"window": "a", "x": 1, "y": 1})["isError"])
        self.assertEqual((b.checked, b.ran), ([["click"]], []))
        b.call_tool("wait", {"seconds": 1})  # touches no window
        self.assertEqual(len(b.ran), 1)

    def test_not_installed(self):
        b = ok_use_mcp.OkUseBridge()
        b._command = lambda: None
        self.assertEqual([t["name"] for t in b.list_tools()], ["ok_use_status"])
        res = b.call_tool("click", {})
        self.assertIn("ok-use", res["content"][0]["text"])
        self.assertNotIn("setup", ok_use_mcp.INSTALL_HELP)


class ServerTests(unittest.TestCase):
    def test_the_stdio_server_answers(self):
        b = Fake()
        b._tools = [{"name": "click", "inputSchema": {"type": "object"}}]
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "wait", "arguments": {"seconds": 0}}},
                 {"jsonrpc": "2.0", "id": 4, "method": "nope"}]
        out, got = io.StringIO(), threading.Event()
        real = out.write
        out.write = lambda s: (real(s), got.set() if out.getvalue().count("\n") >= 4 else None)[0]
        ok_use_mcp.run_stdio_proxy(io.StringIO("\n".join(json.dumps(x) for x in lines)), out, b)
        self.assertTrue(got.wait(15))
        replies = {m["id"]: m for m in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual(replies[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(replies[2]["result"]["tools"][0]["name"], "click")
        self.assertEqual(replies[3]["result"]["content"][0]["text"], "ok")
        self.assertEqual(replies[4]["error"]["code"], -32601)


SERVER = r'''
import json, sys, time
for raw in sys.stdin:
    m = json.loads(raw)
    if "id" not in m: continue
    if m["method"] == "initialize": r = {"capabilities": {}}
    elif m["method"] == "tools/list": r = {"tools": [{"name": "echo"}]} if m["params"].get("cursor") else {"tools": [{"name": "slow"}], "nextCursor": "2"}
    elif m["params"]["name"] == "slow": time.sleep(20); r = {}
    elif m["params"]["name"] == "die": sys.exit(1)
    else: r = {"content": [{"type": "text", "text": m["params"]["arguments"]["say"]}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
'''


class ClientTests(unittest.TestCase):
    def setUp(self):
        import sys
        self.c = mcp_client.McpClient([sys.executable, "-X", "utf8", "-c", SERVER], name="t")
        self.addCleanup(self.c.close)

    def test_tools_and_calls(self):
        self.assertEqual([t["name"] for t in self.c.list_tools()], ["slow", "echo"])
        self.assertEqual(self.c.call_tool("echo", {"say": "你好"})["content"][0]["text"], "你好")

    def test_a_stop_does_not_wait_for_the_tool(self):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        with self.assertRaises(mcp_client.Stopped):
            self.c.call_tool("slow", {}, stop=stop)

    def test_a_server_that_dies_is_an_error_and_comes_back(self):
        with self.assertRaises(mcp_client.McpError):
            self.c.call_tool("die", {}, timeout=10)
        self.assertEqual(self.c.call_tool("echo", {"say": "again"})["content"][0]["text"], "again")


if __name__ == "__main__":
    unittest.main()
