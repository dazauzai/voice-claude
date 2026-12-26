"""An online voice (DeepSeek, MiniMax, OpenAI, Fish Audio) reads when it answers; Kokoro reads any sentence it fails on, and the window
hears about the failure once, not once per sentence. No network, no model, no sound device."""
import http.client
import io
import json
import os
import tempfile
from pathlib import Path
import types
import unittest
import urllib.error
from unittest import mock

import numpy as np

os.environ.setdefault("VOICECLAUDE_HOME", tempfile.mkdtemp())
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import config, lazy, tts  # noqa: E402


def pcm16(values):
    return np.asarray(values, dtype="<i2").tobytes()


class MiniMaxTests(unittest.TestCase):
    def test_needs_key_and_group(self):
        with self.assertRaises(ValueError):
            tts.MiniMax("", "123")
        with self.assertRaises(ValueError):
            tts.MiniMax("k" * 30, "")

    def test_audio_comes_back_as_hex_pcm(self):
        sent = {}

        def post(url, headers, body):
            sent.update(url=url, headers=headers, body=body)
            return json.dumps({"base_resp": {"status_code": 0}, "data": {"audio": pcm16([0, 16384, -32768]).hex()}}).encode()

        e = tts.MiniMax("k" * 30, "987", "female-x")
        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            out = e.synth("你好", 1.2)
        np.testing.assert_allclose(out, [0.0, 0.5, -1.0])
        self.assertIn("GroupId=987", sent["url"])
        self.assertEqual(sent["body"]["voice_setting"], {"voice_id": "female-x", "speed": 1.2})
        self.assertEqual(sent["body"]["audio_setting"]["format"], "pcm")

    def test_a_refusal_is_an_error_with_its_words(self):
        def post(url, headers, body):
            return json.dumps({"base_resp": {"status_code": 1004, "status_msg": "insufficient balance"}}).encode()

        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            with self.assertRaisesRegex(RuntimeError, "1004.*insufficient balance"):
                tts.MiniMax("k" * 30, "1").synth("你好", 1.0)


class DeepSeekTests(unittest.TestCase):
    def test_what_is_sent_and_what_comes_back(self):
        sent = []
        with mock.patch.object(tts.Online, "_post", staticmethod(lambda *a: (sent.append(a), pcm16([0, 16384, -32768]))[1])):
            np.testing.assert_allclose(tts.DeepSeek("sk-x", "tide").synth("你好", 1.0), [0.0, 0.5, -1.0])
            self.assertEqual(len(tts.DeepSeek("sk-x").synth("……！", 1.0)), 0)  # nothing to read: not asked
        self.assertEqual(sent, [("https://api.deepseek.com/v1/tools/tts", {"Authorization": "Bearer sk-x"},
                                 {"text": "你好", "voice_id": "tide", "format": "pcm", "filter_markdown": False})])

    def test_cut_off_in_the_middle_is_a_failure(self):
        """Half a sentence is not played as if it were all of it."""
        class Cut:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): raise http.client.IncompleteRead(b"ab", 100)
        with mock.patch.object(tts.testing, "under_test_runner", lambda: False), \
                mock.patch.object(tts.access, "opener", lambda: mock.Mock(open=lambda *a, **k: Cut())):
            with self.assertRaisesRegex(RuntimeError, "连不上"):
                tts.DeepSeek("sk-x").synth("你好", 1.0)

    def test_a_refusal_in_its_own_words(self):
        for body, words in (('{"error":{"message":"Invalid voice_id \'x\' (request_id: 1)","type":"invalid_request_error"}}', "HTTP 400: Invalid voice_id 'x' (request_id: 1)"),
                            ('{"status":400,"message":"\\u4e0d\\u884c"}', "HTTP 400: 不行"), ("<html>Bad gateway</html>", "HTTP 400: <html>Bad gateway</html>")):
            def refuse(req, timeout, body=body):
                raise urllib.error.HTTPError(req.full_url, 400, "x", {}, io.BytesIO(body.encode()))
            with mock.patch.object(tts.testing, "under_test_runner", lambda: False), \
                    mock.patch.object(tts.access, "opener", lambda: mock.Mock(open=refuse)):
                with self.assertRaises(RuntimeError) as c:
                    tts.DeepSeek("sk-x").synth("你好", 1.0)
            self.assertEqual(str(c.exception), words)

    def test_only_with_a_key_of_its_own_site(self):
        c = config.Config(tts_engine="deepseek", deepseek_voice="tide")
        with mock.patch("voiceclaude.access.provider_key", lambda pid, path=None: "sk-test" if pid == "deepseek" else ""):
            e = tts.online_engine(c)
            self.assertEqual((type(e), e.key, e.voice, e.provider), (tts.DeepSeek, "sk-test", "tide", "deepseek"))
            c.providers = {"deepseek": {"base_url": "https://relay.example.com/v1"}}
            with self.assertRaisesRegex(ValueError, "官网的 key"):  # a relay's key goes to nobody else
                tts.online_engine(c)
        with mock.patch("voiceclaude.access.provider_key", lambda pid, path=None: ""):
            with self.assertRaisesRegex(ValueError, "没填 key"):
                tts.online_engine(config.Config(), "deepseek")

    def test_voices_by_name(self):
        self.assertEqual([tts.resolve_online_voice("deepseek", n, "stella") for n in ("男声", "海星", "Tide", "小山")], ["tide", "stella", "tide", None])

    def test_another_pace_with_the_same_pitch(self):
        """WSOLA: 100 Hz stays 100 Hz, and no click where the pieces meet."""
        t = np.arange(24000, dtype=np.float32) / 24000
        x = (np.sin(2 * np.pi * 100 * t) * 0.5).astype(np.float32)
        for speed in (0.6, 0.9, 1.3, 1.6):
            y = tts.at_speed(x, speed)
            self.assertAlmostEqual(len(y) / 24000, 1 / speed, delta=0.04)
            middle = y[2400:-2400]
            up = np.flatnonzero((middle[:-1] < 0) & (middle[1:] >= 0))
            np.testing.assert_allclose(np.diff(up), 240, atol=4)
            self.assertLess(np.abs(np.diff(middle)).max(), 0.02)
            self.assertAlmostEqual(np.abs(middle).max(), 0.5, delta=0.03)
        self.assertIs(tts.at_speed(x, 1.0), x)
        self.assertEqual(len(tts.at_speed(x[:500], 1.5)), 500)  # too short to be cut into pieces
        self.assertEqual(len(tts.at_speed(x[:0], 1.5)), 0)


