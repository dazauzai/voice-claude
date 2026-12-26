"""Text to speech. Sentences are synthesised one by one and queued for playback. Kokoro (sherpa-onnx, CPU, on this
machine) reads by default; an online engine (DeepSeek, MiniMax, OpenAI, Fish Audio) can read instead, with the prosody
of a neural voice, and Kokoro takes over for any sentence it fails on (no network, a bad key, no credit) so the reply is
still heard."""
from __future__ import annotations

import http.client
import json
import logging
import re
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

import numpy as np
import sherpa_onnx

from . import access, lazy, money, testing
from .audio import TTS_RATE, Player, awake_clock
from .config import TTS_DIR, model_path
from .text import in_known_words

ONLINE_TIMEOUT = 20.0  # seconds for one sentence; after that Kokoro reads it
RATE_BACKOFF = (0.5, 1.0, 2.0)  # a rate-limited request is tried again after these waits, then Kokoro reads
BATCH_CHARS = 100  # short sentences queued together go to an online engine as one request, up to this long


def plain_reason(err: object) -> str:
    """What an online engine's error means, in words the window can say: 余额不足 / key 无效 / 连不上 / 请求太频繁 …,
    else the error's own first words."""
    s = str(err)
    low = s.lower()
    code = m.group(1) if (m := re.match(r"\w+ (\d+):", s)) else ""  # "HTTP 402: …", "MiniMax 1008: …"
    if code in ("402", "1008") or "insufficient balance" in low or "insufficient_quota" in low:
        return "余额不足"
    if code in ("401", "1004") or "invalid api key" in low or "unauthorized" in low or "invalid_api_key" in low:
        return "key 无效"
    if "连不上" in s or "timed out" in low or "timeout" in low:
        return "连不上"
    if code in ("429", "1002") or "rate limit" in low or "too many requests" in low:
        return "请求太频繁"
    if code in ("503", "504"):
        return "太忙"
    if "content exists risk" in low:
        return "不肯念这一段"
    return " ".join(s.split())[:60]


def at_speed(x: np.ndarray, speed: float) -> np.ndarray:
    """The same voice, faster or slower, for an engine that has no speed: pieces of 30 ms taken at another pace, each
    laid over the last one where it fits best (WSOLA), so the pitch stays."""
    size, step, reach = TTS_RATE * 3 // 100, TTS_RATE * 3 // 200, TTS_RATE // 100
    if abs(speed - 1) < 0.01 or len(x) < 2 * size:
        return x
    fade = np.hanning(size + 1)[:size].astype(np.float32)  # two of them, half a piece apart, add up to 1
    n = int(len(x) / speed) // step + 1
    x = np.concatenate([x, np.zeros(2 * size + reach, np.float32)])
    out, at = np.zeros((n + 1) * step, np.float32), 0
    for i in range(n):
        if i:
            goes_on = x[at + step:at + step + size:2]  # what followed the last piece; half the samples are enough to compare
            first = max(0, int(i * step * speed) - reach)
            near = x[first:int(i * step * speed) + reach + size:2]
            loud = np.convolve(near * near, np.ones(len(goes_on), np.float32), "valid")
            at = first + 2 * int(np.argmax(np.correlate(near, goes_on, "valid") / np.sqrt(loud + 1e-6)))
        out[i * step:i * step + size] += x[at:at + size] * fade
    return out


