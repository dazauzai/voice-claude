"""The bundled skill set: every skill shipped is in order (a skill out of step with its own format fails here, not
in front of a user), the checker names each problem by folder, and the listing reads name and description."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("VOICECLAUDE_HOME", tempfile.mkdtemp())
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import skills  # noqa: E402

GOOD = "---\nname: demo\ndescription: 试一试\n---\n## 摊牌\nx\n## 选择\ny\n## 验证\nz\n"


class SkillsCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_bundled_skills_are_all_valid(self):
        self.assertEqual(skills.check(), [])
        self.assertIn("tts-online", [n for n, _, _ in skills.listing()])
        self.assertTrue((skills.SKILLS_ROOT / ".claude-plugin" / "plugin.json").is_file())

    def test_check_reports_each_problem_by_folder(self):
        (self.root / "ok").mkdir()
        (self.root / "ok" / "SKILL.md").write_text(GOOD.replace("name: demo", "name: ok"), "utf-8")
        (self.root / "no-file").mkdir()
        (self.root / "no-desc").mkdir()
        (self.root / "no-desc" / "SKILL.md").write_text("---\nname: no-desc\n---\n## 摊牌\n## 选择\n## 验证\n", "utf-8")
        (self.root / "no-heading").mkdir()
        (self.root / "no-heading" / "SKILL.md").write_text("---\nname: no-heading\ndescription: d\n---\n## 摊牌\n", "utf-8")
        (self.root / "wrong-name").mkdir()
        (self.root / "wrong-name" / "SKILL.md").write_text(GOOD, "utf-8")  # name: demo, not the folder's
        problems = skills.check(self.root)
        self.assertEqual(sorted({p.split(":")[0] for p in problems}), ["no-desc", "no-file", "no-heading", "wrong-name"])
        self.assertTrue(any("选择" in p and "验证" in p for p in problems if p.startswith("no-heading")))
        self.assertEqual([n for n, _, _ in skills.listing(self.root)], ["ok"])

    def test_listing_reads_name_and_description(self):
        (self.root / "demo").mkdir()
        (self.root / "demo" / "SKILL.md").write_text(GOOD, "utf-8")
        self.assertEqual(skills.listing(self.root), [("demo", "试一试", self.root / "demo" / "SKILL.md")])

    def test_missing_root_is_one_problem_and_an_empty_listing(self):
        gone = self.root / "none"
        self.assertEqual(len(skills.check(gone)), 1)
        self.assertEqual(skills.listing(gone), [])
        self.assertEqual(skills.codex_listing_text(gone), "")


class IntroTests(unittest.TestCase):
    def test_intro_is_there_and_names_the_skills(self):
        text = skills.intro()
        self.assertTrue(text)
        self.assertIn("tts-online", text)

    def test_intro_missing_file_is_empty_and_safe(self):
        with mock.patch.object(skills, "INTRO_FILE", Path(tempfile.mkdtemp()) / "none.md"):
            self.assertEqual(skills.intro(), "")

    def test_codex_listing_has_paths(self):
        out = skills.codex_listing_text()
        self.assertIn(str(skills.SKILLS_DIR), out)
        self.assertIn("tts-online", out)


if __name__ == "__main__":
    unittest.main()