class FishAudioTests(unittest.TestCase):
    def test_needs_a_key_not_a_voice(self):
        with self.assertRaises(ValueError):
            tts.FishAudio("")
        self.assertEqual(tts.FishAudio("k" * 30).voice, "", "no reference_id: its default voice")

    def test_raw_pcm_with_the_reference_id(self):
        sent = {}

        def post(url, headers, body):
            sent.update(url=url, headers=headers, body=body)
            return pcm16([0, 16384, -32768])

        e = tts.FishAudio("k" * 30, "a" * 32)
        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            out = e.synth("你好", 1.3)
        np.testing.assert_allclose(out, [0.0, 0.5, -1.0])
        self.assertEqual(sent["url"], "https://api.fish.audio/v1/tts")
        self.assertEqual(sent["headers"]["model"], "s2.1-pro-free", "the free model unless configured")
        self.assertEqual(sent["headers"]["Authorization"], "Bearer " + "k" * 30)
        self.assertEqual((sent["body"]["reference_id"], sent["body"]["format"], sent["body"]["sample_rate"]), ("a" * 32, "pcm", 24000))
        self.assertEqual(sent["body"]["prosody"], {"speed": 1.3})
        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            tts.FishAudio("k" * 30).synth("你好", 1.0)
        self.assertNotIn("reference_id", sent["body"])

    def test_no_credit_on_a_paid_model_drops_to_the_free_one_and_says_so(self):
        models = []

        def post(url, headers, body):
            models.append(headers["model"])
            if headers["model"] != "s2.1-pro-free":
                raise RuntimeError("HTTP 402: Insufficient API credit for this model. ... model: s2.1-pro-free")
            return pcm16([1])

        e = tts.FishAudio("k" * 30, model="s2.1-pro")
        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            self.assertEqual(len(e.synth("你好", 1.0)), 1)
            self.assertEqual(e.note, "Fish Audio 没有 API 额度，先用免费模型。")
            e.note = ""
            e.synth("再来", 1.0)
        self.assertEqual(models, ["s2.1-pro", "s2.1-pro-free", "s2.1-pro-free"], "once dropped, stays on the free model")
        self.assertEqual(e.note, "", "said once")

    def test_no_credit_on_the_free_model_is_a_plain_failure(self):
        def post(url, headers, body):
            raise RuntimeError("HTTP 402: no credit")

        with mock.patch.object(tts.Online, "_post", staticmethod(post)):
            with self.assertRaisesRegex(RuntimeError, "402"):
                tts.FishAudio("k" * 30).synth("你好", 1.0)

    def test_search_reads_the_library(self):
        asked = {}

        def get(url, headers):
            asked.update(url=url, headers=headers)
            return json.dumps({"total": 2, "items": [
                {"_id": "b" * 32, "title": "凯露", "author": {"nickname": "someone"}, "languages": ["zh", "ja"], "task_count": 1200},
                {"_id": "c" * 32, "title": "凯露（日文）", "author": {}, "languages": ["ja"], "task_count": 3},
                {"title": "no id"}]}).encode()

        with mock.patch.object(tts.Online, "_get", staticmethod(get)):
            found = tts.FishAudio.search("凯露", "k" * 30)
        self.assertEqual([f["id"] for f in found], ["b" * 32, "c" * 32])
        self.assertEqual(found[0], {"id": "b" * 32, "title": "凯露", "author": "someone", "languages": ["zh", "ja"], "uses": 1200})
        self.assertIn("title=%E5%87%AF%E9%9C%B2", asked["url"])
        self.assertIn("sort_by=task_count", asked["url"])
        self.assertEqual(asked["headers"], {"Authorization": "Bearer " + "k" * 30})

    def test_the_id_shape_and_the_recent_voices(self):
        self.assertTrue(tts.FISH_ID.match("0123456789abcdef0123456789abcdef"))
        self.assertFalse(tts.FISH_ID.match("凯露"))
        self.assertFalse(tts.FISH_ID.match("0123456789ABCDEF0123456789abcdef"))
        with mock.patch.object(tts, "fish_recent_file", lambda: Path(tempfile.mkdtemp()) / "fish_voices.json"):
            pass
        d = Path(tempfile.mkdtemp())
        with mock.patch.object(tts, "fish_recent_file", lambda: d / "fish_voices.json"):
            self.assertEqual(tts.fish_recent(), [])
            self.assertIn("还没用过别的", tts.fish_menu())
            tts.fish_recent_add("a" * 32, "凯露")
            tts.fish_recent_add("b" * 32, "小鸟游六花")
            tts.fish_recent_add("a" * 32, "凯露")
            self.assertEqual([v["title"] for v in tts.fish_recent()], ["凯露", "小鸟游六花"], "newest first, no repeats")
            self.assertEqual(tts.fish_title("b" * 32), "小鸟游六花")
            self.assertIn("凯露（" + "a" * 32 + "）", tts.fish_menu())

    def test_engine_from_config(self):
        c = config.Config()
        c.fish_voice = "a" * 32
        c.fish_model = "s2.1-pro"
        with mock.patch("voiceclaude.access.fish_key", lambda path=None: "k" * 30):
            e = tts.online_engine(c, "fish")
        self.assertIsInstance(e, tts.FishAudio)
        self.assertEqual((e.voice, e.model), ("a" * 32, "s2.1-pro"))
        with mock.patch("voiceclaude.access.fish_key", lambda path=None: ""):
            with self.assertRaisesRegex(ValueError, "Fish Audio"):
                tts.online_engine(c, "fish")


