import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import config

SAMPLE = """# comment stays
[audio]
# which mic
microphone = ""
silence_seconds = 2.0

[claude]
model = "opus"
"""


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "config.toml"
        self.path.write_text(SAMPLE, "utf-8")

    def parsed(self):
        return tomllib.loads(self.path.read_text("utf-8"))

    def test_replace_existing_value(self):
        config.save("claude", "model", "sonnet", self.path)
        self.assertEqual(self.parsed()["claude"]["model"], "sonnet")
        self.assertIn("# which mic", self.path.read_text("utf-8"))  # comments survive

    def test_add_missing_key_and_section(self):
        config.save("audio", "speaker", "Speakers", self.path)
        config.save("ui", "font_size", 14, self.path)
        d = self.parsed()
        self.assertEqual(d["audio"]["speaker"], "Speakers")
        self.assertEqual(d["audio"]["silence_seconds"], 2.0)
        self.assertEqual(d["ui"]["font_size"], 14)

    def test_permissions_load_and_normalize(self):
        self.path.write_text(SAMPLE + '\n[permissions]\nscreenshot = "allow"\nclick = "nonsense"\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual(cfg.permissions["screenshot"], "allow")
        self.assertEqual(cfg.permissions["click"], "ask")  # bad value -> default
        self.assertEqual(cfg.permissions["other_connectors"], "deny")
        for word, value in [("不用问", "allow"), ("每次问", "ask"), ("禁止", "deny"), ("ALLOW", "allow"), ("随便", None)]:
            self.assertEqual(config.normalize_permission_value(word), value, word)

    def test_defaults_for_missing_sections(self):
        cfg = config.load(self.path)  # SAMPLE has none of these sections
        self.assertEqual((cfg.hold_seconds, cfg.duck_seconds, cfg.cut_seconds), (0.8, 0.3, 1.5))
        self.assertEqual((cfg.daemon_port, cfg.max_lines, cfg.idle_minutes, cfg.start_with), (0, 3, 10, "manager"))
        self.assertEqual((cfg.manager_model, cfg.manager_effort), ("sonnet", "low"))
        self.assertEqual(cfg.permissions["background_job"], "ask")
        self.path.write_text(SAMPLE + '\n[hotkey]\nhold_seconds = 1.2\n[daemon]\nstart_with = "Atlas"\n[manager]\nmodel = "opus"\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual((cfg.hold_seconds, cfg.start_with, cfg.manager_model), (1.2, "Atlas", "opus"))

    def test_end_by_and_the_reading_engine(self):
        cfg = config.load(self.path)  # SAMPLE has neither
        self.assertEqual((cfg.end_by, cfg.silence_seconds), ("pause", 2.0))
        self.assertEqual((cfg.tts_engine, cfg.minimax_voice, cfg.openai_voice), ("kokoro", "", "alloy"))
        self.path.write_text(SAMPLE.replace("silence_seconds = 2.0", 'silence_seconds = 3.5\nend_by = "Phrase"')
                             + '\n[tts]\nengine = "MiniMax"\nminimax_voice = "female-shaonv"\nopenai_voice = "nova"\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual((cfg.end_by, cfg.silence_seconds), ("phrase", 3.5))
        self.assertEqual((cfg.tts_engine, cfg.minimax_voice, cfg.openai_voice), ("minimax", "female-shaonv", "nova"))
        self.path.write_text(SAMPLE + '\n[tts]\nengine = "fish"\nfish_voice = " abc "\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual((cfg.tts_engine, cfg.fish_voice, cfg.fish_model), ("fish", "abc", "s2.1-pro-free"))
        self.path.write_text(SAMPLE + '\n[tts]\nfish_model = " s2.1-pro "\n', "utf-8")
        self.assertEqual(config.load(self.path).fish_model, "s2.1-pro")
        self.assertEqual(config.load(Path(__file__).resolve().parent.parent / "config.example.toml").fish_voice, "")
        self.path.write_text(SAMPLE.replace("silence_seconds = 2.0", 'end_by = "whenever"') + '\n[tts]\nengine = "espeak"\nopenai_voice = ""\n', "utf-8")
        cfg = config.load(self.path)  # unknown values: the defaults, never an engine that does not exist
        self.assertEqual((cfg.end_by, cfg.tts_engine, cfg.openai_voice), ("pause", "kokoro", "alloy"))
        config.save("audio", "end_by", "phrase", self.path)  # how the window keeps a spoken change
        self.assertEqual(config.load(self.path).end_by, "phrase")

    def test_the_desktop_beat(self):
        self.assertEqual(config.load(self.path).desktop_beat_seconds, 0.0)
        self.assertEqual(config.load(self.path).desktop_backend, "ok-use")
        for value, want in (("0", 0.0), ("1.2", 1.2), ("-1", 0.0), ("10", 3.0)):
            self.path.write_text(SAMPLE + f"\n[desktop]\nbeat_seconds = {value}\n", "utf-8")
            self.assertEqual(config.load(self.path).desktop_beat_seconds, want, value)

    def test_the_shipped_example_has_the_new_settings(self):
        cfg = config.load(Path(__file__).resolve().parent.parent / "config.example.toml")
        self.assertEqual((cfg.end_by, cfg.tts_engine, cfg.minimax_voice, cfg.openai_voice), ("pause", "kokoro", "", "alloy"))
        self.assertEqual(cfg.desktop_beat_seconds, 0.0)
        self.assertEqual(cfg.desktop_backend, "ok-use")
        self.assertEqual(cfg.standby_on_quit, "ask")

    def test_what_quitting_does_with_the_standby(self):
        self.assertEqual(config.load(self.path).standby_on_quit, "ask")  # SAMPLE has no [ui] key for it
        for value, want in (("keep", "keep"), (" STOP ", "stop"), ("ask", "ask"), ("sometimes", "ask"), ("", "ask")):
            self.path.write_text(SAMPLE + f'\n[ui]\nstandby_on_quit = "{value}"\n', "utf-8")
            self.assertEqual(config.load(self.path).standby_on_quit, want, value)
        config.save("ui", "standby_on_quit", "keep", self.path)  # how the window keeps "always keep, don't ask"
        self.assertEqual(config.load(self.path).standby_on_quit, "keep")

    def test_update_section(self):
        cfg = config.load(self.path)  # SAMPLE has no [update]: the two relays, no mirror
        self.assertEqual((cfg.update_proxy, cfg.update_mirror), (["https://gh-proxy.com/", "https://ghproxy.net/"], ""))
        self.path.write_text(SAMPLE + '\n[update]\nproxy = "https://my.relay/"\nmirror = "/someone/voice-claude/"\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual((cfg.update_proxy, cfg.update_mirror), (["https://my.relay/"], "someone/voice-claude"))
        self.path.write_text(SAMPLE + '\n[update]\nproxy = []\n', "utf-8")
        self.assertEqual(config.load(self.path).update_proxy, [], "an empty list: GitHub only")
        self.assertEqual(config.load(Path(__file__).resolve().parent.parent / "config.example.toml").update_mirror, "")

    def test_wake_section(self):
        cfg = config.load(self.path)
        self.assertEqual((cfg.wake_keyword, cfg.wake_threshold, cfg.wake_idle_minutes), ("hi chat", 0.15, 5.0))
        self.path.write_text(SAMPLE + '\n[wake]\nkeyword = "你好助手"\nthreshold = 0.3\nidle_minutes = 2\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual((cfg.wake_keyword, cfg.wake_threshold, cfg.wake_idle_minutes), ("你好助手", 0.3, 2.0))
        self.path.write_text(SAMPLE + '\n[wake]\nkeyword = " "\n', "utf-8")
        self.assertEqual(config.load(self.path).wake_keyword, "hi chat")  # an empty word: the default
        example = config.load(config.ROOT / "config.example.toml")  # the example's values are the defaults
        self.assertEqual((example.wake_keyword, example.wake_threshold, example.wake_idle_minutes), ("hi chat", 0.15, 5.0))
        self.assertEqual(example.permissions["send_to_session"], "ask")
        self.assertEqual((example.permissions["update"], config.DEFAULT_PERMISSIONS["update"]), ("ask", "ask"))
        self.assertIn("update", config.PERMISSION_LABELS)

    def test_providers_section(self):
        from voiceclaude import access
        cfg = config.load(self.path)
        self.assertEqual((cfg.provider, cfg.providers), ("claude", {}))
        self.assertEqual(cfg.permissions["switch_provider"], "ask")
        self.assertEqual((cfg.permissions["codex_shell"], cfg.permissions["codex_edit"]), ("ask", "ask"))
        self.assertFalse(cfg.transparent)
        self.path.write_text(SAMPLE + '\n[permissions]\ntransparent = true\nscreenshot = "allow"\n', "utf-8")
        cfg = config.load(self.path)
        self.assertTrue(cfg.transparent)
        self.assertEqual(cfg.permissions["screenshot"], "allow")
        self.assertNotIn("transparent", cfg.permissions)
        config.save("permissions", "transparent", False, self.path)
        self.assertFalse(config.load(self.path).transparent)
        self.path.write_text(SAMPLE + '\n[providers]\ndefault = "DeepSeek"\n[providers.deepseek]\nmodel = "deepseek-v4-pro"\nthinking = false\n', "utf-8")
        cfg = config.load(self.path)
        self.assertEqual(cfg.provider, "deepseek")
        p = access.provider_for("deepseek", cfg)
        self.assertEqual((p.model, p.thinking), ("deepseek-v4-pro", False))
        config.save("providers", "default", "claude", self.path)
        self.assertEqual(config.load(self.path).provider, "claude")

    def test_first_run_copies_the_repo_config_to_the_user_dir(self):
        from unittest import mock
        from voiceclaude import paths
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / "repo" / "config.toml"
        repo.parent.mkdir()
        repo.write_text('[claude]\nmodel = "sonnet"\n', "utf-8")
        with mock.patch.object(paths, "CONFIG_FILE", tmp / "home" / "config.toml"), \
                mock.patch.object(paths, "REPO_CONFIG", repo), mock.patch.object(paths, "EXAMPLE_CONFIG", tmp / "none.toml"):
            self.assertEqual(config.load().model, "sonnet")  # copied from the config.toml next to the program
            self.assertTrue((tmp / "home" / "config.toml").exists())
            config.save("claude", "model", "opus")  # writes the user copy, not the repo
            self.assertEqual(config.load().model, "opus")
            self.assertIn('model = "sonnet"', repo.read_text("utf-8"))

    def test_quotes_in_value(self):
        config.save("audio", "microphone", 'Mic "A" \\ B', self.path)
        self.assertEqual(self.parsed()["audio"]["microphone"], 'Mic "A" \\ B')


class ModelPathTests(unittest.TestCase):
    """espeak-ng ends the process when it cannot read the path it is given, and it reads it in the ANSI code page."""

    def setUp(self):
        self.addCleanup(os.chdir, os.getcwd())

    def test_a_plain_path_is_given_whole(self):
        here = os.getcwd()
        with mock.patch.object(config, "ROOT", Path(r"D:\voice-claude")):
            self.assertEqual(config.model_path(Path(r"D:\voice-claude\models\x.onnx")), r"D:\voice-claude\models\x.onnx")
        self.assertEqual(os.getcwd(), here)

    def test_a_folder_with_chinese_characters_is_read_from_the_program_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "用户 张三" / "voice-claude"
            data = root / "models" / "kokoro" / "espeak-ng-data"
            data.mkdir(parents=True)
            with mock.patch.object(config, "ROOT", root):
                p = config.model_path(data)
            self.assertTrue(p.isascii(), p)
            self.assertTrue(os.path.isdir(p), p)
            self.assertTrue(os.path.samefile(p, data))
            os.chdir(Path(tmp).anchor)


if __name__ == "__main__":
    unittest.main()
