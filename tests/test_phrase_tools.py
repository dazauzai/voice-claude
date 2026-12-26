import unittest
from unittest import mock

from voiceclaude import mcp_server, switchboard, text
from voiceclaude.app_requests import REQUEST_PATHS, RequestsMixin


class PhraseToolTests(unittest.TestCase):
    """Everything a fixed phrase does is also a tool a line can call, except what undoes the user's own words
    (rewind_last, cancel_queue) and shutting the service down."""

    def test_the_tools_and_their_arguments(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        want = {"open_board": [], "open_settings": ["page"], "switch_line": ["to"],
                "background": ["mode"], "usage_status": [], "check_network": [], "set_transparent": ["on"]}
        for name, args in want.items():
            self.assertEqual(tools.get(name), args, name)
        for never in ("rewind_last", "cancel_queue", "shutdown_daemon", "open_access", "transparent"):
            self.assertNotIn(never, tools)
        self.assertLessEqual({"open_board", "open_settings"}, switchboard.FRONTEND_PATHS)
        self.assertFalse({"switch_line", "background", "usage_status", "check_network"} & switchboard.FRONTEND_PATHS)

    def test_a_page_that_the_small_window_does_not_have(self):
        tools = {t.name for t in mcp_server.server._tool_manager.list_tools()}
        for page, tool in (("tasks", "schedule_list"), ("own", "own_tools"), ("deleted", "deleted_chats")):
            r = RequestsMixin._req_open_settings(mock.Mock(), {"page": page})
            self.assertEqual((r["ok"], tool in r["message"], tool in tools), (False, True, True), page)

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
        # the question, however long it waits for the user, and a download fit in the call: no "语音助手没有响应" meanwhile
        self.assertGreaterEqual(mcp_server.WAIT, 86_400)
        self.assertIn("undo", switchboard.Switchboard.UPDATE_QUESTIONS, "the way back is asked like the way forward")
        self.assertEqual(text.fixed_phrase("退回上一版"), "undo_update")
        self.assertEqual(text.fixed_phrase("好，撤销更新"), "undo_update")
        self.assertNotIn("undo_update", switchboard.PHRASES, "the window handles it")

    def test_reading_out_colours_search_and_conversations(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual({k: tools.get(k) for k in ("set_read_aloud", "set_notify", "set_live_text", "set_theme", "set_search", "new_chat", "rollback_diffs")},
                         {"set_read_aloud": ["on"], "set_notify": ["on"], "set_live_text": ["on"], "set_theme": ["theme"], "set_search": ["provider"], "new_chat": ["title", "folder"],
                          "rollback_diffs": ["turn_id", "only_deleted"]})
        self.assertLessEqual({"set_read_aloud", "set_notify", "set_theme"}, switchboard.FRONTEND_PATHS)
        self.assertLessEqual({"set_read_aloud", "set_notify", "set_theme"}, set(REQUEST_PATHS))
        self.assertEqual({w: text.fixed_phrase(w) for w in ("关掉朗读", "好，把朗读打开", "开个新对话", "把文件改回去")},
                         {"关掉朗读": "read_aloud_off", "好，把朗读打开": "read_aloud_on", "开个新对话": "new_chat", "把文件改回去": "rollback_files"})
        for w in ("放回原处", "好，放回原处吧", "把文件放回去", "帮我把文件都放回原处", "文件放回原处。", "把文件名改回去", "撤销整理文件"):
            self.assertEqual(text.fixed_phrase(w), "put_back_files", w)
        for w in ("把删掉的文件拿回来", "好，把刚才删的文件拿回来吧", "恢复删除的文件", "撤销删除文件。", "帮我把删掉的文件都拿回来"):
            self.assertEqual(text.fixed_phrase(w), "bring_back_files", w)
        for w in ("把删掉的那一段拿回来", "把删掉的拿回来", "删掉的文件在哪", "把文件删掉"):  # that may be about something else
            self.assertNotEqual(text.fixed_phrase(w), "bring_back_files", w)
        for w in ("把删掉的对话找回来", "好，把刚删的对话找回来吧", "恢复删掉的对话", "帮我把删除的对话恢复一下", "找回刚才删掉的对话。", "撤销删除对话", "对话删错了"):
            self.assertEqual(text.fixed_phrase(w), "restore_chat", w)
        for w in ("恢复对话", "把对话找回来", "删掉的对话在哪", "把对话删掉", "把删掉的那句找回来", "把删掉的对话找回来再总结一下"):
            self.assertNotEqual(text.fixed_phrase(w), "restore_chat", w)
        self.assertIn("restore_chat", switchboard.PHRASES)
        self.assertEqual(tools["deleted_chats"], ["restore"])
        for w in ("改回文件", "把文件改回来吧", "撤销文件改动"):
            self.assertEqual(text.fixed_phrase(w), "rollback_files", w)
        self.assertEqual({w: text.fixed_phrase(w) for w in ("关掉通知", "别弹通知了", "好，打开通知")},
                         {"关掉通知": "notify_off", "别弹通知了": "notify_off", "好，打开通知": "notify_on"})
        self.assertEqual([text.fixed_phrase(w) for w in ("导出这个对话", "帮我把这个对话导出来", "好，把这个对话存成Word。", "导出聊天记录")], ["export_chat"] * 4)
        self.assertIn("export_chat", switchboard.PHRASES)
        for w in ("导出这个表格", "把上周那个对话导出来", "别导出这个对话", "导出对话的功能在哪", "做完了通知我", "不用通知他们", "通知怎么打开",
                  "不要新对话", "新对话里说", "朗读的速度快一点", "别把文件改回去", "要不要关掉朗读", "等它做完再开新对话", "放回去", "别放回原处", "把合同放回原处",
                  "能放回原处吗，如果我后悔了", "先不要把文件放回去", "用完把文件放回去"):
            self.assertIsNone(text.fixed_phrase(w), w)

    def test_how_far_it_is(self):
        self.assertIn("progress", switchboard.PHRASES)
        for w in ("做到哪了", "做到哪一步了？", "好，现在做到哪了", "进度怎么样了", "还要多久", "做完了吗", "在干嘛", "好了吗？", "好了没", "你在干嘛呢", "还需要多久"):
            self.assertEqual(text.fixed_phrase(w), "progress", w)
        for w in ("上次的方案做到哪了", "做完了", "做完了吗，没做完就先停", "进度条改成蓝色", "你在干什么呢这么慢", "好了", "他好了吗"):
            self.assertIsNone(text.fixed_phrase(w), w)

    def test_stop_and_only_the_voice(self):
        self.assertEqual({w: text.fixed_phrase(w) for w in ("停", "停吧", "停一下", "好，先停下来", "暂停", "先不做了", "别念了", "好了，别说了")},
                         {**dict.fromkeys(("停", "停吧", "停一下", "好，先停下来", "暂停", "先不做了"), "stop"), "别念了": "hush", "好了，别说了": "hush"})
        for w in ("停了吗", "停了", "停在第三步", "不停", "别停", "等一下", "停车", "暂停键怎么按", "不要", "别说了那句话", "不用念给他听"):
            self.assertIsNone(text.fixed_phrase(w), w)
        self.assertEqual((text.fixed_phrase("停，回到总机"), text.fixed_phrase("停！撤回上一句")), (None, "rewind_last"))
        self.assertFalse({"stop", "hush"} & set(switchboard.PHRASES), "the window handles them")

    def test_asking_and_taking_an_answer_back(self):
        tools = {t.name: list(t.parameters.get("properties", {})) for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual((tools["ask_user"], tools["forget_allowed"]), (["question", "options", "many"], []))
        self.assertEqual({w: text.fixed_phrase(w) for w in ("以后还是问我", "好，以后每次都问我", "停，收回都允许", "再问一遍")},
                         {"以后还是问我": "forget_allowed", "好，以后每次都问我": "forget_allowed", "停，收回都允许": "forget_allowed", "再问一遍": "ask_again"})
        for w in ("以后都不用问我", "以后都允许", "要不要每次都问我", "以后还是问我妈吧"):
            self.assertIsNone(text.fixed_phrase(w), w)
        self.assertIn("forget_allowed", switchboard.PHRASES)
        self.assertNotIn("ask_again", switchboard.PHRASES, "the window handles it")

    def test_board_status_is_answered_by_the_service(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["board_status"].parameters["properties"]), ["line"])
        self.assertIn("open_board", tools["board_status"].description)  # 先 board_status，没开才 open_board
        self.assertNotIn("board_status", switchboard.FRONTEND_PATHS)


if __name__ == "__main__":
    unittest.main()