class OpenAITests(unittest.TestCase):
    def test_raw_pcm(self):
        with mock.patch.object(tts.Online, "_post", staticmethod(lambda url, headers, body: pcm16([32767]))):
            np.testing.assert_allclose(tts.OpenAI("sk-x", "nova").synth("hi", 1.0), [32767 / 32768])


class EngineChoiceTests(unittest.TestCase):
    def test_kokoro_is_none(self):
        self.assertIsNone(tts.online_engine(config.Config()))

    def test_missing_key_is_said_not_crashed(self):
        c = config.Config()
        c.tts_engine = "minimax"
        with mock.patch("voiceclaude.access.minimax_key", lambda path=None: ("", "")):
            with self.assertRaisesRegex(ValueError, "MiniMax"):
                tts.online_engine(c)
        c.tts_engine = "openai"
        with mock.patch("voiceclaude.access.provider_key", lambda pid, path=None: ""):
            with self.assertRaisesRegex(ValueError, "OpenAI"):
                tts.online_engine(c)


class OnlineVoiceTests(unittest.TestCase):
    def test_id_description_and_sex(self):
        self.assertEqual(tts.resolve_online_voice("openai", "Nova"), "nova")
        self.assertEqual(tts.resolve_online_voice("openai", "低沉"), "echo")
        self.assertEqual(tts.resolve_online_voice("openai", "换个女声", current="alloy"), "nova")
        self.assertEqual(tts.resolve_online_voice("openai", "男声"), "ballad")
        self.assertEqual(tts.resolve_online_voice("minimax", "女声"), "female-shaonv")
        self.assertEqual(tts.resolve_online_voice("minimax", "御姐"), "female-yujie")

    def test_unknown(self):
        self.assertIsNone(tts.resolve_online_voice("openai", "小山"))
        self.assertIsNone(tts.resolve_online_voice("openai", ""))
        self.assertIsNone(tts.resolve_online_voice("kokoro", "nova"))

    def test_a_cloned_minimax_id_passes_through(self):
        self.assertEqual(tts.resolve_online_voice("minimax", "my-clone-01"), "my-clone-01")
        self.assertIsNone(tts.resolve_online_voice("minimax", "随便一个"))

    def test_menu_names_every_voice(self):
        m = tts.online_voice_menu("openai")
        for vid, _, _ in tts.ONLINE_VOICES["openai"]:
            self.assertIn(vid, m)
        self.assertEqual(tts.online_voice_menu("kokoro"), "")


