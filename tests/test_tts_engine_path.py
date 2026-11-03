import unittest

from voiceclaude import mcp_server, prompts, switchboard


class TtsEnginePathTests(unittest.TestCase):
    """The reading engine can be switched by voice (the tts-online skill's last step): the window does it."""

    def test_set_tts_engine_is_a_frontend_path_and_a_tool(self):
        self.assertIn("set_tts_engine", switchboard.FRONTEND_PATHS)
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["set_tts_engine"].parameters["properties"]), ["engine"])
        self.assertIn("kokoro", tools["set_tts_engine"].description)
        self.assertIn("set_tts_engine", prompts.PROJECT_PROMPT)

    def test_the_readiness_tools_are_there_and_never_reach_the_window(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["provider_ready"].parameters["properties"]), ["provider"])
        self.assertEqual(list(tools["tts_ready"].parameters["properties"]), ["engine"])
        self.assertFalse({"provider_ready", "tts_ready"} & switchboard.FRONTEND_PATHS)  # the service answers them


if __name__ == "__main__":
    unittest.main()
