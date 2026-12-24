import asyncio
import unittest
from unittest import mock

from voiceclaude import manager_server, mcp_server
from voiceclaude.control import ControlServer

SAMPLE = {"string": "x", "integer": 12, "number": 1.0, "boolean": True, "object": {"B3": "1"}}


def sample(prop: dict):
    kind = prop.get("type", "string")
    return [sample(prop.get("items", {}))] if kind == "array" else SAMPLE[kind]


class ToolArgumentsTests(unittest.TestCase):
    """Every tool of both tool servers, run the way the MCP library runs it, reaches the service with its arguments.
    A tool argument named like the helper's own parameter (board_show's `path`) made every call crash, and the model
    saw only "Error executing tool board_show"."""

    def test_every_tool_reaches_the_service_with_its_arguments(self):
        for mod in (mcp_server, manager_server):
            seen = []
            srv = ControlServer(lambda path, data: (seen.append((path, data)), {"ok": True, "message": "好"})[1])
            try:
                with mock.patch.object(mod, "PORT", str(srv.port)):
                    tools = mod.server._tool_manager.list_tools()
                    self.assertTrue(tools)
                    for tool in tools:
                        props = tool.parameters.get("properties", {})
                        args = {k: sample(p) for k, p in props.items()}
                        seen.clear()
                        out = asyncio.run(tool.run(args, context=None))
                        self.assertEqual(out, "好", tool.name)
                        self.assertEqual(seen[0][0], tool.name)
                        self.assertLessEqual(set(args), set(seen[0][1]), tool.name)
            finally:
                srv.close()
        self.assertIn("board_show", [t.name for t in mcp_server.server._tool_manager.list_tools()])

    def test_an_argument_that_is_not_known(self):
        """The library drops it. When it says what is to stay, more would go than was meant."""
        for name, args in (("delete_files", {"path": ".", "files": "*", "exclude": "*合同*"}), ("move_files", {"path": ".", "rules": [], "skip": "*合同*"})):
            with mock.patch.object(mcp_server, "call") as call, self.assertRaisesRegex(Exception, "没有 (exclude|skip) 这一项，没有执行。能写的有 path、"):
                asyncio.run(mcp_server.server.call_tool(name, args))
            call.assert_not_called()
        with mock.patch.object(mcp_server, "call", return_value="好") as call:
            asyncio.run(mcp_server.server.call_tool("delete_files", {"path": ".", "files": "*", "skip": "*合同*"}))
            asyncio.run(mcp_server.server.call_tool("memories", {"why": "x"}))
        self.assertEqual((call.call_args_list[0].kwargs["skip"], call.call_count), ("*合同*", 2))


if __name__ == "__main__":
    unittest.main()