class ReasonTests(unittest.TestCase):
    def test_plain_words(self):
        for err, words in {"MiniMax 1008: insufficient balance": "余额不足", "HTTP 402: no credit": "余额不足",
                           "HTTP 401: invalid_api_key": "key 无效", "MiniMax 1004: invalid token": "key 无效",
                           "连不上：timed out": "连不上", "HTTP 429: Too Many Requests": "请求太频繁", "HTTP 503: busy": "太忙",
                           'HTTP 400: {"error":{"message":"Content Exists Risk (request_id: 63f40129-1008-1004-402a)"}}': "不肯念这一段",
                           "HTTP 500: server   melted\n badly": "HTTP 500: server melted badly"}.items():
            self.assertEqual(tts.plain_reason(err), words, err)


class ProbeTests(unittest.TestCase):
    def test_sound_back_is_fine(self):
        e = types.SimpleNamespace(synth=lambda text, speed: np.zeros(5, np.float32), PROBE="好。")
        self.assertEqual(tts.Online.probe(e, 1.0), "")

    def test_a_failure_is_its_reason(self):
        def fail(text, speed):
            raise RuntimeError("MiniMax 1008: insufficient balance")
        e = types.SimpleNamespace(synth=fail, PROBE="好。")
        self.assertEqual(tts.Online.probe(e, 1.0), "余额不足")

    def test_silence_is_not_fine(self):
        e = types.SimpleNamespace(synth=lambda text, speed: np.zeros(0, np.float32), PROBE="好。")
        self.assertEqual(tts.Online.probe(e, 1.0), "没有返回声音")

    def test_engine_by_name(self):
        """online_engine can build an engine other than the configured one: the probe runs before switching."""
        c = config.Config()
        with mock.patch("voiceclaude.access.provider_key", lambda pid, path=None: "sk-test"):
            self.assertIsInstance(tts.online_engine(c, "openai"), tts.OpenAI)
            self.assertIsNone(tts.online_engine(c))


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.kokoro_calls = []

        def generate(text, sid=0, speed=1.0):
            self.kokoro_calls.append(text)
            return types.SimpleNamespace(samples=np.ones(10, np.float32))

        p = mock.patch.object(tts, "load_tts", lambda: types.SimpleNamespace(generate=generate))
        p.start()
        self.addCleanup(p.stop)
        self.problems = []
        self.speaker = tts.Speaker.__new__(tts.Speaker)
        s = self.speaker
        s.kokoro, s._no_kokoro, s.voice, s.speed = lazy.Model("Kokoro", tts.load_tts), False, 0, 1.0
        s.on_problem, s._problem_told = self.problems.append, False
        self.read = []
        s.on_read = lambda online, text: self.read.append(text)
        s._kokoro_until_idle, s.pending, s.lock, s.on_idle = False, 0, __import__("threading").Lock(), lambda: None
        s.q, s._held = __import__("queue").Queue(), None
        self.sleeps = []
        s._sleep = self.sleeps.append

    def test_online_reads_when_it_answers(self):
        online = types.SimpleNamespace(name="MiniMax", synth=lambda text, speed: np.zeros(3, np.float32))
        self.speaker.online = online
        self.assertEqual(len(self.speaker._synth("一句")), 3)
        self.assertEqual(self.kokoro_calls, [])
        self.assertEqual(self.problems, [])

    def test_kokoro_reads_what_online_fails_on_and_the_window_hears_once(self):
        def fail(text, speed):
            raise RuntimeError("HTTP 402: no credit")

        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=fail)
        for t in ("一", "二", "三"):
            self.assertEqual(len(self.speaker._synth(t)), 10)
        self.assertEqual((self.kokoro_calls, self.read), (["一", "二", "三"], []))
        self.assertEqual(len(self.problems), 1)
        self.assertEqual(self.problems[0], "MiniMax 余额不足，先用本机声音。")
        # next turn (the queue drained), back again: told once more, then quiet
        self.speaker.pending = 1
        self.speaker._done([None])
        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=lambda text, speed: np.zeros(3, np.float32))
        self.speaker._synth("四")
        self.speaker._synth("五")
        self.assertEqual(len(self.problems), 2)

    def test_rate_limited_is_tried_again_not_fallen_back(self):
        calls = []

        def flaky(text, speed):
            calls.append(text)
            if len(calls) < 3:
                raise RuntimeError("MiniMax 1002: rate limit exceeded (RPM)")
            return np.zeros(3, np.float32)

        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=flaky)
        self.assertEqual(len(self.speaker._synth("一句")), 3)
        self.assertEqual((len(calls), self.sleeps, self.read), (3, [0.5, 1.0], ["一句"]))
        self.assertEqual(self.kokoro_calls, [])
        self.assertEqual(self.problems, [])

    def test_still_rate_limited_after_the_backoff_falls_back(self):
        def limited(text, speed):
            raise RuntimeError("HTTP 429: Too Many Requests")

        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=limited)
        self.assertEqual(len(self.speaker._synth("一句")), 10)
        self.assertEqual(self.sleeps, [0.5, 1.0, 2.0])
        self.assertEqual(self.problems, ["MiniMax 请求太频繁，先用本机声音。"])

    def test_one_voice_per_turn(self):
        """After one failure, Kokoro reads the rest of the turn even though the engine works again; the next turn
        (the queue drained) tries the engine again."""
        calls = []

        def once(text, speed):
            calls.append(text)
            if len(calls) == 1:
                raise RuntimeError("HTTP 402: no credit")
            return np.zeros(3, np.float32)

        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=once)
        self.speaker.pending = 3
        self.assertEqual(len(self.speaker._synth("一")), 10)
        self.assertEqual(len(self.speaker._synth("二")), 10, "same turn: Kokoro, not asked again")
        self.assertEqual(len(calls), 1)
        for _ in range(3):
            self.speaker._done([None])
        self.assertEqual(len(self.speaker._synth("三")), 3, "next turn: the engine again")
        self.assertEqual(self.problems, ["MiniMax 余额不足，先用本机声音。", "MiniMax 又能用了。"])

    def test_short_sentences_go_as_one_request(self):
        self.speaker.online = types.SimpleNamespace(name="MiniMax", synth=lambda text, speed: np.zeros(3, np.float32))
        for s in ("二。", "三。", "四" * 120, "五。"):
            self.speaker.q.put((0, s, None, s[:1]))
        self.speaker.pending = 5
        self.assertEqual(self.speaker._batch(0, "一。", "一"), ("一。二。三。", ["一", "二", "三"]), "each is told how it goes")
        self.assertEqual(self.speaker._next(), (0, "四" * 120, None, "四"), "the one that did not fit comes next, in order")
        self.assertEqual(self.speaker._batch(0, "四" * 120), ("四" * 120, [None]), "the long one goes alone")
        self.assertEqual(self.speaker._next(), (0, "五。", None, "五"))
        answered = lambda: False  # noqa: E731
        self.speaker.q.put((0, "要删掉它吗？", answered, None))
        self.assertEqual(self.speaker._batch(0, "六。"), ("六。", [None]), "what can be taken back is read on its own")
        self.assertEqual(self.speaker._next(), (0, "要删掉它吗？", answered, None))
        self.speaker.online = None
        self.speaker.q.put((0, "七。", None, None))
        self.assertEqual(self.speaker._batch(0, "六。"), ("六。", [None]), "Kokoro: one at a time")

    def test_an_engines_own_note_is_said_once(self):
        online = types.SimpleNamespace(name="Fish Audio", synth=lambda text, speed: np.zeros(3, np.float32), note="Fish Audio 没有 API 额度，先用免费模型。")
        self.speaker.online = online
        self.speaker._synth("一")
        self.speaker._synth("二")
        self.assertEqual(self.problems, ["Fish Audio 没有 API 额度，先用免费模型。"])
        self.assertEqual(online.note, "")

    def test_no_online_is_plain_kokoro(self):
        self.speaker.online = None
        self.assertEqual(len(self.speaker._synth("一")), 10)


if __name__ == "__main__":
    unittest.main()
