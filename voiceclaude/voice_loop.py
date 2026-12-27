"""The voice side of a window, without the window: hotkeys, microphone, recogniser, reading aloud, the queue, the
questions you answer (voice_asks.py), and the service's events (docs/protocol.md). The classic window (app.py) and the
workbench (workbench.py) are both this class with a face of their own.

What it wants to show goes through `self.ui_q` as ("status" | "line" | "append" | "note" | "level" | "hearing" | "devices" |
"lines" | "font" | "call", …); the window takes it from there on its own thread. A window also provides:
_show_transparent, _open_board, _open_access, _insert_labelled, _step_aside, _record_tool_event, _record_tool_result,
_insert_diff_notice, _insert_delivery, _insert_minutes, _mark_turn, _rewound_here, _settings_undo_update, _usage_changed, _focus_back, _unfold, _restart_audio,
quit, and what voice_asks.py needs."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
import uuid
from typing import NamedTuple

import numpy as np

from . import __version__, attachments, audio, live_text, money, paths, self_dev, shortcuts, testing, text as textmod, todos, transcripts, tts, usage_view, wake, words
from .app_quit import APPROVING, BUSY, IDLE, LISTENING, RECORDING
from .asr import Recognizer
from .client import DaemonClient
from .config import Config, missing_models
from .hotkey import HotkeyListener
from .tts import Speaker
from .ui_theme import is_desktop_tool, key_name, tool_word
from .notify import NotifyMixin
from .voice_asks import AsksMixin
from .voice_tasks import TasksMixin

log = logging.getLogger("voiceclaude.app")  # the window's logger


def missing_note(name: str) -> str:
    """After a device line: the configured device was not there at startup, so the system default plays."""
    return f"（没找到「{name}」，用系统默认）" if name else ""


NEW_CHAT = "新对话"
LOADING = "正在加载语音模型…"
GO_ON = "（接着做）"  # said for you when you took back the words it had stopped for
ABOUT_ANYTHING = ("progress", "delivery", "changes", "money", "usage_status", "network")  # fixed phrases that are as well a question about your files ...
EVERYDAY = (*ABOUT_ANYTHING, "stop", "hush", "got_it", "put_back_files", "bring_back_files", "keep_awake_on", "keep_awake_off")  # ... or a part of what you dictate


class Sending(NamedTuple):
    """A message on its way to a line. The id is the one its turn gets: what comes of an older turn carries another."""
    line: str
    turn: str
    parts: list[str]  # the sentences it is made of: several when some were waiting
    files: list[str]
    heard: str = ""  # as it was recognized, where some of it was spoken

    @property
    def text(self) -> str:
        return "\n".join(self.parts)


def outgoing(line: str, parts: list[str]) -> Sending:
    """parts: sentences as they wait, each with its own files (attachments.with_attachments)."""
    split = [attachments.split(p) for p in parts]
    return Sending(line, "t" + uuid.uuid4().hex[:10], [said for said, _ in split],
                   list(dict.fromkeys(f for _, files in split for f in files)))


class Silence:
    """Stands in for the speaker, the player, the microphone and the endpointers while there is no sound (the models are
    still loading, or are not there): a window that can be typed into works without them."""

    def __init__(self, cfg: Config | None = None):
        self.name = ""
        self.voice, self.speed = (cfg.voice, cfg.speed) if cfg is not None else (0, 1.0)
        self.active = self.ducked = self.quiet = self.missing = self.loading = False
        self.online = None
        self.progress_at = 0.0
        self.silence_blocks = 0

    def idle(self) -> bool:
        return True

    def stuck(self, after: float = 60.0) -> bool:
        return False

    def feed(self, chunk):
        return None

    def _nothing(self, *args, **kw) -> None:
        return None

    say = stop = duck = reset = observe = finish = start = replace_player = close = warm = _nothing


class VoiceLoop(AsksMixin, TasksMixin, NotifyMixin):
    def __init__(self, cfg: Config, woken: bool = False, from_standby: bool = False, by_alarm: bool = False):
        self.cfg = cfg
        self.woken = woken  # started by the wake word: listen as soon as it is ready
        self.from_standby = from_standby  # go back to standby after cfg.wake_idle_minutes idle
        self.by_alarm = by_alarm  # opened, minimised, for a 定时任务 (alarm.py), and you have not looked at it yet
        self._late = by_alarm and not from_standby  # microphone and talk key wait until you do (standby has left the wake word to it)
        self._here = threading.Event()  # you have
        self._microphones: list[str] = []  # those there were as it opened
        self.served_until = 0.0  # the service is gone, and has dealt with what was due up to then: the alarm goes on from there
        self.spotter: wake.Spotter | None = None  # the wake word, while idle
        self._idle_since = time.monotonic()
        self._wake_listen_until = 0.0  # listening started by the wake word gives up at this time without speech
        self._listen_when_quiet = False  # woken: listen once the greeting has been spoken (it must not hear itself)
        self._relays_waiting: set[str] = set()  # replies from other sessions still on their way
        self.lock = threading.RLock()
        self.state = IDLE
        self.conversation = False
        self.turn_open = False  # we said something to the active line and its `done` has not arrived yet
        self.splitter: textmod.SentenceSplitter | None = None
        self.reply = ""
        self._turn_id = ""  # the open turn's: what still comes of a turn stopped before carries another one
        self.queued: list[str] = []  # what you said while the line was busy, with its files; sent after its `done`
        self._told_waiting: dict[str, str] = {}  # line -> the turn it was told your words wait for
        self._init_attachments()  # files and pictures waiting to go out with the next turn (app_attachments.py)
        self.transcribing = 0  # utterances handed to ASR whose text has not been handled yet
        self.pending: dict[int, bool] = {}  # they and the answers to questions, by the id of their sound, oldest first; False: 不发了
        self.muted = False  # microphone chunks are dropped (you went to watch a video)
        self.record_buf: list[np.ndarray] = []
        self.record_started = 0.0
        self.cut = False  # Claude's voice was cut because you kept talking
        self._cut_by_this = False  # ... by the sentence that is being recognised now
        self._not_aloud = False  # 别念了: the rest of this answer is shown, not read out
        self.ready = False
        self.daemon_gone = ""
        self.font_size = cfg.font_size
        self._init_asks()  # the questions that wait for you
        self._init_tasks()  # what 定时任务 have to say
        self._init_notify()
        self.lines: dict[str, dict] = {}
        self.audio_q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self.client = DaemonClient(self._on_event)
        self.recognizer: Recognizer | None = None
        self.live = live_text.LiveText(self._being_said, lambda sound: self.recognizer.transcribe(sound, sure=False), lambda text: self.ui_q.put(("hearing", text)), self._put_right)
        self.speaker: Speaker | None = None
        self.player: audio.Player | None = None
        self.endpointer: audio.Endpointer | None = None
        self.held: list[str] = []  # 说完了模式: what you said so far, sent together once a closing clause comes
        self._spoken: dict[str, str] = {}  # the last things you said, as they are written -> as they were recognized
        self._in_box: list[tuple[str, str]] = []  # what was recognized, and as it came back into the text box: how you correct it teaches words
        self.answer_endpointer: audio.Endpointer | None = None
        self.mic: audio.Microphone | None = None
        self.hotkey: HotkeyListener | None = None
        self.send_hotkey: HotkeyListener | None = None
        self._quit_asking = False  # the questions before 退出 are up
        self._quit_requested = False  # 退出 voice-claude was chosen: the service's bye closes the window
        self.transparent = False  # 通透模式, as the service reports it (hello reply, 'transparent' events)
        self._rewinding = False  # a rewind is on its way (the service may be asking about files, then restarting)
        self._new_players = 0  # fresh players given in a row because the sound card stopped taking audio
        self._stuck_player = None  # the stuck player kept once no new one was left to give
        self._stuck_progress = 0.0  # its progress_at then: if it moves, it played again
        self._closing = False  # quit() ran: the UI loop must not reschedule itself
        self.jobs: dict[str, dict] = {}  # background jobs seen in this session (id -> state/note/started)

    # ---------- startup ----------

    def _load(self):
        """The classic window's start: sound first, then the service. The workbench goes the other way round."""
        try:
            self._status(LOADING)
            self._open_sound()
            self._status("正在连接后台服务…")
            self._open_service()
            self._start_listening()
            self.ready = True
            self._report_healthy()
            self._status("空闲")
            self._greet()
        except Exception as e:
            log.exception("startup failed")
            if self._gone_again():
                return
            self._status("启动失败")
            self._note(f"启动失败：{e}")
            audio.tone("error")

    def _gone_again(self) -> bool:
        """It cannot start. The alarm's window has nobody to say so to: it goes, and the alarm that it leaves behind opens the next one."""
        if self.by_alarm:
            self.ui_q.put(("call", self.quit))
        return self.by_alarm

    def _open_sound(self) -> None:
        """The speaker, the microphone, and what listens for the wake word and for the end of a sentence; raises when any of them is not there, or
        a speech model. The two big ones are loaded when they are first needed (lazy.py)."""
        missing = missing_models()
        if missing:
            raise FileNotFoundError("缺少语音模型：" + "、".join(missing) + "。" + paths.repair_hint() + "，下载模型。")
        player = audio.Player(self.cfg.speaker, fallback=True)
        audio.OUTPUT_DEVICE = player.device
        speaker = Speaker(self.cfg.voice, self.cfg.speed, player, self._on_speech_idle,
                          online=self._online_engine(), on_problem=self._tts_problem, on_play=self._on_play, on_read=self._on_read)
        speaker.quiet = not self.cfg.read_aloud
        gate = dict(min_level=self.cfg.min_level, level_ratio=self.cfg.level_ratio)
        with self.lock:
            self.player, self.speaker, self.recognizer = player, speaker, Recognizer()
            self.endpointer = audio.Endpointer(self.cfg.silence_seconds, **gate)
            self.answer_endpointer = audio.Endpointer(0.8, min_speech=0.15, **gate)  # 可以 / 不行: one or two words
            self.spotter = self._load_spotter()
        if self.woken:
            self._you_speak()
        if self._late:
            self.mic, self._microphones = Silence(self.cfg), audio.microphones()
        else:
            self._open_microphone()
        threading.Thread(target=self._audio_worker, daemon=True, name="audio").start()
        self.live.start()
        self._note(f"· 扬声器：{self.player.name}" + missing_note(self.player.missing))  # the port is in the log only

    def _open_microphone(self) -> None:
        if self._late and audio.microphones() != self._microphones:  # one has come or gone in the hours since then
            self._restart_audio(self.cfg.microphone, self.cfg.speaker)
        else:
            mic = audio.Microphone(self.cfg.microphone, self.audio_q.put, fallback=True)
            mic.start()
            with self.lock:
                old, self.mic = self.mic, mic
            if old is not None:
                old.stop()
        self.ui_q.put(("devices", self.mic.name, self.player.name))
        self._note(f"· 麦克风：{self.mic.name}" + missing_note(self.mic.missing))

    def _start_listening(self) -> None:
        """The talk key, when everything else is there; in a window that the alarm has opened only as you look at it, after the microphone."""
        if not self._late:
            self._start_hotkeys()
            return

        def you_came() -> None:
            self._here.wait()
            try:
                self._open_microphone()
                self._start_hotkeys()
            except Exception as e:
                log.exception("no microphone")
                self._no_microphone(e)
        threading.Thread(target=you_came, daemon=True, name="you-came").start()

    def _no_microphone(self, e: Exception) -> None:
        self._note(f"（麦克风打不开：{e}）")

    def _looked_at(self) -> None:
        """You have come to the window that the alarm has opened, or talked to it: it is yours from now on."""
        self.by_alarm = False
        self._here.set()

    def _open_service(self) -> dict:
        self.client.by_alarm = self.by_alarm
        info = self._connect()
        self.ui_q.put(("call", lambda: self._show_transparent(bool(info.get("transparent")))))
        for line in info.get("lines", []):
            self.lines[line["line"]] = line
        self._refresh_lines()
        for j in info.get("jobs", []) or []:  # recovered after a restart: the idle check and 退出 must see them
            if j.get("job") and j.get("state") == "running":
                self.jobs.setdefault(str(j["job"]), {"id": str(j["job"]), "state": "running", "note": str(j.get("note") or ""),
                                                     "started": time.time()})
        return info

    def _start_hotkeys(self) -> None:
        if os.environ.get("VOICECLAUDE_NO_HOTKEY"):
            return
        self.hotkey = HotkeyListener(self.cfg.hotkey, self.cfg.double_tap_seconds, self._on_tap, self._on_double,
                                     self._on_hold, self.cfg.hold_seconds)
        self.hotkey.start()
        if self.cfg.send_key:
            # single tap (reported after the double-tap window) = mute / unmute; double tap = send the queue now
            self.send_hotkey = HotkeyListener(self.cfg.send_key, self.cfg.double_tap_seconds, self._toggle_mute,
                                              self._on_send_now, delay_tap=True)
            self.send_hotkey.start()

    def _report_healthy(self) -> None:
        """For the watchdog that restarted us after a self-modification, and what it had to do (self_dev.py)."""
        if testing.under_test_runner():
            return
        try:
            self_dev.write_health_heartbeat(__version__)
            said = self_dev.consume_rollback_notice()
        except Exception:
            log.warning("no heartbeat for the watchdog", exc_info=True)
            return
        if said:
            self._note(said)
            self.speaker.say(said)

    def _close_sound(self) -> None:
        self.live.stop()
        for part in (self.hotkey, self.send_hotkey, self.mic, self.speaker):
            if part is not None:
                try:
                    part.stop()
                except Exception:
                    log.warning("%s did not stop", type(part).__name__, exc_info=True)

    def _connect(self) -> dict:
        """Separate so a test harness can point the app at its own daemon."""
        return self.client.connect()

    def _greet(self):
        if self.woken:  # the wake word brought the window up: what you say next is the request, after the greeting
            self._listen_when_quiet = True
        elif not self.by_alarm:
            self.speaker.say("准备好了。")  # if you can't hear this, check the speaker line above / config.toml

    # ---------- the wake word ----------

    def _idle_chunk(self, chunk) -> None:
        """Lock held, state IDLE: the wake word starts listening, like a double tap without staying in conversation."""
        if self.endpointer is not None:
            self.endpointer.observe(chunk)  # the room's noise level, known before the first listen
        if self.spotter is not None and self.ready and self.spotter.feed(chunk):
            log.info("wake word heard")
            if self.by_alarm:  # standby would have opened a window for you
                self._looked_at()
                self.ui_q.put(("call", self._unfold))
            self._wake_listen()

    WAKE_LISTEN_SECONDS = 8.0  # after the wake word, this long to start talking

    def _wake_listen(self) -> None:
        """Lock held: listen for one request; a false wake gives up after WAKE_LISTEN_SECONDS of no speech."""
        self._listen()
        self._wake_listen_until = time.monotonic() + self.WAKE_LISTEN_SECONDS

    def _tick_wake(self, now: float) -> None:
        """Every UI tick: start the woken listen once it is quiet; end a wake listen nobody spoke into."""
        with self.lock:
            if self._listen_when_quiet and self.ready and self.state == IDLE and self.speaker.idle():
                self._listen_when_quiet = False
                self._wake_listen()
            elif self._wake_listen_until:
                if self.state != LISTENING or self.conversation:
                    self._wake_listen_until = 0.0  # your sentence went out (or something else took over)
                elif self.endpointer.active:
                    self._wake_listen_until = now + self.WAKE_LISTEN_SECONDS  # talking: a dropped cough still gives up
                elif now >= self._wake_listen_until:
                    self._wake_listen_until = 0.0
                    self.state = IDLE
                    self._status("空闲")
                    audio.tone("stop")

    def wake_settings(self) -> tuple[str, float]:
        keyword = str(getattr(self.cfg, "wake_keyword", "") or wake.DEFAULT_KEYWORD)
        return keyword, float(getattr(self.cfg, "wake_threshold", 0) or wake.DEFAULT_THRESHOLD)

    def _load_spotter(self) -> wake.Spotter | None:
        if not wake.model_ready():
            return None
        keyword, threshold = self.wake_settings()
        try:
            return wake.Spotter(keyword, threshold)
        except wake.WakeWordError as e:
            self._note(f"（唤醒词用不了：{e}）")
        except Exception:
            log.exception("wake word failed to load")
        return None

    # ---------- hotkeys and buttons ----------

    def _on_tap(self, via: str = "key"):
        with self.lock:
            if not self.ready or self._gone():
                return
            if self.state == IDLE:
                self._start_recording()
            elif self.state == RECORDING:
                samples = np.concatenate(self.record_buf) if self.record_buf else np.zeros(0, np.float32)
                self.record_buf = []
                self.state = BUSY
                self._status("识别中…")
                audio.tone("think")
                self._start_utterance(samples)
            elif self.state == LISTENING:
                utt = self.endpointer.finish()
                if utt is not None:
                    self.state = BUSY
                    audio.tone("think")
                    self._start_utterance(utt)
            elif self.state == APPROVING:
                self._press(False, via)
            elif self.state == BUSY:
                if self.queued:
                    self._cancel_queue()  # first tap: only drop what is waiting; the line keeps working
                    return
                if self._end_news():
                    return
                self._stop_turn("打断")
                threading.Thread(target=self._safe, args=(self.client.interrupt, self.client.active), daemon=True).start()

    def _cancel_queue(self):
        """Lock held: forget what you said while the line was busy, without touching the line."""
        n = len(self.queued)
        self.queued.clear()
        self._note(f"（撤销了排队的 {n} 句）" if n else "（没有排队的话）")
        audio.tone("stop")

    def _on_double(self):
        with self.lock:
            if not self.ready or self._gone():
                return
            if self.conversation:
                self._exit_conversation()
                return
            if self.state == RECORDING and time.monotonic() - self.record_started < 0.8:
                self.record_buf = []  # the first tap of this double-tap started a recording: undo it
            elif self.state == BUSY:
                self._stop_turn("打断")
                threading.Thread(target=self._safe, args=(self.client.interrupt, self.client.active), daemon=True).start()
            self.conversation = True
            self._you_speak()
            self._note("—— 连续对话开始 ——")
            if self.state != APPROVING:  # a question goes on, and hears what you say from now on
                self._listen()

    def _on_send_now(self):
        """Send key double-tapped: stop this turn and send what is queued right away."""
        with self.lock:
            if not self.ready or self._gone():
                return
            if not self.queued:
                self._note("（没有排队的话）")
                return
            if self._rewinding:  # the line is restarting and would refuse it; the queue goes when the rewind ends
                self._note("（撤回完成后马上发）")
                self.speaker.say("撤回完成后马上发。")
                return
            parts, had_turn = list(self.queued), self.turn_open
            self.queued.clear()
            self._stop_turn("马上发排队的话", quiet=False)
        threading.Thread(target=self._send_now, args=(parts, had_turn), daemon=True).start()

    def _send_now(self, parts: list[str], had_turn: bool):
        if had_turn:
            self._safe(self.client.interrupt, self.client.active)  # (the service sends the next one after its end)
        with self.lock:
            if self._gone():
                self._words_back(parts)
                return
            self.queued[:0] = parts
            parts = self._next_out()
            self._line("你", "\n".join(attachments.split(p)[0] for p in parts))
            out = self._begin_turn(parts)
        self._say(out._replace(parts=[out.text]))  # one line in the transcript

    def _toggle_mute(self, via: str = "key"):
        """The send key's single tap and the 静音 button. During a yes/no request both mean 可以 (the talk key and
        the left button mean 不行)."""
        with self.lock:
            if not self.ready:
                return
            if via == "button" and self.approval is not None and self.approval.kind == "approve":
                self._focus_back()  # the click moved the focus here; typing must go back into the window you heard
            if not self._press(True, via):
                self._flip_mute()

    def _flip_mute(self):
        """Lock held."""
        self.muted = not self.muted
        if self.muted:
            self._note(f"—— 麦克风已静音（再按一下{key_name(self.cfg.send_key) if self.cfg.send_key else '静音按钮'}或点按钮恢复）——")
            audio.tone("stop")
        else:
            self.endpointer.reset()
            self.answer_endpointer.reset()
            self._note("—— 麦克风恢复 ——")
            audio.tone("listen")

    def _on_hold(self):
        """Emergency stop: speech, the current turn and running tools on every line. Detached jobs survive."""
        with self.lock:
            if not self.ready:
                return
            self._stop_turn("紧急停止")
            audio.tone("error")
        threading.Thread(target=self._safe, args=(self.client.stop_all,), daemon=True).start()

    def _safe(self, fn, *args):
        try:
            return fn(*args)
        except Exception as e:
            log.warning("%s failed: %s", getattr(fn, "__name__", fn), e)
            self._note(f"（{e}）")

    # ---------- state changes (call with the lock held) ----------

    def _gone(self) -> bool:
        if self.daemon_gone:
            self._note(f"后台服务断开了：{self.daemon_gone}。请重启程序。")
            audio.tone("error")
        return bool(self.daemon_gone)

    def _you_speak(self) -> None:
        """You begin to, or are about to: the first time, what it takes to understand you is loaded meanwhile."""
        if self.recognizer is not None and not self.recognizer.loaded:
            self.recognizer.warm()
            threading.Thread(target=self._safe, args=(words.warm,), daemon=True, name="word-lists").start()

    def _awaits_model(self, key: str) -> bool:
        """What you have said, or what is to be read out, waits for its speech model. key: what the status words say (ui_theme.classify_status)."""
        return bool(self.pending) and self.recognizer is not None and not self.recognizer.loaded \
            or self.speaker is not None and self.speaker.loading and key in ("speaking", "idle")

    def _start_recording(self):
        self._you_speak()
        if not self.speaker.idle():
            self.speaker.stop()  # on speakers it would be in what you say
        self.record_buf = []
        self.record_started = time.monotonic()
        self.conversation = False
        self.state = RECORDING
        self._status("录音中…")
        audio.tone("listen")

    def _listen(self, keep_audio: bool = False):
        """Start listening. keep_audio=True keeps what the mic already caught (you started talking while
        Claude was finishing its last sentence) instead of throwing it away."""
        self._you_speak()
        if not keep_audio:
            self.endpointer.reset()
        self.player.duck(False)
        # (your voice cut an answer that was all there, and you are still talking: 停 is for that)
        self.cut, self._cut_by_this = self.cut and self.endpointer.active, False
        self.state = LISTENING
        self._status("在听…")
        audio.tone("listen")

    def _exit_conversation(self):
        self._stop_turn("")
        self.conversation = False
        self.state = IDLE
        self._status("空闲")
        self._note("—— 连续对话结束 ——")
        audio.tone("stop")
        threading.Thread(target=self._safe, args=(self.client.interrupt, self.client.active), daemon=True).start()

    def _stop_turn(self, why: str, quiet: bool = True):
        """Drop speech, the queue and the open turn locally; the caller tells the daemon. quiet: you want to hear nothing more, from
        the 定时任务 either."""
        if quiet:
            self._no_news()
        self.splitter = None
        self.turn_open, self._turn_id = False, ""
        self.queued.clear()
        self.held.clear()
        self._refuse_asks()
        self.speaker.stop()
        self.player.duck(False)
        self.cut = False
        if why:
            self._note(f"（{why}）")
        if self.conversation:
            self._listen()
        else:
            self.state = IDLE
            self._status("空闲")

    def _check_turn_finished(self):
        with self.lock:
            if self.state != BUSY or self.turn_open or self.transcribing or not self.speaker.idle():
                return  # (what you have just said is still being recognised: _handle_utterance goes on)
            self._turn_over()

    MAX_NEW_PLAYERS = 3  # hangs in a row that get a fresh player (each given-up one leaves a blocked thread)

    def _end_stuck_turn(self):
        """Speech has not moved for a minute of the PC being awake (the sound card stopped taking audio), whatever is
        being said: a reply, the greeting, a notice, a card's question. Speech goes on through a new player and the
        stuck one is given up; a reply that was all there also ends its turn. Otherwise the speaker's on_idle never
        comes: the window stays busy for good (and never goes back to standby), and on speakers a card cannot be
        answered by voice."""
        with self.lock:
            # a question is listened to once it has been heard: it must not take a minute until it is
            if (self.speaker is None or self.speaker.idle()
                    or not self.speaker.stuck(after=10.0 if self.state == APPROVING else 60.0)):
                return
            ends_turn = self.state == BUSY and not self.turn_open and not self.transcribing
            if self._stuck_player is self.player and self.player.progress_at == self._stuck_progress:
                # no new player left to give, and that was said already (unless it has played since)
                if ends_turn:
                    self.speaker.stop()
                    self._turn_over()
                return
            log.warning("speech has not moved for over a minute (the sound card stopped taking audio?)")
            self.speaker.stop()
            if self.player.progress_at:  # this one played before it hung: only hangs in a row count
                self._new_players = 0
            if self._new_players < self.MAX_NEW_PLAYERS:
                self._new_players += 1
                self._note("（扬声器没有响应）")
                self.player = audio.Player(self.player.name.strip())
                audio.OUTPUT_DEVICE = self.player.device
                self.speaker.replace_player(self.player)
                if self.approval is not None and self.approval.listening:  # its question, dropped above, again
                    self._read_out(self.approval)
            else:
                self._stuck_player, self._stuck_progress = self.player, self.player.progress_at
                self._note("（扬声器没有响应 · 重启 voice-claude）")
            if ends_turn and self.state == BUSY:  # the given-up sentence's done may have ended it already (on_idle)
                self._turn_over()

    def _turn_over(self):
        """Lock held: the reply has been read out."""
        if self.conversation:
            # With barge-in on (headphones) the mic was watched the whole time Claude spoke, so anything
            # you already started saying is kept. On speakers it would be Claude's own voice.
            self._listen(keep_audio=self.cfg.barge_in)
        else:
            self.state = IDLE
            self._status("空闲")

    # ---------- sound ----------

    def _audio_worker(self):
        while True:
            chunk = self.audio_q.get()
            self.ui_q.put(("level", 0.0 if self.muted else float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0))
            if self.muted:
                continue
            with self.lock:
                state, conv = self.state, self.conversation
                if state != IDLE:
                    self.live.listening()
                if state == RECORDING:
                    self.record_buf.append(chunk)
                    continue
                if state == IDLE:
                    self._idle_chunk(chunk)
                    continue
                if state == LISTENING:
                    if not self.cfg.barge_in and not self.endpointer.active and not self.speaker.idle():
                        continue  # on speakers: what is being said is not your sentence
                    utt = self.endpointer.feed(chunk)
                    if utt is not None:
                        self.state = BUSY
                        self._cut_by_this = self.cut
                        audio.tone("think")
                        self._start_utterance(utt)
                    if not self.endpointer.active:
                        self.cut = False
                    continue
                if state == APPROVING:
                    a = self.approval
                    if a is None or not (a.listening or conv):
                        continue
                    if not self.cfg.barge_in and not self.speaker.idle():
                        self._ear(a).reset()  # on speakers: don't take our own question for the answer
                        continue
                    quiet = not self._ear(a).active
                    if quiet:
                        a.early = self._too_early(a)
                    utt = self._ear(a).feed(chunk)
                    if quiet and self._ear(a).active:
                        self._you_speak()
                    if utt is not None:
                        self._ended(utt)
                        threading.Thread(target=self._answer, args=(a, utt, a.early), daemon=True).start()
                    continue
                if state == BUSY and conv and self.cfg.barge_in:
                    # Level ①: your voice only lowers, then stops, Claude's voice. The line keeps working and
                    # what you say is queued for after its `done`.
                    utt = self.endpointer.feed(chunk)
                    spoken = self.endpointer.speech_seconds
                    if spoken >= self.cfg.duck_seconds and not self.player.ducked:
                        self.player.duck(True)
                    if spoken >= self.cfg.cut_seconds and not self.cut:
                        self.cut = True
                        log.info("voice cut (you kept talking)")
                        self.speaker.stop()
                    if utt is not None:
                        self.player.duck(False)
                        self._cut_by_this, self.cut = self.cut, False
                        self._start_utterance(utt)

    def _being_said(self) -> audio.Said | None:
        """For the words that are shown while you speak (live_text.py): only looked at, nothing is taken out."""
        with self.lock:
            if not self.cfg.live_text or self.recognizer is None or not self.recognizer.loaded or self.endpointer is None:
                return None
            if self.state == RECORDING:  # the key says that you speak: no need to be clearly above the room (it may have been louder just before)
                return audio.Said(self.record_buf, list(self.record_buf), min(self.endpointer.min_level, self.endpointer.floor * self.endpointer.level_ratio))
            ear = self._listening_with()
            return ear.so_far() if ear is not None else None

    def _listening_with(self) -> audio.Endpointer | None:
        """Lock held: where what you say goes at this moment (_audio_worker); None: nowhere."""
        a = self.approval
        if self.muted:
            return None
        if self.state == APPROVING:
            return self._ear(a) if a is not None and (a.listening or self.conversation) else None
        return self.endpointer if self.state == LISTENING or self.state == BUSY and self.conversation and self.cfg.barge_in else None

    def _drop_said(self) -> bool:
        """不发了, beside the words that are shown while you speak. False: it has been sent already."""
        with self.lock:
            if self._being_said() is None:  # you have finished; it may still be being recognized
                last = next((k for k, wanted in reversed(self.pending.items()) if wanted), None)
                if last is None:
                    return False
                self.pending[last] = False
            elif self.state == RECORDING:
                self.record_buf = []
                self._as_before()
            else:
                self._listening_with().drop()
                self.player.duck(False)
                self.cut = False
            self.live.dropped()
            audio.tone("stop")
            return True

    def _ended(self, samples: np.ndarray) -> None:
        """Lock held: you have finished, and what you said goes to the recognizer."""
        self.live.ended()
        self.pending[id(samples)] = True

    def _known(self, samples: np.ndarray) -> bool:
        """Lock held: that is recognized now. False: it is not wanted any more."""
        self.live.over()
        return self.pending.pop(id(samples), True)

    def _start_utterance(self, samples: np.ndarray):
        """Called with the lock held."""
        self._ended(samples)
        self.transcribing += 1
        threading.Thread(target=self._utterance, args=(samples,), daemon=True).start()

    def _utterance(self, samples: np.ndarray):
        try:
            self._handle_utterance(samples)
        finally:
            with self.lock:
                self.transcribing -= 1

    def _handle_utterance(self, samples: np.ndarray):
        deaf = False
        try:
            raw = self.recognizer.transcribe(samples) if len(samples) else ""
        except Exception as e:
            log.exception("asr failed")
            raw, deaf = "", self._deaf(e)
        text = self._put_right(raw)
        log.info("you: %s", text)
        self._safe(self._make_room, text)
        with self.lock:
            wanted = self._known(samples)
            if deaf and self.conversation:  # it would not understand the next sentence either
                self.conversation = False
                self._note("—— 连续对话结束 ——")
            if self.state != BUSY:
                return
            if self._gone():
                self.conversation = False
                self.state = IDLE
                return
            if not wanted or not text or textmod.is_filler(text):
                if self.turn_open:
                    return  # a thinking sound while Claude works
                if self.conversation or self.held:
                    self._listen(keep_audio=True)
                else:
                    if wanted and not deaf:
                        self._note("（没听清）")
                    self.state = IDLE
                    self._status("空闲")
                    self._send_queued()  # what waited to go out with it
                return
            self._was_said(text, raw)
            text = self._collect(text)
            if text is None:
                return
            out = self._route(text)
        if out:
            self._say(out)

    def _make_room(self, said: str) -> None:
        """What you say goes to the line in front. (In the workbench there may be no conversation yet.)"""

    def _deaf(self, e: Exception) -> bool:
        """The recognizer has raised this. True: its model could not be loaded, and you are told; the next sentence tries again."""
        if self.recognizer.loaded:
            return False
        self._note(f"（语音没有加载：{e}）")
        audio.tone("error")
        return True

    def _put_right(self, raw: str, learned: bool = True) -> str:
        """With the words that are remembered (words.py), but the name of a 常用语 as it is. A list that cannot be used must not cost you
        the sentence."""
        try:
            return words.right(raw, self.cfg.replacements, learned and not shortcuts.text_for(raw))
        except Exception:
            log.exception("remembered words not used")
            return raw

    def _was_said(self, text: str, raw: str) -> None:
        """Lock held."""
        self._spoken.pop(text, None)
        self._spoken[text] = raw
        while len(self._spoken) > 100:
            self._spoken.pop(next(iter(self._spoken)))

    def _as_heard(self, parts: list[str]) -> str:
        """Lock held: these sentences as they were recognized; "" when all of them were typed."""
        lines = [line for p in parts for line in p.split("\n")]
        return "\n".join(self._spoken.get(line, line) for line in lines) if any(line in self._spoken for line in lines) else ""

    def _came_back(self, heard: str, text: str) -> None:
        """What you said (text) is in the text box again, to be changed. heard: as it was recognized; "" = it was typed."""
        if heard:
            with self.lock:
                self._in_box.append((heard, text))

    def _collect(self, text: str) -> str | None:
        """Lock held. 停顿模式: the text as it is. 说完了模式: a segment without a closing clause is held and listening
        goes on (None); the closing clause sends everything held, without the clause itself."""
        if self.cfg.end_by != "phrase" or self._phrase_in(text, dictating=bool(self.held)) or (self.conversation and textmod.is_exit_phrase(text)) \
                or (not self.held and shortcuts.text_for(text)):
            return text
        rest, done = textmod.closing(text)
        if rest and not textmod.is_filler(rest):
            self.held.append(rest)
            self._was_said(rest, textmod.closing(self._spoken.get(text, text))[0])
        if not done:
            self._note(f"（听到：{rest}。说「说完了」再发）")
            self._status("听着，说「说完了」再发")
            self._listen(keep_audio=True)
            return None
        if not self.held:  # 说完了 with nothing before it
            self._note("（还没听到内容）")
            self._listen(keep_audio=True)
            return None
        whole = "\n".join(self.held)
        self.held.clear()
        return whole

    def _tts_problem(self, line: str) -> None:
        """tts thread: the online engine fell back to Kokoro (or works again). Shown, and read out: you hear the
        reason instead of a changed voice you may not notice."""
        self._note(line)
        if self.speaker is not None:
            self.speaker.say(line)

    def _online_engine(self):
        """The [tts] engine with its key, or None (Kokoro, or the key is missing: said in the window)."""
        try:
            return tts.online_engine(self.cfg)
        except ValueError as e:
            self._note(f"（{e}，先用本机声音）")
            return None

    def _on_read(self, online, text: str) -> None:
        """tts thread: an online voice has read this; the service keeps the books, for the conversation in front."""
        cny = money.reading(online.provider, text)

        def tell(line=self.client.active):
            try:
                self.client.spoke(line, online.provider, len(text), cny)
            except (OSError, RuntimeError) as e:  # ConnectionError and TimeoutError are OSErrors
                log.warning("not counted: %d characters read aloud (%s)", len(text), e)
        if cny:
            threading.Thread(target=tell, daemon=True).start()

    def _on_speech_idle(self):
        self._check_turn_finished()

    def _on_play(self, text: str):
        """Player thread: a sentence has just started to be heard."""
        self._heard_last, a = None, self.approval  # (a task's words, or a question, make themselves known right after this)
        if a is not None:
            a.passed = a.passed or time.monotonic()

    # ---------- what you say goes to the line ----------

    def _with_files(self, text: str) -> str:
        """Lock held: what waits above the text box goes with this sentence, wherever and whenever that goes."""
        return attachments.with_attachments(text, self._take_attachments())

    def _phrase_in(self, text: str, dictating: bool = False, typed: bool = False) -> str | None:
        """Lock held: the fixed phrase this is, at this moment. Some are everyday words: in the middle of what you dictate
        they are a part of it, beside files a question about those, 做到哪了 needs something that is being done, and 知道了
        something that a 定时任务 has said."""
        key = textmod.fixed_phrase(text)
        if key in ("got_it", None):
            key = "got_it" if self._for_reminder(text, typed) else None
        if (key in EVERYDAY and dictating or key in ABOUT_ANYTHING and self.attachments or key == "progress" and not self.turn_open
                or key in ("stop", "hush") and not self._to_stop(key)):
            return None
        return key

    def _to_stop(self, key: str) -> bool:
        """Lock held: is there anything for 停 (the work, the voice) or for 别念了 (the voice)?"""
        aloud = self._cut_by_this or self.speaker is not None and not self.speaker.idle()
        return aloud or self.turn_open and (key == "stop" or self._heard_aloud())

    def _stop_or_hush(self, key: str) -> None:
        """Lock held: 停 is the talk key's 打断; 别念了 ends only the reading of this answer."""
        if key == "stop" and self.turn_open:
            self._stop_turn("打断")
            threading.Thread(target=self._safe, args=(self.client.interrupt, self.client.active), daemon=True).start()
            return
        self._no_news()
        self.speaker.stop()
        self._not_aloud = self.turn_open
        if not self.turn_open:
            self._after_turn()

    def _route(self, text: str, typed: bool = False) -> Sending | None:
        """Lock held: what you said or typed. A fixed phrase, the queue while a turn is open, or a new turn; the
        message the caller must send (_say, outside the lock), else None."""
        self._looked_at()
        if typed and self._in_box:  # misheard words that you have put right there are remembered
            heard, back = map("\n".join, zip(*self._in_box))
            threading.Thread(target=self._safe, args=(self.client.learn_words, heard, text, back), daemon=True, name="learn-words").start()
            self._in_box = []
            if heard.count("\n") == text.count("\n"):  # it is what you said all the same: the next word can be put right in it
                for was, line in zip(heard.split("\n"), text.split("\n")):
                    if words.still(was, line):
                        self._was_said(line, was)
        text = shortcuts.text_for(text) or text  # the name of a 常用语 stands for all of it
        key, self._cut_by_this = self._phrase_in(text, typed=typed), False
        if key in ("stop", "hush"):
            self._line("你", text)
            self._stop_or_hush(key)
            return None
        if key == "got_it":
            self._line("你", text)
            self._got_it(typed)
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "cancel_queue":
            self._line("你", text)
            self._cancel_queue()
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "open_access":  # a window action (the 你 line opens the access page); nothing for the daemon
            self._line("你", text)
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "open_board":  # also a window action: the board window is its own process
            self._line("你", text)
            self.ui_q.put(("call", self._open_board))
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "undo_update":  # back to the version before the last update: the window asks, then does it
            self._line("你", text)
            self.ui_q.put(("call", self._settings_undo_update))
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "attach_clipboard":  # the clipboard: a window action, said back by the window
            self._line("你", text)
            self.ui_q.put(("call", lambda: self._attach_from_clipboard(spoken=True)))
            if not self.turn_open:
                self._after_turn()
            return None
        if key in ("end_by_phrase", "end_by_pause"):  # a window setting, said back; held words go out when the mode ends
            self._line("你", text)
            said = self._set_end_by("phrase" if key == "end_by_phrase" else "pause")
            self.speaker.say(said)
            if key == "end_by_pause" and self.held and not self.turn_open:
                text, self.held = "\n".join(self.held), []
                self._line("你", text)
                return self._begin_turn([self._with_files(text)], drop_reading=False)
            if not self.turn_open:
                self._after_turn()
            return None
        if key in ("read_aloud_on", "read_aloud_off", "notify_on", "notify_off", "live_text_on", "live_text_off"):  # a window setting, said back while it is still read out
            self._line("你", text)
            what, _, on = key.rpartition("_")
            self._say_back(getattr(self, f"_set_{what}")(on == "on"))
            if not self.turn_open:
                self._after_turn()
            return None
        if key in ("new_chat", "rollback_files", "put_back_files", "bring_back_files"):
            self._line("你", text)
            what = {"rollback_files": "edits", "put_back_files": "moves", "bring_back_files": "deleted"}
            threading.Thread(target=self._new_chat if key == "new_chat" else lambda: self._rollback_files(what[key]), daemon=True).start()
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "ask_again":
            self._line("你", text)
            for a in self.asks.values():
                a.heard = False
            if not self.asks:
                self._say_back("没有要你回答的。")
            if not self.turn_open:
                self._after_turn()
            return None
        if key == "rewind_last":  # like 从这里重来 on your last sentence: it may ask about files and restart the line
            self._line("你", text)
            self._start_rewind(self.client.active, "", steps=1)
            if not self.turn_open:
                self._after_turn()
            return None
        if key:
            self._line("你", text)
            threading.Thread(target=self._phrase, args=(key,), daemon=True).start()
            if not self.turn_open:
                self._after_turn()
            return None
        if self.conversation and textmod.is_exit_phrase(text):
            self._line("你", text)
            self._exit_conversation()
            self.speaker.say("好的。")
            return None
        if not typed:
            self._in_box = []  # you have said it again, or gone on: what you type now is something else
        if self.turn_open or self._rewinding:  # after the answer, or after the rewind (the line is restarting)
            self.queued.append(self._with_files(text))
            if self.turn_open and not self._rewinding and textmod.plan_words(text) == "first":  # 先别动手: at once, as with 马上发
                threading.Thread(target=self._on_send_now, daemon=True).start()
                return None
            self._line("你", f"（排队）{text}")
            if not self.turn_open:
                self._after_turn()
            return None
        self.queued.append(self._with_files(text))  # anything still waiting from a rewind goes first, in the same turn
        self._line("你", text)
        return self._begin_turn(self._next_out())

    def _after_turn(self):
        """Lock held: nothing in flight, go back to listening / idle. (While a question has the voice, _let_go does.)"""
        if self.approval is not None:
            return
        if self.conversation:
            self._listen(keep_audio=True)
        else:
            self.state = IDLE
            self._status("空闲")

    def _begin_turn(self, parts: list[str] | None = None, drop_reading: bool = True, line: str = "") -> Sending:
        """Lock held: open a turn on the active line (or on this one), with these sentences; the caller sends the result (_say).
        Whatever of the last reply is still being read out is dropped (it stays on screen): the reading starts again
        with the new reply, not behind the old one. drop_reading False: the caller has just said something (an error, a
        rewind's result) that must be heard first."""
        parts = parts or []
        out = outgoing(line or self.client.active, [p for p in parts if p != GO_ON] or parts)
        out = out._replace(heard=self._as_heard(out.parts))
        self._hush()  # a question of another conversation: its card waits
        self.splitter = textmod.SentenceSplitter()
        self.reply = ""
        self.turn_open, self._turn_id, self._not_aloud, self._heard_last = True, out.turn, False, None
        self.state = BUSY
        if self.speaker is not None:
            if drop_reading:
                self.speaker.stop()
            self.speaker.warm()
        self._status("思考中…")
        self._line("Claude", "")
        return out

    def _say(self, out: Sending) -> None:
        """Send a message to its line, which may take the service a while."""
        if out.files:
            self._note(attachments.describe(out.files))
        try:
            r = self.client.say(out.line, attachments.with_attachments(out.text, out.files), out.turn, **({"heard": out.heard} if out.heard else {}))
        except Exception as e:
            log.warning("say failed: %s", e)
            self._say_failed(out, f"没发出去：{e}", "后台服务没有回应。")
            return
        if r.get("ok") is False:  # e.g. the line is restarting after a rewind
            why = str(r.get("message") or "没发出去")
            self._say_failed(out, why, why)
            return
        turn = str(r.get("turn") or out.turn)
        with self.lock:
            if self._turn_id == out.turn:
                self._turn_id = turn
        self._went_out(out, turn)

    def _went_out(self, out: Sending, turn: str) -> None:
        self.ui_q.put(("call", lambda: self._mark_turn(out.line, turn, out.parts)))  # after its 你 line in the UI queue

    def _say_failed(self, out: Sending, why: str, spoken: str) -> None:
        """A late failure (a reply that took long) must not close a newer turn opened meanwhile."""
        with self.lock:
            if out.line == self.client.active:
                self._files_back(out.files)
            if out.turn != self._turn_id:  # you have said something since, or stopped it
                self._note(f"（{why}）" if "没有发出去" in why else f"（前面那句没有发出去：{why.removeprefix('没发出去：')}）")
                return
            self._note(f"（{why}）")
            self.speaker.say(spoken)
            self.turn_open, self._turn_id = False, ""
            self._after_turn()
        self._send_queued()

    def _files_back(self, files: list[str]) -> None:
        """Lock held: the files of a sentence that does not go out wait above the text box again."""
        back = [f for f in files if f not in self.attachments]
        if back:
            self.attachments[:0] = back
            self.ui_q.put(("call", self._refresh_attach_row))

    def _words_back(self, parts: list[str]) -> None:
        """What was waiting to go out and cannot any more goes back into the text box, its files above it."""
        out = outgoing("", parts)
        with self.lock:
            self._files_back(out.files)
            self._came_back(self._as_heard(out.parts), out.text)
        self._to_box(out.text)

    def _to_box(self, text: str) -> None:
        self.ui_q.put(("call", lambda: self.typebox.put(text) or self._note(f"（没有发出去：{text}）")))

    def _send_text(self, text: str) -> tuple[bool, str]:
        """Send a sentence to the active line as if it had been recognised (the settings pages use it).
        Returns (sent, why not) — why in the words the page shows."""
        with self.lock:
            if not self.ready or self.daemon_gone:
                return False, "后台服务未连接"
            if self.state not in (IDLE, LISTENING) or self.turn_open:
                return False, "正在回答，请稍后再试"
            self._line("你", text)
            out = self._begin_turn([text])
        threading.Thread(target=self._say, args=(out,), daemon=True).start()
        return True, ""

    def _words_waiting(self) -> dict[str, str]:
        """Lock held: line -> its turn that your words wait for."""
        if self.approval is not None and not self.approval.front:  # they go out after this question of another conversation:
            return {}  # until then the work goes on
        return {self.client.active: self._turn_id} if self.queued and self.turn_open and self._turn_id else {}

    def _tick_words(self) -> None:
        """Tells the lines when words begin or cease to wait: DeepSeek, Kimi and GPT take them after the step they are at."""
        with self.lock:
            now, told = self._words_waiting(), self._told_waiting
            news = {line: now.get(line, "") for line in {*now, *told} if now.get(line, "") != told.get(line, "")}
            self._told_waiting = now
        for line, turn in news.items():
            threading.Thread(target=self._safe, args=(self.client.words_wait, line, turn), daemon=True, name="words-wait").start()

    def _stopped_behind(self, line: str) -> None:
        """A conversation you have left ended its turn for your words, and they were dropped when you left."""
        threading.Thread(target=self._say, args=(outgoing(line, [GO_ON]),), daemon=True).start()

    def _next_out(self) -> list[str]:
        """Lock held: what goes out now of the sentences that wait, as one turn: all of them, but what the program does itself (转成文字) apart from what
        is for the model. The others go when that is done."""
        n = transcripts.together(self.queued)
        out, self.queued[:n] = self.queued[:n], []
        return out

    def _send_queued(self) -> None:
        """What you said or typed while a rewind ran goes out now, as one turn."""
        with self.lock:
            if not self.queued or self.turn_open or self._rewinding or self._gone() or self.state in (RECORDING, APPROVING):
                return
            out = self._begin_turn(self._next_out(), drop_reading=False)  # the rewind's or the card's spoken result comes first
        threading.Thread(target=self._say, args=(out,), daemon=True).start()

    def _phrase(self, key: str):
        try:
            r = self.client.phrase(key)
        except Exception as e:
            log.warning("phrase failed: %s", e)
            self._note(f"（{e}）")
            return
        self._say_back(r.get("spoken") or r.get("message") or "")

    def _say_back(self, text: str) -> None:
        if text:
            self._note(text)
            self.speaker.say(text)

    def _new_chat(self) -> None:
        """新对话: an empty conversation, in front."""
        try:
            r = self.client.create_chat(title=NEW_CHAT)
        except Exception as e:
            r = {"ok": False, "message": str(e)}
        self._say_back("新对话开好了。" if r.get("ok") else str(r.get("message") or "新对话没有开成。"))

    def _rollback_files(self, what: str) -> None:
        """改回文件 (what: edits), 放回原处 (moves), 把删掉的文件拿回来 (deleted): the last of it in this conversation goes back to what it was; the service asks
        first where that takes something away, or where something else was done since."""
        try:
            r = self.client.rollback_diffs(self.client.active, what=what)
        except Exception as e:
            r = {"message": str(e)}
        self._say_back(str(r.get("message") or "文件改回去了。"))

    def _start_rewind(self, line: str, text: str, **which) -> None:
        """which: turn=… (that sentence and after) or steps=… (the last ones). On its own thread: the service may ask
        about files and restarts the line."""
        fn = getattr(self.client, "rewind", None)
        if fn is None or not self.ready or self.daemon_gone:
            self._note("（后台服务未连接，不能撤回）" if fn is not None else "（后台服务版本过旧，不能撤回）")
            return
        if self._rewinding:
            self._note("（上一次撤回还没完成）")
            if self.speaker is not None:
                self.speaker.say("上一次撤回还没完成。")
            return
        self._rewinding = True

        def go():
            try:
                r = fn(line=line, **which)
            except Exception as e:
                r = {"ok": False, "message": f"没能撤回：{e}"}
            if r.get("ok"):
                self._came_back(str(r.get("heard") or ""), str(r.get("text") or ""))
            here = True
            if r.get("ok") and line and line != self.client.active:
                with self.lock:  # a turn or a queue on the line in front stays there
                    here = not self.turn_open and not self.queued
                if here:
                    try:
                        self.client.switch(line)  # the corrected sentence goes to the line it was taken from
                    except Exception as e:
                        log.warning("switch after rewind failed: %s", e)
                        here = False
            self.ui_q.put(("call", lambda: self._rewound_here(r, text, here)))
        threading.Thread(target=go, daemon=True, name="rewind").start()

    # ---------- events from the service (reader thread: keep it quick) ----------

    def _on_event(self, kind: str, data: dict) -> None:
        """Everything the service sends arrives here."""
        try:
            self._tell(kind, data)
        except Exception:
            log.exception("notification")
        self._on_daemon(kind, data)

    def _heard_aloud(self) -> bool:
        """Whether questions and answers are read out: the voice is loaded, and 朗读 is on."""
        return self.speaker is not None and not isinstance(self.speaker, Silence) and not self.speaker.quiet

    def _on_daemon(self, kind: str, data: dict):
        if kind == "ask":
            self._on_ask(data)
            return
        if kind in ("remind", "remind_over", "task_over", "tasks_changed"):
            self._on_task(kind, data)
            return
        if kind == "ask_closed":
            self._withdraw_ask(str(data.get("request") or ""))
            return
        if kind == "request":
            threading.Thread(target=self._handle_request, args=(data,), daemon=True).start()
            return
        if kind == "notice":
            text = data.get("text", "")
            if text:
                self._note(text)
                self.speaker.say(text)
            return
        if kind == "job":
            self._note(f"后台任务 {data.get('job')}：{data.get('state')} {data.get('note', '')}".strip())
            return
        if kind == "board":  # a line wants to look at its board, and no window shows it: open one
            if data.get("want") == "look":
                self._note("（它想看白板：打开了）")
                self.ui_q.put(("call", lambda: self._open_board(str(data.get("line") or ""))))
            return
        if kind == "allowed":
            if data.get("line") == self.client.active:
                self._note(f"（以后不问：{data.get('name')}）")
            return
        if kind == "line":
            self._on_line(data)
            return
        if kind == "transparent":
            self.ui_q.put(("call", lambda: self._show_transparent(bool(data.get("on")))))
            return
        if kind == "awake":
            self.ui_q.put(("call", lambda: self._show_keep_awake(bool(data.get("on")))))
            return
        if kind == "usage":  # after each turn: the line under the reply (the line in front only)
            if data.get("turn") and data.get("line") in (None, "", self.client.active):  # (no turn: the service's own work, or a closing)
                self._note("· 本轮用量：" + usage_view.turn_line(data))
            self._usage_changed()
            return
        if kind in ("limits", "balance", "spent"):
            self._usage_changed()
            return
        if kind == "word":  # learned from what you have put right (kept), or it is for you to say
            if data.get("kept"):
                self._note(f"（{data.get('message')}）")
            return
        if kind in ("thought", "memory", "goto", "shortcuts", "words", "own", "chats_changed"):  # for the page (workbench)
            return
        if kind == "delivery":  # what the work has come to; its turn is over
            if data.get("note") and data.get("line") == self.client.active:
                self.ui_q.put(("call", lambda: self._insert_delivery(data)))
            return
        if kind == "relay_waiting":
            self._relays_waiting.add(self._relay_key(data))
            return
        if kind == "relay_done":
            self._relays_waiting.discard(self._relay_key(data))
            return
        if kind == "relay_reply":  # another Claude session answering what you sent it: shown and read out, never obeyed
            self._relays_waiting.discard(self._relay_key(data))
            who, text = str(data.get("to") or "另一个会话"), str(data.get("text") or "").strip()
            partial = data.get("done") is False  # the wait ended while it was still answering: only what it had said
            if text:
                label = f"{who} · 未完" if partial else who
                self.ui_q.put(("call", lambda: self._insert_labelled("claude", label, text)))
                splitter = textmod.SentenceSplitter()
                for i, s in enumerate(splitter.feed(text) + splitter.flush()):
                    self.speaker.say((f"{who}还没说完，到现在的回复：{s}" if partial else f"{who}回复：{s}") if i == 0 else s)
            return
        if kind == "rewound":
            said = " ".join(str(data.get("text") or "").split())
            self._note(f"—— 撤回到「{said[:20] + ('…' if len(said) > 20 else '')}」之前 ——" if said else "—— 撤回了 ——")
            return
        if kind == "bye":
            with self.lock:
                if self.daemon_gone:  # the client adds its own bye after the service's: one is enough
                    log.info("second bye ignored: %s", data.get("reason", ""))
                    return
                self.daemon_gone = data.get("reason", "") or "后台服务的连接断了"
                self.served_until = float(data.get("done_until") or time.time())
                self.turn_open, self._turn_id = False, ""
                self.splitter = None
                waiting = self._still_waiting()
                self._forget_asks()
                self.conversation = False
                self.state = IDLE
            if self._quit_requested or data.get("restart") or self.by_alarm:  # 退出, or a new version is about to start (self_dev);
                # and nobody is there to open a window again that has lost its service (or that you have opened another one beside)
                self.ui_q.put(("call", self.quit))
                return
            self._status("后台服务已关掉" if "已关闭" in self.daemon_gone else "后台服务断开")
            self._note(f"后台服务断开了：{self.daemon_gone}。请重启程序。")
            if waiting:
                self._words_back(waiting)
            audio.tone("error")
            return
        if data.get("line") and data.get("line") != self.client.active:
            if data.get("goes_on"):
                self._stopped_behind(str(data["line"]))
            return  # another line's chatter goes to its mailbox in the daemon
        out, turn = None, str(data.get("turn") or "")
        with self.lock:
            if not self.turn_open or (turn and self._turn_id and turn != self._turn_id):
                if kind == "done" and data.get("said"):
                    self._stopped_at(str(data["said"]))
                return  # a turn we stopped (its end may come after the next one was opened), or one we did not start
            if kind == "text":
                delta = data.get("text", "")
                self._append(delta)
                self.reply += delta
                for s in self.splitter.feed(delta):
                    if self.cut or self._not_aloud:  # you are talking over it: its voice was cut, and stays cut until you finish
                        continue  # (shown, not read; your words start the next turn, which reads from there)
                    self._status("在说…")
                    self.speaker.say(s)
            elif kind == "writing":  # a long tool call still being written: say so, or it looks stopped
                if data.get("done"):
                    self._status("思考中…")
                else:
                    self._status(f"正在写…（{int(data.get('chars') or 0)} 字）")
            elif kind == "tool":
                log.info("tool: %s %s", data.get("name"), str(data.get("detail", ""))[:200])
                if is_desktop_tool(str(data.get("name", ""))):
                    self.ui_q.put(("call", self._step_aside))
                self._status(tool_word(str(data.get("name", ""))))
                item = dict(data)
                self.ui_q.put(("call", lambda it=item: self._record_tool_event(it)))
                self._note(f"· {'' if data.get('name') in todos.TOOLS else str(data.get('name')) + ' '}{str(data.get('detail', ''))[:80]}")
            elif kind == "progress":  # of a recording that is made into text
                self._status(f"正在转文字 {data.get('text') or ''}".rstrip() + ("" if data.get("text") else "…"))
            elif kind == "tool_result":
                item = dict(data)
                self.ui_q.put(("call", lambda it=item: self._record_tool_result(it)))
            elif kind == "todos":
                self._show_todos(data)
            elif kind == "diff":
                item = dict(data)
                self.ui_q.put(("call", lambda it=item: self._insert_diff_notice(it)))
            elif kind == "minutes":  # (not read out: what the answer says of them is)
                item = dict(data)
                self.ui_q.put(("call", lambda it=item: self._insert_minutes(it)))
            elif kind == "done":
                self.turn_open, self._turn_id, self._read_live = False, "", turn
                status = data.get("status", "ok")
                log.info("claude (%s): %s", status, self.reply.replace("\n", " ")[:2000])
                # words waiting: the rest of this reply is shown, not read, and the next turn opens now. (Not over a
                # question: _let_go sends them after it; nor over a recording: they go out with what it says.)
                if data.get("goes_on") and not self.queued:
                    self.queued.append(GO_ON)
                queued_go = bool(self.queued) and self.state not in (APPROVING, RECORDING)
                if queued_go:
                    self.speaker.stop()
                if status == "ok" and self.splitter and not queued_go and not self._not_aloud:
                    for s in self.splitter.flush():
                        self.speaker.say(s)
                elif status == "error":
                    why = str(data.get("last") or "")
                    if not why or why not in self.reply:  # (a refusal has been shown and read as part of the answer)
                        self._note(f"出错：{why}")
                    audio.tone("error")
                    self.speaker.say("这一轮出错了，看一下屏幕。")
                self.splitter = None
                if queued_go:
                    out = self._begin_turn(self._next_out(), drop_reading=False, line=str(data.get("line") or ""))
        if out:
            threading.Thread(target=self._say, args=(out,), daemon=True).start()
        else:
            self._check_turn_finished()

    def _stopped_at(self, said: str) -> None:
        """转到 23:10。说「继续」接着转: what the program was at when you stopped it. (Its turn is closed here since.)"""
        self._note(said)

    def _show_todos(self, data: dict) -> None:
        """The step of its list it is at now (todos.py)."""
        if data.get("now"):
            self._status(str(data["now"]))

    def _still_waiting(self) -> list[str]:
        """Lock held: the sentences that have not gone out, taken off the queue."""
        waiting, self.queued, self.held = self.queued + self.held, [], []
        return waiting

    def _on_line(self, data: dict):
        self.lines[data["line"]] = data
        if data.get("active"):
            with self.lock:
                if self.turn_open and getattr(self, "turn_line", None) not in (None, data["line"]):
                    self.turn_open, self._turn_id = False, ""  # the switchboard moved us while the old line was still talking
                    self.splitter = None
                    if self.queued:  # said for the old line: it must not go to this one
                        self._note(f"（撤销了排队的 {len(self.queued)} 句：换了线）")
                        self.queued.clear()
                if getattr(self, "turn_line", None) != data["line"]:
                    for a in self.asks.values():  # you have come to the conversation it belongs to
                        a.heard = a.heard and (a.line != data["line"] or a is self.approval)
                self.turn_line = data["line"]
            self._check_turn_finished()
        self._refresh_lines()

    def _refresh_lines(self):
        active = self.client.active
        name = self.lines.get(active, {}).get("name", active or "")
        self.ui_q.put(("lines", dict(self.lines), active, name))

    # ---------- what the window shows ----------

    def _status(self, s: str):
        self.ui_q.put(("status", s))

    def _line(self, who: str, s: str):
        self.ui_q.put(("line", who, s))

    def _append(self, s: str):
        self.ui_q.put(("append", s))

    def _note(self, s: str):
        self.ui_q.put(("note", s))

    def _focus_back(self) -> None:
        """A click on the window's 可以 took the focus from the window you were typing in: give it back."""