class Online:
    """An engine in the cloud: synth(text, speed) -> float32 samples at TTS_RATE, or raises with a line the window
    can show (its message). An engine that changed something on its own while reading (Fish Audio dropping to its
    free model) leaves one line in `note`; the speaker says it once and clears it."""
    name = ""
    provider = ""  # whose account pays, for what it costs (money.READING)
    PROBE = "好。"
    note = ""

    def synth(self, text: str, speed: float) -> np.ndarray:
        raise NotImplementedError

    def probe(self, speed: float = 1.0) -> str:
        """Try one very short sentence: "" when it came back as sound, else why not (plain_reason). Switching to an
        engine says this first, so "已换成 MiniMax" is never said of an engine that then fails every sentence."""
        try:
            samples = self.synth(self.PROBE, speed)
        except Exception as e:
            return plain_reason(e)
        return "" if len(samples) > 0 else "没有返回声音"

    @staticmethod
    def _pcm16(data: bytes) -> np.ndarray:
        return np.frombuffer(data[: len(data) - len(data) % 2], dtype="<i2").astype(np.float32) / 32768.0

    @staticmethod
    def _get(url: str, headers: dict) -> bytes:
        return Online._answer(urllib.request.Request(url, headers=headers))

    @staticmethod
    def _post(url: str, headers: dict, body: dict) -> bytes:
        return Online._answer(urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                                     headers={"Content-Type": "application/json", **headers}))

    @staticmethod
    def _answer(req: urllib.request.Request) -> bytes:
        if testing.under_test_runner():
            raise RuntimeError(testing.REFUSAL)
        try:
            with access.opener().open(req, timeout=ONLINE_TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            detail = e.read(2000).decode("utf-8", "replace")
            said = re.search(r'"message"\s*:\s*("(?:[^"\\]|\\.)*")', detail)  # what all of them call it, wherever they put it
            raise RuntimeError(f"HTTP {e.code}: {json.loads(said.group(1), strict=False) if said else detail[:300]}") from None
        except (OSError, http.client.HTTPException) as e:
            raise RuntimeError(f"连不上：{getattr(e, 'reason', e)}") from None


class DeepSeek(Online):
    """DeepSeek /v1/tools/tts, with the key of the AI 服务商 page: raw PCM 16-bit mono 24 kHz, sent while it is made (the
    first of it after about a second). It has no speed of its own."""
    name, provider = "DeepSeek", "deepseek"
    URL = "https://api.deepseek.com/v1/tools/tts"

    def __init__(self, key: str, voice: str = ""):
        if not key:
            raise ValueError("DeepSeek 没填 key：设置 → AI 服务商")
        self.key, self.voice = key, voice or "stella"

    def synth(self, text: str, speed: float) -> np.ndarray:
        if not any(c.isalnum() for c in text):
            return np.zeros(0, np.float32)  # it answers 400: nothing to read
        raw = self._post(self.URL, {"Authorization": f"Bearer {self.key}"},
                         {"text": text, "voice_id": self.voice, "format": "pcm", "filter_markdown": False})
        return at_speed(self._pcm16(raw), float(speed))


class MiniMax(Online):
    """MiniMax T2A v2: PCM 16-bit mono at 24 kHz back as hex in JSON. Needs the key and the GroupId."""
    name = "MiniMax"
    URL = "https://api.minimax.chat/v1/t2a_v2"
    MODEL = "speech-02-turbo"
    DEFAULT_VOICE = "female-shaonv"

    def __init__(self, key: str, group: str, voice: str = ""):
        if not key or not group:
            raise ValueError("MiniMax 没填 key 或 GroupId：设置 → 朗读")
        self.key, self.group, self.voice = key, group, voice or self.DEFAULT_VOICE

    def synth(self, text: str, speed: float) -> np.ndarray:
        raw = self._post(f"{self.URL}?GroupId={self.group}", {"Authorization": f"Bearer {self.key}"},
                         {"model": self.MODEL, "text": text, "stream": False,
                          "voice_setting": {"voice_id": self.voice, "speed": float(speed)},
                          "audio_setting": {"sample_rate": TTS_RATE, "format": "pcm", "channel": 1}})
        data = json.loads(raw.decode("utf-8"))
        base = data.get("base_resp") or {}
        if base.get("status_code", 0) != 0:
            raise RuntimeError(f"MiniMax {base.get('status_code')}: {base.get('status_msg', '')}")
        return self._pcm16(bytes.fromhex((data.get("data") or {}).get("audio") or ""))


class FishAudio(Online):
    """Fish Audio /v1/tts: raw PCM 16-bit mono at TTS_RATE; the voice is a `reference_id` from its public voice
    library (anyone's trained voice). The key is fish_api_key in auth.json. No reference_id: its default voice.
    The model is [tts] fish_model: the free one by default (s2.1-pro-free, no API credit needed); a paid model that
    answers 402 (no API credit, which is separate from the site's points) drops to the free one for this engine's
    life and says so once."""
    name = "Fish Audio"
    URL = "https://api.fish.audio/v1/tts"
    SEARCH = "https://api.fish.audio/model"
    FREE_MODEL = "s2.1-pro-free"
    PAID_MODEL = "s2.1-pro"

    def __init__(self, key: str, voice: str = "", model: str = ""):
        if not key:
            raise ValueError("Fish Audio 没填 key：设置 → 朗读")
        self.key, self.voice = key, (voice or "").strip()
        self.model = (model or "").strip() or self.FREE_MODEL
        self.note = ""

    def synth(self, text: str, speed: float) -> np.ndarray:
        body = {"text": text, "format": "pcm", "sample_rate": TTS_RATE, "latency": "balanced",
                "prosody": {"speed": max(0.5, min(2.0, float(speed)))}}
        if self.voice:
            body["reference_id"] = self.voice
        try:
            raw = self._post(self.URL, {"Authorization": f"Bearer {self.key}", "model": self.model}, body)
        except RuntimeError as e:
            if self.model == self.FREE_MODEL or not str(e).startswith("HTTP 402"):
                raise
            log.warning("Fish Audio %s: no API credit (%s); the free model from now on", self.model, e)
            self.model = self.FREE_MODEL
            self.note = "Fish Audio 没有 API 额度，先用免费模型。"
            raw = self._post(self.URL, {"Authorization": f"Bearer {self.key}", "model": self.model}, body)
        return self._pcm16(raw)

    @classmethod
    def search(cls, title: str, key: str = "", limit: int = 5) -> list[dict]:
        """Voices in the public library whose title matches: [{"id", "title", "author", "languages", "uses"}], best
        first. Works without a key; with one, the library is the same."""
        q = urllib.parse.urlencode({"title": title, "page_size": limit, "sort_by": "task_count"})
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        data = json.loads(cls._get(f"{cls.SEARCH}?{q}", headers).decode("utf-8"))
        out = []
        for item in data.get("items") or []:
            if not isinstance(item, dict) or not item.get("_id"):
                continue
            out.append({"id": str(item["_id"]), "title": str(item.get("title") or ""),
                        "author": str((item.get("author") or {}).get("nickname") or ""),
                        "languages": [str(x) for x in (item.get("languages") or [])],
                        "uses": int(item.get("task_count") or 0)})
        return out


class OpenAI(Online):
    """OpenAI /v1/audio/speech: raw PCM 16-bit mono 24 kHz. Uses the OpenAI key from the AI 服务商 page."""
    name = "OpenAI"
    URL = "https://api.openai.com/v1/audio/speech"
    MODEL = "gpt-4o-mini-tts"

    def __init__(self, key: str, voice: str = "alloy"):
        if not key:
            raise ValueError("OpenAI 没填 key：设置 → AI 服务商")
        self.key, self.voice = key, voice or "alloy"

    def synth(self, text: str, speed: float) -> np.ndarray:
        raw = self._post(self.URL, {"Authorization": f"Bearer {self.key}"},
                         {"model": self.MODEL, "input": text, "voice": self.voice, "response_format": "pcm",
                          "speed": float(speed)})
        return self._pcm16(raw)


# The online engines' voices: (id, how it is described out loud, 女/男). A user says "换个女声" or a name; the id is
# what the API takes. DeepSeek's and OpenAI's are all they have; MiniMax's are its system voices (cloned ones can be typed
# by id).
ONLINE_VOICES = {
    "deepseek": [("stella", "海星", "女"), ("tide", "暗潮", "男")],
    "openai": [("alloy", "中性", "女"), ("nova", "明亮", "女"), ("shimmer", "柔和", "女"), ("coral", "温暖", "女"),
               ("sage", "沉稳", "女"), ("ballad", "抒情", "男"), ("echo", "低沉", "男"), ("onyx", "浑厚", "男"),
               ("fable", "讲故事", "男"), ("ash", "清晰", "男"), ("verse", "多变", "男")],
    "minimax": [("female-shaonv", "少女", "女"), ("female-tianmei", "甜美", "女"), ("female-yujie", "御姐", "女"),
                ("female-chengshu", "成熟", "女"), ("presenter_female", "女主播", "女"), ("audiobook_female_1", "女有声书", "女"),
                ("male-qn-qingse", "青涩青年", "男"), ("male-qn-jingying", "精英青年", "男"), ("male-qn-badao", "霸道青年", "男"),
                ("male-qn-daxuesheng", "大学生", "男"), ("presenter_male", "男主播", "男"), ("audiobook_male_1", "男有声书", "男")],
}


FISH_ID = re.compile(r"^[0-9a-f]{32}$")  # a voice's id in Fish Audio's library (what reference_id takes)
FISH_RECENT = 8


def fish_recent_file() -> Path:
    from . import paths
    return paths.HOME_DIR / "fish_voices.json"


def fish_recent() -> list[dict]:
    """The Fish Audio voices used on this machine, newest first: [{"id", "title"}]."""
    try:
        data = json.loads(fish_recent_file().read_text("utf-8"))
        return [d for d in data if isinstance(d, dict) and d.get("id")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def fish_recent_add(vid: str, title: str) -> None:
    items = [d for d in fish_recent() if d.get("id") != vid]
    items.insert(0, {"id": vid, "title": title})
    try:
        fish_recent_file().parent.mkdir(parents=True, exist_ok=True)
        fish_recent_file().write_text(json.dumps(items[:FISH_RECENT], ensure_ascii=False), "utf-8")
    except OSError:
        log.warning("fish_voices.json not saved", exc_info=True)


def fish_title(vid: str) -> str:
    for d in fish_recent():
        if d.get("id") == vid:
            return str(d.get("title") or "")
    return ""


def fish_menu() -> str:
    """What list_voices says under Fish Audio: the voices used here, and how to get another."""
    recent = fish_recent()
    used = "；".join(f"{d.get('title') or '无题'}（{d['id']}）" for d in recent) if recent else "还没用过别的"
    return f"用过的：{used}。要别的，说一个名字（角色、作者、语言）我去 Fish Audio 的音色库搜，或直接给音色 id"


def online_voice_menu(engine: str) -> str:
    return "、".join(f"{vid}（{desc}，{sex}）" for vid, desc, sex in ONLINE_VOICES.get(engine, []))


def resolve_online_voice(engine: str, name: str, current: str = "") -> str | None:
    """A voice id for `engine` from what was said: the id itself (any case), its description, or 女声 / 男声 (the
    first of that kind that is not the current one). None when nothing matches. An unknown MiniMax id is taken
    as typed (a cloned voice) when it looks like one."""
    voices = ONLINE_VOICES.get(engine, [])
    t = name.strip().strip("。.！!").lower()
    if not t:
        return None
    for vid, desc, sex in voices:
        if t == vid.lower() or t == desc.lower():
            return vid
    want = "女" if ("女" in t or "girl" in t or "female" in t) else "男" if ("男" in t or "male" in t or "boy" in t) else ""
    if want:
        for vid, desc, sex in voices:
            if sex == want and vid != current:
                return vid
    for vid, desc, sex in voices:
        if desc in t or vid.lower() in t:
            return vid
    if engine == "minimax" and t.isascii() and " " not in t and len(t) >= 4 and all(c.isalnum() or c in "-_" for c in t):
        return name.strip()  # a cloned voice's own id
    return None


def online_engine(cfg, engine: str | None = None) -> Online | None:
    """The engine [tts] engine names (or `engine`), built with its key; None for Kokoro. Raises ValueError with the
    line to show when the key is missing."""
    engine = engine or cfg.tts_engine
    if engine == "deepseek":
        if money.site("deepseek", cfg) != "api.deepseek.com":
            raise ValueError("DeepSeek 的声音只有官网的 key 能用")
        return DeepSeek(access.provider_key("deepseek"), cfg.deepseek_voice)
    if engine == "minimax":
        key, group = access.minimax_key()
        return MiniMax(key, group, cfg.minimax_voice)
    if engine == "openai":
        return OpenAI(access.provider_key("openai"), cfg.openai_voice)
    if engine == "fish":
        return FishAudio(access.fish_key(), cfg.fish_voice, cfg.fish_model)
    return None

log = logging.getLogger(__name__)


class KnownWords:
    """sherpa-onnx 2 says the English words of its list and leaves out the others: they are taken apart for it."""

    def __init__(self, voice: sherpa_onnx.OfflineTts):
        self.voice = voice
        with open(TTS_DIR / "lexicon-us-en.txt", encoding="utf-8") as f:
            self.words = {line.split(" ", 1)[0] for line in f}

    def generate(self, text: str, **how):
        return self.voice.generate(in_known_words(text, self.words), **how)


def load_tts(num_threads: int = 4) -> sherpa_onnx.OfflineTts | KnownWords:
    def at(*names: str) -> str:
        return ",".join(model_path(TTS_DIR / n) for n in names)
    voice = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                model=at("model.onnx"), voices=at("voices.bin"), tokens=at("tokens.txt"),
                lexicon=at("lexicon-us-en.txt", "lexicon-zh.txt"), data_dir=at("espeak-ng-data"), dict_dir=at("dict")),
            num_threads=num_threads),
        rule_fsts=at("phone-zh.fst", "date-zh.fst", "number-zh.fst"),
        max_num_sentences=1))
    return voice if sherpa_onnx.version.startswith("1.") else KnownWords(voice)


