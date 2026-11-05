"""Pet packs: names as folder names, what counts as a pack, resolving to the bundled pet when a pack is missing,
the listing, deleting, and the command that makes one. No window."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ["VOICECLAUDE_HOME"] = tempfile.mkdtemp()
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import mcp_server, pet_packs, switchboard  # noqa: E402


def make_pack(name: str, faces=("listening", "speaking")) -> Path:
    d = pet_packs.pack_dir(name)
    (d / "pet").mkdir(parents=True, exist_ok=True)
    (d / "pet.png").write_bytes(b"png")
    (d / "pet" / "clips.json").write_text("{}", "utf-8")
    for f in faces:
        (d / "pet" / f"{f}.png").write_bytes(b"png")
    return d


class PackTests(unittest.TestCase):
    def setUp(self):
        if pet_packs.packs_dir().exists():
            shutil.rmtree(pet_packs.packs_dir())

    def test_names(self):
        for raw, want in {" 若叶 睦 ": "若叶 睦", "默认": "", "default": "", "": "", "a/b": "", "x" * 21: "", ".hidden": ""}.items():
            self.assertEqual(pet_packs.clean_name(raw), want, raw)

    def test_nothing_yet(self):
        self.assertEqual(pet_packs.names(), [])
        self.assertIn("还没有自己的桌宠包", pet_packs.listing(""))
        picture, face_dir, name = pet_packs.resolve("")
        self.assertEqual((picture.name, face_dir.name, name), ("pet.png", "pet", ""))
        self.assertEqual(pet_packs.resolve("没有")[2], "", "a missing pack falls back to the bundled pet")

    def test_packs_on_disk(self):
        make_pack("睦")
        make_pack("爱音", faces=pet_packs.FACES)
        (pet_packs.packs_dir() / "junk").mkdir()  # not a pack
        self.assertEqual(pet_packs.names(), ["爱音", "睦"])
        self.assertEqual(pet_packs.resolve("睦")[2], "睦")
        self.assertEqual(pet_packs.resolve("睦")[0], pet_packs.pack_dir("睦") / "pet.png")
        words = pet_packs.listing("睦")
        self.assertIn("「睦」（2 张脸）（现在）", words)
        self.assertIn("「爱音」", words)
        self.assertNotIn("「爱音」（", words, "a full pack has no face count")
        self.assertIn("自带的默认。", words)
        self.assertIn("自带的默认（现在）", pet_packs.listing(""))

    def test_delete(self):
        make_pack("睦")
        self.assertFalse(pet_packs.delete("没有")[0])
        ok, msg = pet_packs.delete("睦")
        self.assertTrue(ok)
        self.assertEqual(msg, "桌宠包「睦」删掉了。")
        self.assertEqual(pet_packs.names(), [])

    def test_the_command(self):
        cmd = pet_packs.make_command(r"C:\py\python.exe", Path(r"C:\vc\scripts\mascot\make_pet_pack.py"), "睦", image=r"C:\me\girl.png")
        self.assertEqual(cmd, r'"C:\py\python.exe" -X utf8 "C:\vc\scripts\mascot\make_pet_pack.py" --name "睦" --image "C:\me\girl.png"')
        cmd = pet_packs.make_command("py", Path("s.py"), "睦", prompt='a "whale" girl')
        self.assertIn("--prompt \"a 'whale' girl\"", cmd)


class ToolTests(unittest.TestCase):
    def test_the_tools_and_who_answers(self):
        tools = {t.name: t for t in mcp_server.server._tool_manager.list_tools()}
        self.assertEqual(list(tools["pet_pack_create"].parameters["properties"]), ["name", "prompt", "image"])
        for name in ("pet_pack_list", "pet_switch", "pet_pack_delete"):
            self.assertIn(name, tools)
        self.assertIn("pet_switch", switchboard.FRONTEND_PATHS, "the window swaps the pictures")
        self.assertFalse({"pet_pack_list", "pet_pack_create", "pet_pack_delete"} & switchboard.FRONTEND_PATHS)


if __name__ == "__main__":
    unittest.main()
