import unittest

from voiceclaude import mcp_server, switchboard, text
from voiceclaude.app_requests import REQUEST_PATHS


class PhraseToolTests(unittest.TestCase):
    """Everything a fixed phrase does is also a tool a line can call, except what undoes the user's own words
    (rewind_last, cancel_queue) and shutting the service down."""

    def test_the_tools_and_their_arguments(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        want = {"open_board": [], "open_settings": ["page"], "switch_line": ["to"],
                "background": ["mode"], "usage_status": [], "set_transparent": ["on"]}
        for name, args in want.items():
            self.assertEqual(tools.get(name), args, name)
        for never in ("rewind_last", "cancel_queue", "shutdown_daemon", "open_access", "transparent"):
            self.assertNotIn(never, tools)
        self.assertLessEqual({"open_board", "open_settings"}, switchboard.FRONTEND_PATHS)
        self.assertFalse({"switch_line", "background", "usage_status"} & switchboard.FRONTEND_PATHS)

    def test_the_standby_tools(self):
        """守卫 (the wake-word standby) by voice: the window does it, as on the settings page."""
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["standby"].parameters["properties"]), ["action"])
        self.assertEqual(list(tools["set_wake_word"].parameters["properties"]), ["keyword"])
        for action in ("on", "off", "status", "autostart_on", "autostart_off"):
            self.assertIn(action, tools["standby"].description)
        self.assertIn("英文", tools["set_wake_word"].description)
        self.assertLessEqual({"standby", "set_wake_word"}, switchboard.FRONTEND_PATHS)

    def test_the_update_tools(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual((tools["check_update"], tools["update"]), ([], ["mode", "path"]))
        self.assertIn("check_update", switchboard.FRONTEND_PATHS)
        self.assertNotIn("update", switchboard.FRONTEND_PATHS)  # asked first, by the service
        # the spoken question and a download fit in the call: no "语音助手没有响应" while the update goes on
        self.assertGreaterEqual(mcp_server.TIMEOUTS["update"], 300)
        self.assertIn("undo", switchboard.Switchboard.UPDATE_QUESTIONS, "the way back is asked like the way forward")
        self.assertEqual(text.fixed_phrase("退回上一版"), "undo_update")
        self.assertEqual(text.fixed_phrase("好，撤销更新"), "undo_update")
        self.assertNotIn("undo_update", switchboard.PHRASES, "the window handles it")

    def test_reading_out_colours_search_and_conversations(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual({k: tools.get(k) for k in ("set_read_aloud", "set_theme", "set_search", "new_chat", "rollback_diffs")},
                         {"set_read_aloud": ["on"], "set_theme": ["theme"], "set_search": ["provider"], "new_chat": ["title", "folder"],
                          "rollback_diffs": ["turn_id"]})
        self.assertLessEqual({"set_read_aloud", "set_theme"}, switchboard.FRONTEND_PATHS)
        self.assertLessEqual({"set_read_aloud", "set_theme"}, set(REQUEST_PATHS))
        self.assertEqual({w: text.fixed_phrase(w) for w in ("关掉朗读", "好，把朗读打开", "开个新对话", "把文件改回去")},
                         {"关掉朗读": "read_aloud_off", "好，把朗读打开": "read_aloud_on", "开个新对话": "new_chat", "把文件改回去": "rollback_files"})
        for w in ("不要新对话", "新对话里说", "朗读的速度快一点", "别把文件改回去", "要不要关掉朗读", "等它做完再开新对话"):
            self.assertIsNone(text.fixed_phrase(w), w)

    def test_a_check_of_our_own_changes_fits_in_the_call(self):
        self.assertGreaterEqual(mcp_server.TIMEOUTS["self_dev_verify"], 300)

    def test_board_status_is_answered_by_the_service(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["board_status"].parameters["properties"]), ["line"])
        self.assertIn("open_board", tools["board_status"].description)  # 先 board_status，没开才 open_board
        self.assertNotIn("board_status", switchboard.FRONTEND_PATHS)


if __name__ == "__main__":
    unittest.main()