class Speaker:
    def __init__(self, voice: int, speed: float, player: Player, on_idle: Callable[[], None],
                 online: Online | None = None, on_problem: Callable[[str], None] | None = None,
                 on_play: Callable[[str], None] | None = None, on_read: Callable[[Online, str], None] | None = None):
        self.kokoro = lazy.Model("Kokoro", load_tts)  # with an online voice, or while 朗读 is off, it may never be loaded
        self.loading = False  # a sentence waits for it
        self._no_kokoro = False  # it could not be loaded: the rest of this answer does not try again
        self._no_kokoro_told = False  # once, until it works again
        self.voice, self.speed = voice, speed
        self.online = online  # reads instead of Kokoro while it works
        self.on_problem = on_problem or (lambda line: None)
        self.on_play = on_play  # called with the sentence the moment it starts to be heard
        self.on_read = on_read or (lambda online, text: None)  # an online engine has made this into sound
        self._kokoro_until_idle = False  # the online engine failed this turn: Kokoro reads the rest, one voice per turn
        self._held: tuple | None = None  # a sentence taken from the queue that did not fit its batch: next
        self._sleep = time.sleep
        self._problem_told = False  # one line per failure streak, not one per sentence
        self.player = player
        self.on_idle = on_idle
        self.q: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.gen = 0
        self.pending = 0
        self.quiet = False  # 朗读 is off: what would be said is dropped
        self._moved_at = 0.0  # a sentence was asked for from silence, synthesised, or finished
        threading.Thread(target=self._run, daemon=True, name="tts").start()

    def say(self, text: str, unless: Callable[[], bool] | None = None, how: Callable[[str], None] | None = None):
        """unless: once it says so, the text is not wanted any more: it is not read out, or no further. how: is told "begins" the
        moment it begins to be heard, and once in any case "over" (there is nothing more to hear of it) or "cut" (there was)."""
        if self.quiet:
            if how:
                how("cut")
            return
        with self.lock:
            if self.pending == 0:
                self._moved_at = awake_clock()
            self.pending += 1
            self.q.put((self.gen, text, unless, how))

    def stop(self):
        """Drop everything not yet spoken and cut off the current sentence."""
        with self.lock:
            self.gen += 1
            gen = self.gen
            dropped, self._held = [self._held] if self._held is not None else [], None
            while True:
                try:
                    dropped.append(self.q.get_nowait())
                except queue.Empty:
                    break
        for *_, how in dropped:
            self._done([how])
        self.player.stop(gen)

    def idle(self) -> bool:
        with self.lock:
            return self.pending == 0

    def stuck(self, after: float = 60.0) -> bool:
        """Something is waiting to be read out, but neither synthesis nor the sound card has moved for `after`
        awake seconds (time asleep does not count): PortAudio's MME write can wait forever (e.g. after the PC slept),
        and then idle() never comes."""
        with self.lock:
            if self.pending == 0 or self.loading:
                return False
            moved, player = self._moved_at, self.player
        return awake_clock() - max(moved, player.progress_at) > after

    def warm(self) -> None:
        """An answer is coming. If the voice on this machine is to read it, it is loaded meanwhile."""
        if self.online is None and not self.quiet:
            self.kokoro.warm()

    def _online_synth(self, online: Online, text: str) -> np.ndarray:
        """One request, tried again after RATE_BACKOFF waits when the engine says too many requests (a long answer
        is many short sentences; MiniMax's RPM limit trips on the burst) or that it is busy."""
        for i, wait in enumerate((*RATE_BACKOFF, None)):
            try:
                return online.synth(text, self.speed)
            except Exception as e:
                if wait is None or plain_reason(e) not in ("请求太频繁", "太忙"):
                    raise
                log.info("%s is busy, trying again in %.1fs (%d)", online.name, wait, i + 1)
                self._sleep(wait)
        raise RuntimeError("unreachable")

    def _synth(self, text: str) -> np.ndarray:
        """The online engine when there is one and it answers; else Kokoro. Once the online engine fails, Kokoro
        reads the rest of this turn (until the queue drains): one voice per answer, not one per sentence. The
        failure is told once in the window (through on_problem) until it works again."""
        online = self.online
        if online is not None and not self._kokoro_until_idle:
            try:
                samples = self._online_synth(online, text)
                self.on_read(online, text)
                if self._problem_told:
                    self._problem_told = False
                    self.on_problem(f"{online.name} 又能用了。")
                note = getattr(online, "note", "")
                if note:  # it changed something on its own (Fish Audio's free model): said once
                    online.note = ""
                    self.on_problem(note)
                return samples
            except Exception as e:
                log.warning("%s tts failed, Kokoro reads the rest of this turn: %s", online.name, e)
                self._kokoro_until_idle = True
                if not self._problem_told:
                    self._problem_told = True
                    self.on_problem(f"{online.name} {plain_reason(e)}，先用本机声音。")
        if self._no_kokoro:
            return np.zeros(0, np.float32)
        audio = self._local().generate(text, sid=self.voice, speed=self.speed)
        return np.asarray(audio.samples, dtype=np.float32)

    def _local(self) -> sherpa_onnx.OfflineTts | KnownWords:
        if self.kokoro.loaded:
            return self.kokoro.get()
        self.loading = True
        try:
            model = self.kokoro.get()
            self._no_kokoro_told = False
            return model
        except Exception as e:
            self._no_kokoro = True
            if not self._no_kokoro_told:
                self._no_kokoro_told = True
                self.on_problem(f"朗读的声音没有加载：{e}")
            raise
        finally:
            self.loading, self._moved_at = False, awake_clock()

    def replace_player(self, player: Player):
        """Read out through `player` from now on. The old one is stuck in a write and is given up: what it held
        counts as done."""
        with self.lock:
            old, self.player = self.player, player
        old.abandon()

    def _done(self, hows: list, end: str = "cut"):
        """These sentences are out of the way (hows: who wants to know of each, or None)."""
        for how in filter(None, hows):
            how(end)
        with self.lock:
            self.pending -= len(hows)
            self._moved_at = awake_clock()
            idle = self.pending == 0
            if idle:
                self._kokoro_until_idle = self._no_kokoro = False  # next turn, the online engine gets another chance, and so does Kokoro
        if idle:
            self.on_idle()

    def _batch(self, gen: int, text: str, how: Callable[[str], None] | None = None) -> tuple[str, list]:
        """For an online engine: the sentences already queued behind `text` (same generation) joined into one
        request of up to BATCH_CHARS, and the `how` of each. Kokoro reads one at a time (nothing to save)."""
        hows = [how]
        if self.online is None or self._kokoro_until_idle:
            return text, hows
        while True:
            try:
                g, more, unless, its = self.q.get_nowait()
            except queue.Empty:
                break
            if g != gen:
                self._done([its])  # stale (a stop came): dropped like the others
                continue
            if unless is not None or len(text) + len(more) > BATCH_CHARS:
                self._held = (g, more, unless, its)  # read next, before the queue (putting it back would put it last)
                break
            text += more
            hows.append(its)
        return text, hows

    def _next(self) -> tuple:
        with self.lock:
            held, self._held = self._held, None
        return held if held is not None else self.q.get()

    def _run(self):
        while True:
            gen, text, unless, how = self._next()
            if gen != self.gen or unless and unless():
                self._done([how])
                continue
            text, hows = self._batch(gen, text, how) if unless is None else (text, [how])
            try:
                samples = self._synth(text)
            except Exception:
                log.exception("tts failed for %r", text)
                samples = ()
            if gen != self.gen or len(samples) == 0:
                self._done(hows, "cut" if gen != self.gen else "over")
                continue
            with self.lock:  # chosen and queued under the lock: replace_player() sees it in one player or the other
                self._moved_at = awake_clock()
                self.player.play(samples, gen, lambda whole=False, hows=hows: self._done(hows, "over" if whole else "cut"),
                                 lambda text=text, hows=hows: self._begins(text, hows), unless)

    def _begins(self, text: str, hows: list) -> None:
        """Player thread."""
        if self.on_play:
            self.on_play(text)
        for how in filter(None, hows):
            how("begins")
