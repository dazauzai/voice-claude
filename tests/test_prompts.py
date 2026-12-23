import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import paths, prompts, skills


class PromptTests(unittest.TestCase):
    def test_manager_prompt_override_lives_in_the_voice_claude_home(self):
        tmp = Path(tempfile.mkdtemp())
        f = tmp / "manager-prompt.md"
        self.assertEqual(paths.MANAGER_PROMPT_FILE.name, "manager-prompt.md")
        self.assertEqual(paths.MANAGER_PROMPT_FILE.parent, paths.HOME_DIR)  # not inside the repo
        with mock.patch.object(paths, "MANAGER_PROMPT_FILE", f):
            self.assertTrue(prompts.manager_prompt("- Atlas").startswith(prompts.MANAGER_PROMPT_DEFAULT))
            f.write_text("  我自己的总机提示  \n", "utf-8")
            self.assertEqual(prompts.manager_prompt("- Atlas"), "我自己的总机提示" + prompts.MANAGER_INTRO_RULE + "\n\n项目清单：\n- Atlas")
            f.write_text("   \n", "utf-8")  # an empty file keeps the built-in prompt
            self.assertTrue(prompts.manager_prompt("").startswith(prompts.MANAGER_PROMPT_DEFAULT))

    def test_every_line_prompt_carries_the_intro(self):
        """The bundled skills' intro (skills/README.md) is in every line's prompt: project, scratch and manager."""
        self.assertTrue(skills.intro())
        for p in (prompts.PROJECT_PROMPT, prompts.SCRATCH_PROMPT):
            self.assertIn(skills.intro(), p)
            self.assertNotIn("转到杂项线", p)
        m = prompts.manager_prompt("- A")
        self.assertIn(skills.intro(), m)
        self.assertIn("转到杂项线", m)  # the manager only puts the user through: a skill is done on the scratch line
        self.assertTrue(m.endswith("项目清单：\n- A"))

    def test_on_the_page_tables_stay_in_the_answer(self):
        page = prompts.for_page(prompts.PROJECT_PROMPT)
        self.assertIn(prompts.PAGE_RULES, page)
        self.assertIn(prompts.BOARD_WHEN_PAGE, page)
        self.assertNotIn(prompts.VOICE_RULES, page)
        self.assertNotIn(prompts.BOARD_WHEN, page)

    def test_manager_custom_prompt_still_gets_intro(self):
        """The user's own manager prompt is about the manager; the intro is about the tool: it is still added."""
        f = Path(tempfile.mkdtemp()) / "manager-prompt.md"
        f.write_text("我自己的总机提示\n", "utf-8")
        with mock.patch.object(paths, "MANAGER_PROMPT_FILE", f):
            out = prompts.manager_prompt("- Atlas")
        self.assertTrue(out.startswith("我自己的总机提示"))
        self.assertIn(skills.intro(), out)
        self.assertTrue(out.endswith("项目清单：\n- Atlas"))

    def test_for_codex_lists_skills_with_paths(self):
        """Codex has no skill mechanism: its lines are told where each skill's file is, to read it themselves."""
        for p in (prompts.PROJECT_PROMPT, prompts.SCRATCH_PROMPT):
            out = prompts.for_codex(p)
            self.assertIn(str(skills.SKILLS_DIR), out)
            self.assertIn(str(skills.SKILLS_DIR / "tts-online" / "SKILL.md"), out)
            self.assertIn(skills.intro(), out)
            self.assertNotIn(prompts.RELAY_RULE, out)
            self.assertEqual(prompts.for_codex(out), out)  # applied twice, still one listing
        self.assertNotIn(str(skills.SKILLS_DIR), prompts.PROJECT_PROMPT)  # a Claude line has the Skill tool instead

    def test_the_native_engine_leaves_the_asking_to_the_program(self):
        """Every tool it has goes through the gate: a model that asks first makes it two questions for one thing."""
        for p in (prompts.PROJECT_PROMPT, prompts.SCRATCH_PROMPT, prompts.for_page(prompts.PROJECT_PROMPT)):
            out = prompts.for_native(p)
            self.assertIn("\n" + prompts.GATE_ASKS + "\n6. ", out)
            self.assertNotIn("并等用户同意", out)
            self.assertEqual(out.count("\n5. "), 1)
            self.assertEqual(prompts.for_native(out), out)
        self.assertIn("并等用户同意", prompts.for_codex(prompts.PROJECT_PROMPT))  # its own shell does not come through the gate

    def test_intro_missing_file_is_empty_and_safe(self):
        """No skills/README.md (deleted, unreadable): "" and a warning, and no rule with nothing in it."""
        with mock.patch.object(skills, "INTRO_FILE", Path(tempfile.mkdtemp()) / "none.md"), \
                self.assertLogs("voiceclaude.skills", "WARNING"):
            self.assertEqual(skills.intro(), "")
        self.assertEqual((prompts.intro_rule(""), prompts.intro_rule("", manager=True)), ("", ""))
        self.assertEqual(prompts.codex_skills_rule(""), "")
        bad = Path(tempfile.mkdtemp()) / "README.md"
        bad.write_bytes(b"\xff\xfe\x00broken")
        with mock.patch.object(skills, "INTRO_FILE", bad), self.assertLogs("voiceclaude.skills", "WARNING"):
            self.assertEqual(skills.intro(), "")
