"""Personas: the file round-trips (unicode names, multi-line styles), create / switch / delete and their words,
the prompt block, and the four tools exist on the service side. No window."""
import os
import tempfile
import unittest

os.environ["VOICECLAUDE_HOME"] = tempfile.mkdtemp()
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import mcp_server, personas, prompts, switchboard  # noqa: E402


class FileTests(unittest.TestCase):
    def setUp(self):
        if personas.file().exists():
            personas.file().unlink()

    def test_empty(self):
        self.assertEqual(personas.load(), {"current": "", "personas": {}})
        self.assertEqual(personas.current(), ("", None))
        self.assertIn("还没有人设", personas.listing())
        self.assertEqual(personas.style_block(), "")

    def test_round_trip(self):
        ok, msg = personas.create("林 小雨", "fish", "a" * 32, 'she says "嗯…" a lot\nand pauses', 0.9)
        self.assertTrue(ok, msg)
        self.assertIn("建好了", msg)
        data = personas.load()
        self.assertEqual(list(data["personas"]), ["林 小雨"])
        p = data["personas"]["林 小雨"]
        self.assertEqual((p["engine"], p["voice"], p["speed"]), ("fish", "a" * 32, 0.9))
        self.assertEqual(p["style"], 'she says "嗯…" a lot and pauses', "whitespace folded, quotes kept")
        self.assertIn('[personas."林 小雨"]', personas.file().read_text("utf-8"))
        ok, msg = personas.create("林 小雨", "kokoro", "3", "", 1.0)
        self.assertIn("改好了", msg)
        self.assertEqual(personas.load()["personas"]["林 小雨"]["engine"], "kokoro")

    def test_refusals(self):
        self.assertFalse(personas.create("", "fish")[0])
        self.assertFalse(personas.create("x" * 21, "fish")[0])
        self.assertIn("只有这几种", personas.create("a", "espeak")[1])
        self.assertIn("语速", personas.create("a", "fish", speed=2.5)[1])
        self.assertIn("数字", personas.create("a", "fish", speed="fast")[1])
        self.assertEqual(personas.load()["personas"], {})

    def test_switch_current_delete(self):
        personas.create("小雨", "fish", "a" * 32, "少言，句子短。", 1.0)
        personas.create("爱音", "fish", "b" * 32, "", 1.2)
        ok, msg, p = personas.switch("小雨")
        self.assertTrue(ok)
        self.assertIn("现在是「小雨」", msg)
        self.assertEqual(p["voice"], "a" * 32)
        self.assertEqual(personas.current()[0], "小雨")
        self.assertIn("「小雨」", personas.style_block())
        self.assertIn("少言，句子短。", personas.style_block())
        self.assertIn("（现在）", personas.listing())
        ok, msg, p = personas.switch("没有的")
        self.assertFalse(ok)
        self.assertIn("没有叫「没有的」的人设", msg)
        self.assertEqual(personas.current()[0], "小雨", "a failed switch changes nothing")
        self.assertEqual(personas.style_words("小雨", personas.load()["personas"]["小雨"]), "从现在起用「小雨」说话，风格：少言，句子短。")
        self.assertEqual(personas.style_words("爱音", personas.load()["personas"]["爱音"]), "")
        ok, msg = personas.delete("小雨")
        self.assertTrue(ok)
        self.assertIn("现在不用人设了", msg)
        self.assertEqual(personas.current(), ("", None))
        self.assertEqual(personas.style_block(), "")
        self.assertFalse(personas.delete("小雨")[0])
        self.assertEqual(personas.names(), ["爱音"])

    def test_a_broken_file_is_empty_not_a_crash(self):
        personas.file().parent.mkdir(parents=True, exist_ok=True)
        personas.file().write_text("current = [oops", "utf-8")
        self.assertEqual(personas.load()["personas"], {})
        personas.file().write_text('current = "ghost"\n[personas."a"]\nengine = "nope"\nspeed = "x"\n', "utf-8")
        data = personas.load()
        self.assertEqual(data["current"], "", "a current that does not exist is dropped")
        self.assertEqual((data["personas"]["a"]["engine"], data["personas"]["a"]["speed"]), ("kokoro", 1.0))


class ToolTests(unittest.TestCase):
    def test_the_four_tools_are_on_the_service_side(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["persona_create"].parameters["properties"]), ["name", "engine", "voice", "style", "speed"])
        for name in ("persona_list", "persona_switch", "persona_delete"):
            self.assertIn(name, tools)
        self.assertFalse({"persona_list", "persona_create", "persona_switch", "persona_delete"} & switchboard.FRONTEND_PATHS)
        self.assertIn("persona_switch", prompts.PROJECT_PROMPT)


if __name__ == "__main__":
    unittest.main()
