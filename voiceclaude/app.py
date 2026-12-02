"""The front end: hotkey, microphone, recogniser, speaker and the window, talking to the background service
through DaemonClient (see docs/protocol.md). Lines, Claude processes and tools live in the daemon."""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
import ctypes
import tkinter as tk
from tkinter import ttk

import numpy as np

from . import attachments, audio, board_window, config, overlay as overlaymod, paths, pet as petmod, pet_packs, standby, testing, tts, usage_view, wake, text as textmod
ICON = config.ROOT / "voiceclaude" / "assets" / "voice-claude.ico"  # Cadence, the mascot (docs/mascot)
from .app_quit import (APPROVING, BUSY, IDLE, LISTENING, RECORDING, STANDBY_QUIT_WORDS, QuitMixin, ask_ok, ask_standby,  # noqa: F401
                       standby_choice)
from .app_attachments import AttachmentsMixin
from .app_requests import RequestsMixin
from .asr import Recognizer
from .client import DaemonClient
from .config import Config, missing_models
from .hotkey import HotkeyListener
from .tts import Speaker
from .ui_settings_page import CONFIG_CAPTION, FONT_MAX, FONT_MIN, SettingsPageMixin  # noqa: F401
from .ui_theme import (BAND_COLORS, COLORS, STATES, Theme, ask_title, band_for, classify_status, fit_hint, hint_for,
                       is_desktop_tool, status_display, tool_word)
from .ui_transcript import KEY_NAMES, TranscriptMixin, key_name  # noqa: F401
from .ui_widgets import BackToLatest, DockedCard, LineChip, LinePanel, StateOrb, TypeBox, flat_button, place_button, style_button

log = logging.getLogger(__name__)


def foreground_outside(root) -> int:
    """The window in front, unless it is this one (then 0). Windows only; never under the test runner."""
    if os.name != "nt" or testing.under_test_runner():
        return 0
    try:
        u = ctypes.windll.user32
        fg = u.GetForegroundWindow()
        own = int(root.wm_frame(), 16)
        return 0 if not fg or fg == own or u.GetAncestor(fg, 2) == own else int(fg)  # 2 = GA_ROOT
    except Exception:
        return 0


def missing_note(name: str) -> str:
    """After a device line: the configured device was not there at startup, so the system default plays."""
    return f"（没找到「{name}」，用系统默认）" if name else ""


def bring_back(hwnd: int) -> None:
    """Give the focus back to a window this one took it from (allowed: this window is in front right now)."""
    if hwnd and os.name == "nt" and not testing.under_test_runner():
        try:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            log.debug("could not bring the window back", exc_info=True)

FONT = "Microsoft YaHei UI"


class App(SettingsPageMixin, RequestsMixin, QuitMixin, TranscriptMixin, AttachmentsMixin):
    def __init__(self, cfg: Config, woken: bool = False, from_standby: bool = False):
        self.cfg = cfg
        self.woken = woken  # started by the wake word: listen as soon as it is ready
        self.from_standby = from_standby  # go back to standby after cfg.wake_idle_minutes idle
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
        self.queued: list[str] = []  # what you said while the line was busy; sent after its `done`
        self._init_attachments()  # files and pictures waiting to go out with the next turn (app_attachments.py)
        self.transcribing = 0  # utterances handed to ASR whose text has not been handled yet
        self.muted = False  # microphone chunks are dropped (you went to watch a video)
        self.record_buf: list[np.ndarray] = []
        self.record_started = 0.0
        self.cut = False  # Claude's voice was cut because you kept talking
        self.ready = False
        self.daemon_gone = ""
        self.font_size = cfg.font_size
        self.approval: dict | None = None  # the question being asked right now
        self.lines: dict[str, dict] = {}
        self.audio_q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self.client = DaemonClient(self._on_daemon)
        self.recognizer: Recognizer | None = None
        self.speaker: Speaker | None = None
        self.player: audio.Player | None = None
        self.endpointer: audio.Endpointer | None = None
        self.held: list[str] = []  # 说完了模式: what you said so far, sent together once a closing clause comes
        self.answer_endpointer: audio.Endpointer | None = None
        self.mic: audio.Microphone | None = None
        self.hotkey: HotkeyListener | None = None
        self.send_hotkey: HotkeyListener | None = None
        self.done_event = threading.Event()  # set whenever a `done` for the active line arrives
        self._quit_requested = False  # 退出 voice-claude was chosen: the service's bye closes the window
        self.transparent = False  # 通透模式, as the service reports it (hello reply, 'transparent' events)
        self._fg_before_card = 0  # the window in front when a request card opened (a click on 可以 gives it back)
        self._turns: dict[str, tuple[str, str, str]] = {}  # transcript tag -> (line, turn id, text) of a sent message
        self._rewinding = False  # a rewind is on its way (the service may be asking about files, then restarting)
        self._turn_seq = 0  # counts turns opened, so a late reply to an old one leaves the newest alone
        self._new_players = 0  # fresh players given in a row because the sound card stopped taking audio
        self._stuck_player = None  # the stuck player kept once no new one was left to give
        self._stuck_progress = 0.0  # its progress_at then: if it moves, it played again
        self.usage_snapshot: dict | None = None  # the service's "usage" reply, shown on the settings page
        self._closing = False  # quit() ran: the UI loop must not reschedule itself

    # ---------- startup / shutdown ----------

    def run(self):
        self._build_window()
        self._set_icon()
        threading.Thread(target=self._load, daemon=True, name="load").start()
        self.root.after(50, self._drain_ui)
        self.root.mainloop()

    def _set_icon(self):
        """The taskbar and title bar show the mascot. After the window is built: setting the icon realises the window,
        and a bar measured before its size was set would shrink its buttons."""
        try:
            self.root.iconbitmap(str(ICON))
        except tk.TclError:
            log.warning("window icon not set: %s", ICON)

    def _load(self):
        try:
            missing = missing_models()
            if missing:
                raise FileNotFoundError("缺少语音模型：" + "、".join(missing) + "。" + paths.repair_hint() + "，下载模型。")
            self._status("正在加载语音模型…")
            self.player = audio.Player(self.cfg.speaker, fallback=True)
            audio.OUTPUT_DEVICE = self.player.device
            self.speaker = Speaker(self.cfg.voice, self.cfg.speed, self.player, self._on_speech_idle,
                                   online=self._online_engine(), on_problem=self._tts_problem, on_play=self._on_play)
            self.recognizer = Recognizer(self.cfg.replacements)
            gate = dict(min_level=self.cfg.min_level, level_ratio=self.cfg.level_ratio)
            self.endpointer = audio.Endpointer(self.cfg.silence_seconds, **gate)
            self.answer_endpointer = audio.Endpointer(0.8, min_speech=0.15, **gate)  # 可以 / 不行: one or two words
            self.spotter = self._load_spotter()
            self.mic = audio.Microphone(self.cfg.microphone, self.audio_q.put, fallback=True)
            self.mic.start()
            threading.Thread(target=self._audio_worker, daemon=True, name="audio").start()
            self._status("正在连接后台服务…")
            info = self._connect()
            self.ui_q.put(("call", lambda: self._show_transparent(bool(info.get("transparent")))))
            for line in info.get("lines", []):
                self.lines[line["line"]] = line
            self._refresh_lines()
            for j in info.get("jobs", []) or []:  # recovered after a restart: the idle check and 退出 must see them
                if j.get("job") and j.get("state") == "running":
                    self.jobs.setdefault(str(j["job"]), {"id": str(j["job"]), "state": "running", "note": str(j.get("note") or ""),
                                                         "started": time.time()})
            if not os.environ.get("VOICECLAUDE_NO_HOTKEY"):
                self.hotkey = HotkeyListener(self.cfg.hotkey, self.cfg.double_tap_seconds, self._on_tap, self._on_double,
                                             self._on_hold, self.cfg.hold_seconds)
                self.hotkey.start()
                if self.cfg.send_key:
                    # single tap (reported after the double-tap window) = mute / unmute; double tap = send the queue now
                    self.send_hotkey = HotkeyListener(self.cfg.send_key, self.cfg.double_tap_seconds, self._toggle_mute,
                                                      self._on_send_now, delay_tap=True)
                    self.send_hotkey.start()
            self.ready = True
            self._status("空闲")
            self.ui_q.put(("devices", self.mic.name, self.player.name))
            self._note(f"· 麦克风：{self.mic.name}" + missing_note(self.mic.missing))
            self._note(f"· 扬声器：{self.player.name}" + missing_note(self.player.missing))  # the port is in the log only
            self._greet()
        except Exception as e:
            log.exception("startup failed")
            self._status("启动失败")
            self._note(f"启动失败：{e}")
            audio.tone("error")

    def _greet(self):
        if self.woken:  # the wake word brought the window up: what you say next is the request, after the greeting
            self._listen_when_quiet = True
        else:
            self.speaker.say("准备好了。")  # if you can't hear this, check the speaker line above / config.toml

    def _idle_chunk(self, chunk) -> None:
        """Lock held, state IDLE: the wake word starts listening, like a double tap without staying in conversation."""
        if self.endpointer is not None:
            self.endpointer.observe(chunk)  # the room's noise level, known before the first listen
        if self.spotter is not None and self.ready and self.spotter.feed(chunk):
            log.info("wake word heard")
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

    def _connect(self) -> dict:
        """Separate so a test harness can point the app at its own daemon."""
        return self.client.connect()

    def _close_window(self):
        """The window's × quits like 退出 voice-claude: the service and its lines stop too (asking first when a line
        is answering or a background job runs)."""
        log.info("window closed with ×")
        self._request_quit()

    def quit(self):
        self._closing = True
        try:
            self._close_drop_target()
            if self.hotkey:
                self.hotkey.stop()
            if self.send_hotkey:
                self.send_hotkey.stop()
            if self.mic:
                self.mic.stop()
            if self.speaker:
                self.speaker.stop()
            self.client.close()  # the daemon and its lines keep running
            try:
                board_window.close_all()  # the boards are the window's: they go with it
            except Exception:
                log.warning("board windows not closed", exc_info=True)
        finally:
            self.root.destroy()

    # ---------- hotkey / buttons ----------

    def _on_tap(self):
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
                self._resolve_approval(False)
            elif self.state == BUSY:
                if self.queued:
                    self._cancel_queue()  # first tap: only drop what is waiting; the line keeps working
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
            elif self.state in (BUSY, APPROVING):
                self._stop_turn("打断")
                threading.Thread(target=self._safe, args=(self.client.interrupt, self.client.active), daemon=True).start()
            self.conversation = True
            self._note("—— 连续对话开始 ——")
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
            text = "\n".join(self.queued)
            self.queued.clear()
            had_turn = self.turn_open
            self.done_event.clear()
            self._stop_turn("马上发排队的话")
        threading.Thread(target=self._send_now, args=(text, had_turn), daemon=True).start()

    def _send_now(self, text: str, had_turn: bool):
        if had_turn:
            self._safe(self.client.interrupt, self.client.active)
            self.done_event.wait(3)  # let the interrupted turn's `done` land before opening the next one
        with self.lock:
            if self._gone():
                return
            self._line("你", text)
            self._begin_turn()
        self._say(text)

    def _toggle_mute(self, via: str = "key"):
        """The send key's single tap and the 静音 button. During a yes/no request both mean 可以 (the talk key and
        the left button mean 不行)."""
        with self.lock:
            if not self.ready:
                return
            if self.state == APPROVING and self.approval is not None and self.approval.get("kind") == "approve":
                if via == "button":  # the click moved the focus here; typing must go back into the window you heard
                    bring_back(self._fg_before_card)
                self._resolve_approval(True, via=via)
                return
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
            fn(*args)
        except Exception as e:
            log.warning("%s failed: %s", getattr(fn, "__name__", fn), e)
            self._note(f"（{e}）")

    # ---------- state changes (call with lock held) ----------

    def _gone(self) -> bool:
        if self.daemon_gone:
            self._note(f"后台服务断开了：{self.daemon_gone}。请重启程序。")
            audio.tone("error")
        return bool(self.daemon_gone)

    def _start_recording(self):
        self.record_buf = []
        self.record_started = time.monotonic()
        self.conversation = False
        self.state = RECORDING
        self._status("录音中…")
        audio.tone("listen")

    def _listen(self, keep_audio: bool = False):
        """Start listening. keep_audio=True keeps what the mic already caught (you started talking while
        Claude was finishing its last sentence) instead of throwing it away."""
        if not keep_audio:
            self.endpointer.reset()
        self.player.duck(False)
        self.cut = False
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

    def _stop_turn(self, why: str):
        """Drop speech, the queue and the open turn locally; the caller tells the daemon."""
        self.splitter = None
        self.turn_open = False
        self.queued.clear()
        self._resolve_approval(False)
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
            if self.state != BUSY or self.turn_open or not self.speaker.idle():
                return
            self._turn_over()

    MAX_NEW_PLAYERS = 3  # hangs in a row that get a fresh player (each given-up one leaves a blocked thread)

    def _end_stuck_turn(self):
        """Speech has not moved for a minute of the PC being awake (the sound card stopped taking audio), whatever is
        being said: a reply, the greeting, a notice, a card's question. Speech goes on through a new player and the
        stuck one is given up; a reply that was all there also ends its turn. Otherwise the speaker's on_idle never
        comes: the window stays busy for good (and never goes back to standby), and on speakers a card cannot be
        answered by voice."""
        with self.lock:
            # a card waits only 60 s for its answer: its question must be heard well before that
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
                if self.state == APPROVING and self.approval:  # the card's question, dropped above, again
                    self.speaker.say(self.approval.get("question", ""))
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

    # ---------- audio ----------

    def _audio_worker(self):
        while True:
            chunk = self.audio_q.get()
            self.ui_q.put(("level", 0.0 if self.muted else float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0))
            if self.muted:
                continue
            with self.lock:
                state, conv = self.state, self.conversation
                if state == RECORDING:
                    self.record_buf.append(chunk)
                    continue
                if state == IDLE:
                    self._idle_chunk(chunk)
                    continue
                if state == LISTENING:
                    utt = self.endpointer.feed(chunk)
                    if utt is not None:
                        self.state = BUSY
                        audio.tone("think")
                        self._start_utterance(utt)
                    continue
                if state == APPROVING:
                    if not self.cfg.barge_in and not self.speaker.idle():
                        self.answer_endpointer.reset()  # on speakers: don't take our own question for the answer
                        continue
                    utt = self.answer_endpointer.feed(chunk)
                    if utt is not None:
                        threading.Thread(target=self._answer, args=(utt,), daemon=True).start()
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
                        self.cut = False
                        self._start_utterance(utt)

    def _start_utterance(self, samples: np.ndarray):
        """Called with the lock held."""
        self.transcribing += 1
        threading.Thread(target=self._utterance, args=(samples,), daemon=True).start()

    def _utterance(self, samples: np.ndarray):
        try:
            self._handle_utterance(samples)
        finally:
            with self.lock:
                self.transcribing -= 1

    def _handle_utterance(self, samples: np.ndarray):
        try:
            text = self.recognizer.transcribe(samples) if len(samples) else ""
        except Exception:
            log.exception("asr failed")
            text = ""
        log.info("you: %s", text)
        send = None
        with self.lock:
            if self.state != BUSY:
                return
            if self._gone():
                self.conversation = False
                self.state = IDLE
                return
            if not text or textmod.is_filler(text):
                if self.turn_open:
                    return  # a thinking sound while Claude works
                if self.conversation or self.held:
                    self._listen(keep_audio=True)
                else:
                    self._note("（没听清）")
                    self.state = IDLE
                    self._status("空闲")
                return
            text = self._collect(text)
            if text is None:
                return
            parts = self._route(text)
        if parts:
            self._say("\n".join(parts), parts)

    def _collect(self, text: str) -> str | None:
        """Lock held. 停顿模式: the text as it is. 说完了模式: a segment without a closing clause is held and listening
        goes on (None); the closing clause sends everything held, without the clause itself."""
        if self.cfg.end_by != "phrase" or textmod.fixed_phrase(text) or (self.conversation and textmod.is_exit_phrase(text)):
            return text
        rest, done = textmod.closing(text)
        if rest and not textmod.is_filler(rest):
            self.held.append(rest)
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

    ENGINE_NAMES = {"kokoro": "本机（Kokoro）", "minimax": "MiniMax", "openai": "OpenAI", "fish": "Fish Audio"}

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

    def _route(self, text: str) -> list[str] | None:
        """Lock held: what you said or typed. A fixed phrase, the queue while a turn is open, or a new turn; the
        messages the caller must send to the line as one turn (outside the lock), else None."""
        key = textmod.fixed_phrase(text)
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
        if key and key.startswith("pet_"):  # the pet: a window action
            self._line("你", text)
            self.ui_q.put(("call", lambda: self._pet_action(key)))
            if not self.turn_open:
                self._after_turn()
            return None
        if key in ("end_by_phrase", "end_by_pause"):  # a window setting, said back; held words go out when the mode ends
            self._line("你", text)
            said = self._set_end_by("phrase" if key == "end_by_phrase" else "pause")
            self.speaker.say(said)
            if key == "end_by_pause" and self.held and not self.turn_open:
                parts, self.held = list(self.held), []
                self._line("你", "\n".join(parts))
                self._begin_turn(drop_reading=False)
                return parts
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
        if self.turn_open or self._rewinding:  # after the answer, or after the rewind (the line is restarting)
            self.queued.append(text)
            self._line("你", f"（排队）{text}")
            if not self.turn_open:
                self._after_turn()
            return None
        parts = self.queued + [text]  # anything still waiting from a rewind goes first, in the same turn
        self.queued.clear()
        self._line("你", text)
        self._begin_turn()
        return parts

    def _submit_typed(self, text: str) -> bool:
        """The text box: typed text goes where spoken text goes, and answers a request card the same way. False
        when it was not taken (not connected yet, or a recording is running); the box then keeps it."""
        text = text.strip()
        if not text:
            return False
        with self.lock:
            if not self.ready or self._gone() or self.state == RECORDING:
                return False
            log.info("you (typed): %s", text)
            if self.state == APPROVING and self.approval is not None:
                question = self.approval["kind"] == "question"
                info, box = self.card_info, self.typebox
                started, before = info.get("started", 0.0), info.get("box_text", "")
                if before or info.get("composing"):  # something was on its way into the box: clear or write over it
                    fresh = box.emptied_at > started or bool(before and before not in text)
                else:
                    fresh = box.began_at >= started + self.ANSWER_GRACE
                fresh = fresh and self.card is not None and box.typed_at > started
                if not fresh:  # a message begun before the card came up (or put there by the window): not an answer
                    if self.card is not None:
                        info["override"] = "先回答上面的问题" if question else "先回答申请：可以，还是不行？"
                        self._hint_shown = ()
                    return False
                if question:
                    self.card_info.update(heard=text, typed=True)
                    self._resolve_approval(True, text)
                    return True
                answer = textmod.typed_answer(text)
                if answer is None:  # stays in the box: most likely a message, sent once the card is answered
                    self.card_info["override"] = "输入「可以」或「不行」回答申请"
                    self._hint_shown = ()
                    return False
                self._resolve_approval(answer, via="typed", typed=text)
                return True
            parts = self._route(text)
            if parts and self.endpointer is not None:
                self.endpointer.reset()  # a sound picked up while you typed must not hold back the turn's requests
        if parts:
            threading.Thread(target=self._say, args=("\n".join(parts), parts), daemon=True).start()
        return True

    def _after_turn(self):
        """Lock held: nothing in flight, go back to listening / idle."""
        if self.conversation:
            self._listen(keep_audio=True)
        else:
            self.state = IDLE
            self._status("空闲")

    def _begin_turn(self, drop_reading: bool = True) -> bool:
        """Lock held: open a turn on the active line. Whatever of the last reply is still being read out is dropped
        (it stays on screen): the reading starts again with the new reply, not behind the old one. drop_reading
        False: the caller has just said something (an error, a rewind's result) that must be heard first."""
        self.splitter = textmod.SentenceSplitter()
        self.reply = ""
        self.turn_open = True
        self._turn_seq += 1
        self.state = BUSY
        if drop_reading and self.speaker is not None:
            self.speaker.stop()
        self._status("思考中…")
        self._line("Claude", "")
        return True

    def _say(self, text: str, parts: list[str] | None = None):
        """Send to the active line. parts: the transcript lines the message is made of (queued sentences sent
        together), for the turn id."""
        line, seq = self.client.active, self._turn_seq  # the turn _begin_turn just opened for it
        files = self._take_attachments()  # what you dropped, pasted or took from the clipboard goes with this turn
        if files:
            self._note(attachments.describe(files))
            text = attachments.with_attachments(text, files)
        try:
            r = self.client.say(line, text)
        except Exception as e:
            log.warning("say failed: %s", e)
            self._say_failed(f"（没发出去：{e}）", "后台服务没有回应。", seq)
            return
        if isinstance(r, dict) and r.get("ok") is False:  # e.g. the line is restarting after a rewind
            why = str(r.get("message") or "没发出去")
            self._say_failed(f"（{why}）", why, seq)
            return
        turn = r.get("turn") if isinstance(r, dict) else None
        if turn:  # after the 你 line itself in the UI queue
            self.ui_q.put(("call", lambda: self._mark_turn(line, str(turn), parts or [text])))

    def _say_failed(self, note: str, spoken: str, seq: int | None = None):
        """A late failure (a reply that took long) must not close a newer turn opened meanwhile."""
        with self.lock:
            if seq is not None and seq != self._turn_seq:  # you have said something since, which did go out
                self._note(f"（前面那句没有发出去：{note.strip('（）')}）")
                return
            self._note(note)
            self.speaker.say(spoken)
            self.turn_open = False
            self._after_turn()

    def _phrase(self, key: str):
        try:
            r = self.client.phrase(key)
        except Exception as e:
            log.warning("phrase failed: %s", e)
            self._note(f"（{e}）")
            return
        spoken = r.get("spoken") or r.get("message") or ""
        if spoken:
            self._note(spoken)
            self.speaker.say(spoken)

    # ---------- approvals and questions from the daemon ----------

    def _handle_ask(self, data: dict):
        """A line (or the switchboard) wants a yes/no or an answer. Runs on its own thread."""
        for _ in range(200):  # let you finish the sentence you are saying (up to 10 s)
            with self.lock:
                talking = self.state == RECORDING or (self.endpointer and self.endpointer.active)
            if not talking:
                break
            time.sleep(0.05)
        question = data.get("question", "")
        if data.get("background") or (data.get("line") and data.get("line") != self.client.active):
            question = f"后台的{data.get('line_name', '')}申请：{question}"
        yes, text = self._ask(question, data.get("detail", ""), data.get("kind", "approve"))
        try:
            self.client.answer(data["request"], yes, text)
        except Exception as e:
            log.warning("answer failed: %s", e)

    def _ask(self, question: str, detail: str, kind: str) -> tuple[bool, str]:
        """Speak the question, listen for 可以 / 不行 (or a whole sentence when kind == "question"), up to 60 s."""
        self._wait_for_your_sentence()
        with self.lock:
            if self.state in (RECORDING,) or self.approval is not None or not self.ready:
                return False, ""
            self.approval = {"event": threading.Event(), "answer": None, "text": "", "unclear": 0,
                             "kind": kind, "prev": self.state, "question": question}
            event = self.approval["event"]
            self.state = APPROVING
            self.answer_endpointer.reset()
            self.player.duck(False)
            self._status("等你回答")
            self._note(("（申请）" if kind == "approve" else "（问你）") + question + (f"\n　　{detail}" if detail else ""))
            if self.pet is not None:
                self.ui_q.put(("call", lambda: self.pet.on_ask(question, kind)))
            self.speaker.say(question)
        event.wait(60)
        with self.lock:
            a = self.approval or {}
            answer, text, prev = a.get("answer"), a.get("text", ""), a.get("prev", IDLE)
            self.approval = None
            self.endpointer.reset()  # the answer must not count as the start of a barge-in
            if self.state == APPROVING:
                if prev == BUSY and self.turn_open:
                    self.state = BUSY
                    self._status("思考中…")
                elif self.conversation:
                    self._listen()
                else:
                    self.state = IDLE
                    self._status("空闲")
        log.info("ask %r -> %s %r", question, answer, text)
        self._check_turn_finished()
        if not self._rewinding:
            self._send_queued()
        return answer is True, text

    def _wait_for_your_sentence(self, limit: float = 30.0):
        """If you are mid-sentence (talking over a busy line, or still speaking in listening mode), let the
        sentence end and get queued before a question takes the microphone — otherwise the half you had
        already said would be thrown away and the rest taken for the answer."""
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            with self.lock:
                mid_sentence = self.state in (BUSY, LISTENING) and self.endpointer.active
                if not mid_sentence and not self.transcribing:
                    return
            time.sleep(0.05)

    def _resolve_approval(self, answer: bool, text: str = "", via: str = "", typed: str = ""):
        """via: "" = by voice (or 不行 by the talk key); "key" / "button" = 可以 by the send key / the button;
        "typed" = an answer typed into the text box (shown on the card, not passed on)."""
        if self.approval:
            self.approval["answer"] = answer
            self.approval["text"] = text
            self.approval["event"].set()
            if self.approval["kind"] == "approve":
                if via == "typed":
                    self._note(("（输入：可以）" if answer else "（输入：不行）") + typed)
                elif answer and via:
                    self._note("（按键：可以）" if via == "key" else "（点了：可以）")
                else:
                    self._note("（你说：可以）" if answer else "（你说：不行）")

    def _answer(self, samples: np.ndarray):
        """Your spoken reply to a question from the daemon."""
        try:
            text = self.recognizer.transcribe(samples)
        except Exception:
            log.exception("asr failed")
            return
        log.info("you (answer): %s", text)
        with self.lock:
            if self.state != APPROVING or not self.approval:
                return
            if textmod.is_filler(text):
                return
            self._line("你", text)
            if self.approval["kind"] == "question":
                self._resolve_approval(True, text)
                return
            answer = textmod.yes_or_no(text)
            if answer is None:
                self.approval["unclear"] += 1
                if self.approval["unclear"] >= 2:
                    self._note("（两次没听清，算不行）")
                    self.speaker.say("没听清，这步先不做。")
                    self._resolve_approval(False)
                    return
                self.speaker.say("可以，还是不行？")
                self.answer_endpointer.reset()
                return
            self._resolve_approval(answer)

    # ---------- events from the daemon (reader thread: keep it quick) ----------

    def _on_daemon(self, kind: str, data: dict):
        if kind == "ask":
            threading.Thread(target=self._handle_ask, args=(data,), daemon=True).start()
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
        if kind == "line":
            self._on_line(data)
            return
        if kind == "transparent":
            self.ui_q.put(("call", lambda: self._show_transparent(bool(data.get("on")))))
            return
        if kind == "usage":  # after each turn: the line under the reply (the line in front only)
            if data.get("line") in (None, "", self.client.active):
                self._note(usage_view.turn_line(data))
            self._usage_changed()
            return
        if kind == "limits":
            self._usage_changed()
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
                self.turn_open = False
                self.splitter = None
                self.queued.clear()
                self._resolve_approval(False)
                self.conversation = False
                self.state = IDLE
            if self._quit_requested:  # 退出 voice-claude: the service is gone, so is the window
                self.ui_q.put(("call", self.quit))
                return
            self._status("后台服务已关掉" if "已关闭" in self.daemon_gone else "后台服务断开")
            self._note(f"后台服务断开了：{self.daemon_gone}。请重启程序。")
            audio.tone("error")
            return
        if data.get("line") and data.get("line") != self.client.active:
            return  # another line's chatter goes to its mailbox in the daemon
        send_queued = None
        with self.lock:
            if not self.turn_open:
                return  # stale: a turn we stopped or one we did not start
            if kind == "text":
                delta = data.get("text", "")
                self._append(delta)
                self.reply += delta
                if self.pet is not None and self._pet_tooling:
                    self._pet_tooling = False
                    self.ui_q.put(("call", self.pet.on_text))
                for s in self.splitter.feed(delta):
                    if self.cut:  # you are talking over it: its voice was cut, and stays cut until you finish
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
                if self.pet is not None:
                    name = str(data.get("name", ""))
                    x, y = data.get("x"), data.get("y")
                    self._pet_tooling = True
                    self.ui_q.put(("call", lambda: self.pet.on_tool(name, x, y)))
                self._status(tool_word(str(data.get("name", ""))))
                self._note(f"· {data.get('name')} {str(data.get('detail', ''))[:80]}")
            elif kind == "done":
                self.turn_open = False
                self.done_event.set()
                status = data.get("status", "ok")
                if self.pet is not None:
                    last = str(data.get("last", ""))
                    self.ui_q.put(("call", lambda: self.pet.on_done(status, last)))
                log.info("claude (%s): %s", status, self.reply.replace("\n", " ")[:2000])
                # words waiting (and no card up: _ask sends them itself when it is answered): the rest of this
                # reply is shown, not read, and the next turn opens now
                queued_go = bool(self.queued) and self.state != APPROVING
                if queued_go:
                    self.speaker.stop()
                if status == "ok" and self.splitter and not queued_go:
                    for s in self.splitter.flush():
                        self.speaker.say(s)
                elif status == "error":
                    self._note(f"出错：{data.get('last', '')}")
                    audio.tone("error")
                    self.speaker.say("这一轮出错了，看一下屏幕。")
                self.splitter = None
                if queued_go:
                    send_queued = list(self.queued)
                    self.queued.clear()
                    self._begin_turn(drop_reading=False)
        if send_queued:
            threading.Thread(target=self._say, args=("\n".join(send_queued), send_queued), daemon=True).start()
        else:
            self._check_turn_finished()

    def _on_line(self, data: dict):
        self.lines[data["line"]] = data
        if data.get("active"):
            with self.lock:
                if self.turn_open and getattr(self, "turn_line", None) not in (None, data["line"]):
                    self.turn_open = False  # the switchboard moved us while the old line was still talking
                    self.splitter = None
                    if self.queued:  # said for the old line: it must not go to this one
                        self._note(f"（撤销了排队的 {len(self.queued)} 句：换了线）")
                        self.queued.clear()
                self.turn_line = data["line"]
            self._check_turn_finished()
        self._refresh_lines()

    def _refresh_lines(self):
        active = self.client.active
        name = self.lines.get(active, {}).get("name", active or "")
        self.ui_q.put(("lines", dict(self.lines), active, name))

    def _on_speech_idle(self):
        if self.pet is not None:
            self.ui_q.put(("call", self.pet.on_speech_idle))
        self._check_turn_finished()

    def _on_play(self, text: str):
        """Player thread: a sentence has just started to be heard (the pet's bubble shows it)."""
        if self.pet is not None:
            self.ui_q.put(("call", lambda: self.pet.on_play(text)))

    # ---------- window ----------
    # Everything below is the window side (docs/architecture.md, "The window"). It only reads the voice state machine's
    # attributes (state, conversation, queued, muted, player.ducked, cut, approval) and parses the text of
    # _status / _line / _note items: request cards, footnotes, queued re-tagging and the job list are all derived
    # from those prefixes, so the voice flow above does not depend on how the window looks.

    ASK_SECONDS = 60  # _ask waits this long; the card counts it down
    ANSWER_GRACE = 1.0  # a typed answer begun sooner than this after the card came up was begun for something else

    @staticmethod
    def _callback_failed(exc, val, tb):
        """Tk prints errors in window callbacks to stderr, which pythonw (run.bat, standby) does not have."""
        log.error("window callback failed", exc_info=(exc, val, tb))

    def _build_window(self):
        try:  # crisp text on high-DPI screens (150 % scaling is common)
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        self.root = tk.Tk()
        self.root.report_callback_exception = self._callback_failed
        self.root.title("voice-claude")
        self.theme = Theme(self.root, self.font_size)
        self.theme.apply_ttk_style()
        px = self.theme.px
        self.root.geometry(f"{px(420)}x{px(560)}")
        self.root.minsize(self.theme.min_w, self.theme.min_h)
        self.root.configure(bg=COLORS["bg_base"])
        # window-side state
        self._status_raw = "启动中…"
        self._estop_until = 0.0
        self._level = 0.0
        self._band_shown: tuple = ()
        self._hint_shown: tuple = ()
        self.show_hints = bool(getattr(self.cfg, "show_hints", True))
        self.jobs: dict[str, dict] = {}  # background jobs seen in this session (id -> state/note/started)
        self.card: DockedCard | None = None
        self.card_info: dict = {}
        self._card_gone_ticks = 0
        self.answered: list[AnsweredCard] = []
        self.page = "transcript"
        self.panel: LinePanel | None = None
        self.large = False
        self._lines_snapshot: tuple = ({}, "", "")
        self._access_checked = False
        self._access_info: dict | None = None
        self.access_return = "transcript"  # where the AI 服务商 page's back arrow goes: "settings" or "transcript"
        self._provider_sig: tuple = ()  # (line, provider) pairs: a change refreshes the AI 服务商 state
        self._devices = ("", "")  # the microphone and speaker names the window shows
        self._area_ready = False  # the settings area is rebuilt on font changes after the first layout
        self._last_note = ("", 0.0)
        self._last_entry = "other"  # what the transcript ends with: "claude" or "other"
        self._cont = False  # the current Claude reply continues on an indented line after a tool row
        self._bar_mode = 0  # 0 = all buttons, 1 = settings in the chip menu, 2 = mute as an icon
        self._col_extra = 0  # padding either side of the capped text column (large window)
        self._drain_after = None  # the pending _drain_ui tick; cancelled when the window goes away
        self._aside = False  # shrunk to a corner while a line works on the desktop
        self._aside_geometry = ""  # where it was before
        self._hands_off_until = 0.0  # you took the window back: not shrunk again before this
        self.status_var = tk.StringVar(value="启动中…")
        self.hint_var = tk.StringVar(value="")  # shared by the hint row and the docked card's footnote
        self.topmost_var = tk.BooleanVar(value=True)
        self.aside_var = tk.BooleanVar(value=bool(getattr(self.cfg, "aside_for_desktop", True)))
        self.hints_var = tk.BooleanVar(value=self.show_hints)
        self.root.attributes("-topmost", True)
        self._build_band()
        self._build_footer()
        self._build_main()
        self.pet: petmod.Pet | None = None
        self._pet_tooling = False  # a tool event went to the pet; the next reply text tells it the tools are over
        self.overlay: overlaymod.Overlay | None = None  # status + last lines, shown while the window is aside
        self._recent: list[list[str]] = []  # [who, text] of the last lines, for the overlay
        self.pet_var = tk.BooleanVar(value=petmod.load_on())
        if not testing.under_test_runner():
            try:
                self.overlay = overlaymod.Overlay(self.root, self.theme)
            except Exception:
                log.exception("overlay not built")
        if not testing.under_test_runner():
            try:
                picture, face_dir, pack = pet_packs.resolve(self.cfg.pet_pack)
                self.pet = petmod.Pet(self.root, on_pat=lambda: None, picture=picture, face_dir=face_dir)
                self.pet.pack_name = pack
                self.pet.show(self.pet_var.get())
            except Exception:
                log.exception("pet not shown")
        self._build_settings()
        self._build_permissions()
        self._build_access()
        self._bind_keys()
        self._install_drop_target()
        self._apply_font()
        self._area_ready = True
        self.root.bind("<Configure>", self._on_configure)
        self.root.bind_all("<MouseWheel>", self._wheel)
        self.root.bind("<Button-1>", self._on_root_click, add="+")
        self.root.bind("<Destroy>", self._on_destroy, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)

    def _on_destroy(self, event):
        """root.destroy() (quit, or the preview script) must not leave the 50 ms tick pending: Tcl would report
        'invalid command name ..._drain_ui' the next time any event loop runs in this process."""
        if event.widget is self.root and self._drain_after is not None:
            try:
                self.root.after_cancel(self._drain_after)
            except tk.TclError:
                pass
            self._drain_after = None

    # ----- the status bar -----
    def _build_band(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_base"]
        self.band = tk.Frame(self.root, bg=bg, height=t.bar_h)
        self.band.pack(fill="x", side="top")
        self.band.pack_propagate(False)
        # The chip is measured against the band's width. The root's <Configure> (and an after_idle from it) still
        # see the old band width after a font change or a resize, so the chip must be refitted when the band itself
        # has been re-laid out.
        self.band.bind("<Configure>", lambda e: self._fit_chip(), add="+")
        self.edge = tk.Frame(self.band, bg=bg, width=px(6))
        self.edge.pack(side="left", fill="y")
        self.orb = StateOrb(self.band, t, bg)
        self.orb.pack(side="left", padx=(px(6), px(12)))
        self.chip = LineChip(self.band, t, bg, self._toggle_panel)
        self.chip.pack(side="right", padx=(px(8), px(12)))
        self.transparent_label = tk.Label(self.band, text="通透", font=t.font("cap_bold"), bg=bg, fg=COLORS["text_secondary"])
        self.status_label = tk.Label(self.band, textvariable=self.status_var, font=t.font("status"), bg=bg,
                                     fg=COLORS["text_secondary"], anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)

    # ----- action bar + hint row (packed at the bottom first: a small window squeezes the transcript) -----
    def _build_footer(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_base"]
        self.hint_row = tk.Frame(self.root, bg=bg, height=t.hint_h)
        self.hint_hide = tk.Label(self.hint_row, text="隐藏", font=t.font("cap"), fg=COLORS["text_secondary"], bg=bg, cursor="hand2")
        self.hint_hide.pack(side="right")
        self.hint_hide.bind("<Button-1>", lambda e: self._set_hints(False))
        self.hint_label = tk.Label(self.hint_row, textvariable=self.hint_var, font=t.font("cap"), fg=COLORS["text_secondary"],
                                   bg=bg, anchor="w")
        self.hint_label.pack(side="left", fill="x", expand=True)
        if self.show_hints:
            self.hint_row.pack(side="bottom", fill="x", padx=px(12), pady=(0, px(8)))
        self.bar = tk.Frame(self.root, bg=bg)
        self.bar.pack(side="bottom", fill="x", padx=px(12), pady=(px(8), px(8) if self.show_hints else px(12)))
        self.btn_tap = flat_button(self.bar, t, "说一段", self._on_tap, kind="disabled")
        place_button(self.btn_tap, t, side="left")
        self.btn_conv = flat_button(self.bar, t, "● 开始对话", self._on_double, kind="disabled")
        place_button(self.btn_conv, t, side="left", padx=(px(8), 0))
        self.btn_mute = flat_button(self.bar, t, "静音", lambda: self._toggle_mute("button"), kind="disabled")
        place_button(self.btn_mute, t, side="left", padx=(px(8), 0))
        self.btn_settings = flat_button(self.bar, t, "设置", self._toggle_settings)
        place_button(self.btn_settings, t, side="right")

    # ----- the middle: optional left column, the white card (transcript / settings / access), the docked card -----
    def _build_main(self):
        t, px = self.theme, self.theme.px
        self.main = tk.Frame(self.root, bg=COLORS["bg_base"])
        self.main.pack(fill="both", expand=True, padx=px(12), pady=(px(8), 0))
        self.left = LinePanel(self.main, t, self._pick_line, self._to_manager, embedded=True)
        self.left.pack_propagate(False)
        self.left.configure(width=self.theme.px(max(200, 12 * self.font_size)))
        self.center = tk.Frame(self.main, bg=COLORS["bg_base"])
        self.center.pack(side="left", fill="both", expand=True)
        self.dock = tk.Frame(self.center, bg=COLORS["bg_base"])
        self.card_frame = tk.Frame(self.center, bg=COLORS["bg_card"], highlightthickness=1,
                                   highlightbackground=COLORS["stroke_card"], highlightcolor=COLORS["stroke_card"])
        self.card_frame.pack(fill="both", expand=True)
        self.pages: dict[str, tk.Frame] = {}
        page = tk.Frame(self.card_frame, bg=COLORS["bg_card"])
        self.pages["transcript"] = page
        page.pack(fill="both", expand=True)
        self.typebox = TypeBox(page, t, self._submit_typed, COLORS["bg_card"])
        self.typebox.pack(side="bottom", fill="x")
        self._build_attach_row(page)
        self.textbox = tk.Text(page, wrap="char", state="disabled", bd=0, highlightthickness=0, padx=px(12), pady=px(12),
                               bg=COLORS["bg_card"], fg=COLORS["text_primary"], cursor="arrow", font=t.font("body"))
        self.scrollbar = ttk.Scrollbar(page, orient="vertical", command=self._user_yview, style="Flat.Vertical.TScrollbar")
        self.textbox.configure(yscrollcommand=self._on_scroll)
        self.scrollbar.pack(side="right", fill="y", pady=px(4))
        self.textbox.pack(side="left", fill="both", expand=True)
        self.textbox.bind("<Configure>", self._on_text_configure)
        self.textbox.bind("<Button-3>", self._on_transcript_menu)
        self.back_btn = BackToLatest(page, t, self._to_latest)
        self.back_shown = False
        self.follow = True  # auto-scroll to the newest entry until you scroll up

    def _configure_tags(self):
        t, px = self.theme, self.theme.px
        S = self.font_size
        tb = self.textbox
        body, bold, cap, capb, code = (t.font(n) for n in ("body", "body_bold", "cap", "cap_bold", "code"))
        tb.configure(font=body, spacing2=px(0.25 * S), spacing3=px(0.2 * S))
        gap = px(0.6 * S)
        plain = px(2.2 * S)
        for label, tag in (("你", "you"), (max(SPEAKERS.values(), key=bold.measure), "claude"), ("你 · 排队", "queued"), ("通知", "notice")):
            indent = bold.measure(label + " ") + gap
            tb.tag_config(tag + "_label", font=bold, lmargin1=0, lmargin2=indent, spacing1=px(8))
            tb.tag_config(tag, font=body, lmargin1=0, lmargin2=indent, spacing1=px(8))
        tb.tag_config("you_label", foreground=COLORS["accent"])
        tb.tag_config("you", foreground=COLORS["text_primary"])
        tb.tag_config("claude_label", foreground=COLORS["text_primary"])
        tb.tag_config("claude", foreground=COLORS["text_primary"])
        tb.tag_config("queued_label", foreground=COLORS["text_secondary"])
        tb.tag_config("queued", foreground=COLORS["text_secondary"])
        tb.tag_config("queued_dropped", foreground=COLORS["text_tertiary"], font=body, lmargin1=0,
                      lmargin2=bold.measure("你 · 排队 ") + gap, spacing1=px(8))
        tb.tag_config("notice_label", foreground=COLORS["text_secondary"])
        tb.tag_config("notice", foreground=COLORS["text_secondary"])
        tb.tag_config("pending", foreground=COLORS["text_tertiary"], font=body)
        cont = bold.measure("Claude ") + gap
        tb.tag_config("claude_cont", font=body, foreground=COLORS["text_primary"], lmargin1=cont, lmargin2=cont, spacing1=px(4))
        tb.tag_config("tool", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(4))
        tb.tag_config("tool_arg", foreground=COLORS["text_secondary"], font=code)
        tb.tag_config("note", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(4))
        tb.tag_config("section", foreground=COLORS["text_secondary"], font=cap, justify="center", spacing1=px(16))
        tb.tag_config("card_line", spacing1=px(12))
        tb.tag_config("latin", wrap="word")  # paragraphs with short tokens wrap at words (see ui_theme.wrap_mode)
        tb.tag_config("frozen", foreground=COLORS["text_secondary"], font=cap, lmargin1=plain, lmargin2=plain, spacing1=px(8))

    # ----- keys inside the window (the global hotkey is untouched) -----
    def _bind_keys(self):
        r = self.root
        for seq in ("<KeyPress>", "<ButtonPress>", "<MouseWheel>"):
            r.bind_all(seq, self._touched, add="+")
        r.bind("<Escape>", lambda e: self._escape())
        box = self.typebox.text
        r.bind("<End>", lambda e: None if e.widget is box else self._to_latest())
        r.bind("<Prior>", lambda e: None if e.widget is box else self._user_yview("scroll", -1, "pages"))  # stops following
        r.bind("<Next>", lambda e: None if e.widget is box else self._user_yview("scroll", 1, "pages"))
        for k in ("<Control-equal>", "<Control-plus>"):
            r.bind(k, lambda e: self._set_font(self.font_size + 1))
        r.bind("<Control-minus>", lambda e: self._set_font(self.font_size - 1))
        r.bind("<Control-comma>", lambda e: self._toggle_settings())
        r.bind("<Control-l>", lambda e: self._toggle_panel())
        r.bind("<Control-t>", lambda e: self._set_topmost(not self.topmost_var.get()))
        r.bind("<FocusIn>", lambda e: self._unyield(), add="+")  # back from the board: topmost again
        box.bind("<Control-t>", lambda e: (self._set_topmost(not self.topmost_var.get()), "break")[1])  # not Text's transpose

    def _escape(self):
        """One level back: the panel, then 权限 -> 设置, AI 服务商 -> where it was opened from, 设置 -> 对话."""
        if self.panel is not None:
            self._close_panel()
        elif self.page == "permissions":
            self._show_page("settings")
        elif self.page == "access":
            self._access_back()
        elif self.page != "transcript":
            self._close_page()

    def _send_queued(self) -> None:
        """What you said or typed while a rewind ran goes out now, as one turn."""
        with self.lock:
            if not self.queued or self.turn_open or self._gone() or self.state in (RECORDING, APPROVING):
                return
            parts = list(self.queued)
            self.queued.clear()
            self._begin_turn(drop_reading=False)  # the rewind's or the card's spoken result comes first
        threading.Thread(target=self._say, args=("\n".join(parts), parts), daemon=True).start()

    def _set_topmost(self, on: bool):
        self.topmost_var.set(on)
        self.root.attributes("-topmost", on)

    def _set_aside(self, on: bool):
        self.aside_var.set(bool(on))
        self.cfg.aside_for_desktop = bool(on)
        self._persist("ui", "aside_for_desktop", bool(on))
        if not on:
            self._come_back()

    # ---------- out of the way while a line works on the desktop ----------

    ASIDE_HOLD_SECONDS = 30.0  # after you took the window back, it is not shrunk again this long

    def _step_aside(self):
        """Tk thread: shrink to a small bar in the bottom-right corner, so the window does not cover what the line
        is about to click and is not mistaken for the target in its screenshots."""
        if self._aside or not self.aside_var.get() or time.monotonic() < self._hands_off_until:
            return
        px = self.theme.px
        self._aside_geometry = self.root.geometry()
        w, h = px(300), self.theme.bar_h + px(8)
        x = max(0, self.root.winfo_screenwidth() - w - px(16))
        y = max(0, self.root.winfo_screenheight() - h - px(64))  # above the taskbar
        self.root.minsize(1, 1)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self._aside = True
        if self.overlay is not None:
            self.overlay.set_status(self.status_var.get())
            self.overlay.set_lines([tuple(e) for e in self._recent])
            self.overlay.show(above_y=y)

    def _come_back(self):
        if not self._aside:
            return
        self._aside = False
        if self.overlay is not None:
            self.overlay.hide()
        self.root.minsize(self.theme.min_w, self.theme.min_h)
        if self._aside_geometry:
            self.root.geometry(self._aside_geometry)

    def _set_hints(self, on: bool):
        self.show_hints = bool(on)
        self.hints_var.set(self.show_hints)
        px = self.theme.px
        if self.show_hints:
            self.hint_row.pack(side="bottom", fill="x", padx=px(12), pady=(0, px(8)), before=self.bar)
            self.bar.pack_configure(pady=(px(8), px(8)))
        else:
            self.hint_row.pack_forget()
            self.bar.pack_configure(pady=(px(8), px(12)))
        try:
            self._persist("ui", "show_hints", self.show_hints)
        except OSError:
            log.warning("could not save show_hints", exc_info=True)

    # ----- kept beside their mixins (ui_settings_page, app_quit, ui_transcript): these call ask_ok / foreground_outside,
    # which tests replace on this module (appmod.ask_ok) -----
    def _set_autostart(self, on: bool):
        keyword, _ = self.wake_settings()
        problem = self._wake_problem() if on else ""
        if problem:
            self._note(f"（不能开机自动进入值守：{problem}）")
            self.autostart_var.set(False)
            return
        if on and not ask_ok(self.root, "开机自动进入值守",
                             f"登录 Windows 后自动进入值守：麦克风一直开着，听到「{keyword}」才打开窗口。\n打开吗？"):
            self.autostart_var.set(False)
            return
        try:
            standby.set_autostart(on)
        except Exception as e:
            log.warning("autostart: %s", e)
            self._note(f"（开机自动进入值守没设好：{e}）")
        self.autostart_var.set(standby.autostart_enabled())

    def _send_text(self, text: str) -> tuple[bool, str]:
        """Send a sentence to the active line as if it had been recognised (the settings pages use it).
        Returns (sent, why not) — why in the words the page shows."""
        with self.lock:
            if not self.ready or self.daemon_gone:
                return False, "后台服务未连接"
            if self.state not in (IDLE, LISTENING) or self.turn_open:
                return False, "正在回答，请稍后再试"
            self._line("你", text)
            self._begin_turn()
        threading.Thread(target=self._say, args=(text,), daemon=True).start()
        return True, ""

    def _request_quit(self, then=None):
        """then: run once the quit is confirmed, before the service is asked to shut down (现在进入值守)."""
        self._close_panel()
        if self._quit_requested:
            return
        if not self.ready or self.daemon_gone or not getattr(self.client, "connected", False):
            log.info("quit without the service (ready=%s, gone=%r)", self.ready, self.daemon_gone)
            if then is not None:
                try:
                    then()
                except Exception as e:
                    log.warning("before quitting: %s", e)
            self.quit()
            return
        # The standby (守卫, the wake-word listener) is its own process and outlives the window: keep it or not, asked
        # once per quit unless you chose to be asked no more (设置 → 唤醒词 → 退出时). Entering standby never asks.
        if then is None and not testing.under_test_runner() and standby.standby_running():  # tests: never this machine's standby
            action, remember = standby_choice(getattr(self.cfg, "standby_on_quit", "ask"),
                                              lambda: ask_standby(self.root, self.theme))
            if action is None:
                return  # the question was closed: not quitting
            if remember:
                self.cfg.standby_on_quit = remember
                config.save("ui", "standby_on_quit", remember)
                if hasattr(self, "standby_quit_var"):
                    self.standby_quit_var.set(STANDBY_QUIT_WORDS[remember])
            if action == "stop":
                try:
                    standby.stop_standby()
                    log.info("quit: standby stopped as chosen")
                except Exception as e:
                    log.warning("standby not stopped: %s", e)
        # One question for everything that quitting interrupts. Running jobs are stopped, not left behind: whether a
        # job outlives the service depends on how the service was started, and nobody would be watching it anyway.
        parts = []
        busy = self._busy_lines()
        if busy:
            parts.append(f"{busy[0]} 正在回答。" if len(busy) == 1 else f"{len(busy)} 条线路正在进行。")
        running = [j for j in self.jobs.values() if j.get("state") == "running"]
        if running:
            parts.append(f"有 {len(running)} 个后台任务正在运行，退出会停止{'它' if len(running) == 1 else '它们'}。")
        if parts and not ask_ok(self.root, "退出 voice-claude", "\n".join(parts) + "\n仍要退出吗？"):
            return
        jobs = "stop" if running else "ask"  # jobs this window has not seen: the service asks about them out loud
        self._quit_requested = True
        if then is not None:
            try:
                then()
            except Exception as e:
                log.warning("before quitting: %s", e)
                self._note(f"（{e}）")
        log.info("quit: asking the service to shut down (jobs=%s)", jobs)
        self._status("正在退出…")
        threading.Thread(target=self._shutdown_for_quit, args=(jobs, len(self._lines_snapshot[0]), bool(busy)),
                         daemon=True, name="quit").start()

    def _quit_unanswered(self):
        if ask_ok(self.root, "退出 voice-claude", "后台服务未响应。\n关闭窗口？"):
            self.quit()
            return
        self._quit_requested = False
        self._status("空闲")

    # ----- the line panel (overlay) and the chip -----
    def _toggle_panel(self):
        if self.panel is not None:
            self._close_panel()
            return
        if self.large:
            self.left.focus_set()
            return
        lines, active, _ = self._lines_snapshot
        self.panel = LinePanel(self.card_frame, self.theme, self._pick_line, self._to_manager, self._open_settings,
                               on_quit=self._request_quit)
        self.panel.update_rows(lines, active, self.jobs, show_settings=self._bar_mode >= 1)
        self.panel.place(in_=self.card_frame, relx=1.0, x=-self.theme.px(8), y=self.theme.px(8), anchor="ne")
        self.panel.lift()
        self.panel.focus_set()

    def _close_panel(self):
        if self.panel is not None:
            self.panel.destroy()
            self.panel = None

    def _on_root_click(self, event):
        if self.panel is None:
            return
        w = event.widget
        while w is not None:
            if w is self.panel or w is self.chip:
                return
            w = getattr(w, "master", None)
        self._close_panel()

    def _pick_line(self, lid: str):
        self._close_panel()
        if lid and lid != self.client.active:
            threading.Thread(target=self._safe, args=(self.client.switch, lid), daemon=True).start()

    def _to_manager(self):
        self._close_panel()
        threading.Thread(target=self._phrase, args=("back_to_manager",), daemon=True).start()

    def _speaker(self) -> str:
        """The name over the model's words: the vendor of the active line (Claude / DeepSeek / GPT)."""
        lines, active, _ = self._lines_snapshot
        provider = str((lines.get(active) or {}).get("provider") or "claude")
        return SPEAKERS.get(provider, provider)

    def _update_lines(self, lines: dict, active: str, name: str):
        self._lines_snapshot = (lines, active, name)
        sig = tuple(sorted((str(k), str(l.get("provider") or "")) for k, l in lines.items()))
        if sig != self._provider_sig:
            changed = bool(self._provider_sig)
            self._provider_sig = sig
            if changed:  # a line moved to another service (a spoken switch): show the new state
                self._recheck_access()
                if self.page == "access":
                    self.access_page.refresh()
        current = lines.get(active, {})
        manager = current.get("kind") == "manager" or active == "manager" or current.get("name") == "总机"
        shown = "总机" if manager else (name or active or "")
        unread = sum(int(l.get("unread") or 0) for l in lines.values())
        waiting = sum(1 for lid, l in lines.items() if lid != active and l.get("state") == "waiting")
        badge, kind = (waiting, "alert") if waiting else (unread, "neutral")
        self.chip.set(shown, badge, kind)
        self.root.title(f"{shown} — voice-claude" if shown else "voice-claude")
        self.left.update_rows(lines, active, self.jobs)
        if self.panel is not None:
            self.panel.update_rows(lines, active, self.jobs, show_settings=self._bar_mode >= 1)

    # ----- layout: large / small, column width, action-bar fallbacks -----
    def _on_configure(self, event):
        if event.widget is not self.root:
            return
        large = self.root.winfo_width() >= self.theme.px(640)
        if large != self.large:
            self.large = large
            if large:
                self._close_panel()
                self.left.configure(width=self.theme.px(max(200, 12 * self.font_size)))
                self.left.pack(side="left", fill="y", padx=(0, self.theme.px(8)), before=self.center)
            else:
                self.left.pack_forget()
        self._fit_bar()
        self._fit_hint()
        self._fit_chip()
        if self.card is not None:
            self.card.fit_height(int(self.root.winfo_height() * 0.45))

    def _on_text_configure(self, event):
        if event.widget is not self.textbox:
            return
        self._fit_columns(event.width)
        wrap = event.width - 2 * int(self.textbox.cget("padx")) - self.theme.px(4)
        for card in self.answered:
            card.set_width(wrap)

    def _fit_columns(self, width: int):
        base = self.theme.px(16 if self.large else 12)
        extra = max(0, (width - 2 * base - self.theme.col_max) // 2)
        padx = base + extra
        if int(self.textbox.cget("padx")) != padx:
            self.textbox.configure(padx=padx)
        if extra != self._col_extra:  # the docked card follows the capped text column
            self._col_extra = extra
            if self.card is not None:
                self.dock.pack_configure(padx=extra)

    def _fit_bar(self):
        """When the four buttons do not fit: settings moves into the chip menu, then mute shrinks to an icon."""
        px = self.theme.px
        width = self.bar.winfo_width()
        if width <= 1:
            return
        need = sum(b._frame.winfo_reqwidth() for b in (self.btn_tap, self.btn_conv, self.btn_mute)) + 2 * px(8)
        settings_w = self.btn_settings._frame.winfo_reqwidth() + px(8)
        mode = 0 if need + settings_w <= width else 1 if need <= width else 2
        if mode == self._bar_mode:
            return
        self._bar_mode = mode
        if mode == 0:
            self.btn_settings._frame.pack(side="right")
        else:
            self.btn_settings._frame.pack_forget()
        self.btn_mute.configure(text=("静" if mode == 2 else ("取消静音" if self.muted else "静音")))
        if self.panel is not None:
            lines, active, _ = self._lines_snapshot
            self.panel.update_rows(lines, active, self.jobs, show_settings=mode >= 1)

    def _fit_chip(self):
        px = self.theme.px
        room = self.band.winfo_width() - (px(6) + px(6) + self.orb.winfo_reqwidth() + px(12) + self.status_label.winfo_reqwidth()
                                          + px(8) + px(12) + px(8))
        if room > 0:
            self.chip.set(self.chip.name, self.chip.badge, self.chip.badge_kind, dark=self.chip.dark, max_width=max(px(40), room))

    def _fit_hint(self):
        text, strong = self._hint_shown[:2] if self._hint_shown else ("", "")
        avail = self.hint_row.winfo_width() - self.hint_hide.winfo_reqwidth() - self.theme.px(12)
        if avail > 40 and text:
            font = self.theme.font("ctrl_bold" if strong else "cap")
            self.hint_var.set(fit_hint(text, font.measure, avail))

    # ----- the docked request card opens here (foreground_outside is replaced on this module by tests); the rest of its
    # life is in ui_transcript -----
    def _open_card(self, kind: str, question: str, detail: str):
        if self.card is not None:
            self._resolve_card("没有回答，算不行", "no")
        self._fg_before_card = foreground_outside(self.root)
        title, line, body = ask_title(question, kind)
        self.card = DockedCard(self.dock, self.theme, kind, title, body, detail, self.hint_var, self.ASK_SECONDS)
        self.card_info = {"kind": kind, "title": title, "line": line, "body": body, "detail": detail, "heard": "",
                          "override": "", "started": time.monotonic(), "box_text": self.typebox.value().strip(),
                          "composing": self.typebox.composing()}
        self._card_gone_ticks = 0
        self.card.pack(fill="x")
        self.dock.pack(side="bottom", fill="x", padx=self._col_extra, pady=(self.theme.px(8), 0), before=self.card_frame)
        self.card.fit_height(int(self.root.winfo_height() * 0.45))
        self.card.set_remaining(self.ASK_SECONDS)
        if self.page != "transcript":
            self._show_page("transcript")

    # ----- queue plumbing (names used by the voice side and the test scripts) -----
    def _status(self, s: str):
        self.ui_q.put(("status", s))

    def _line(self, who: str, s: str):
        self.ui_q.put(("line", who, s))

    def _append(self, s: str):
        self.ui_q.put(("append", s))

    def _note(self, s: str):
        self.ui_q.put(("note", s))

    def _drain_ui(self):
        try:
            while True:
                item = self.ui_q.get_nowait()
                kind = item[0]
                if kind == "status":
                    self._status_raw = item[1]
                    if self.pet is not None:
                        self.pet.on_status(item[1])
                        if item[1] == "等你回答":  # by the card, where the question is
                            f = self.card_frame
                            self.pet.go(f.winfo_rootx() + f.winfo_width(), f.winfo_rooty(), where="card")
                elif kind == "level":
                    self._level = float(item[1])
                elif kind == "font":
                    self._apply_font()
                elif kind == "devices":
                    self._devices = (item[1], item[2])
                    self.mic_var.set(item[1])
                    self.spk_var.set(item[2])
                elif kind == "lines":
                    self._update_lines(item[1], item[2], item[3])
                elif kind == "call":
                    item[1]()
                elif kind == "access":
                    self._open_access(item[1] if len(item) > 1 else None)
                elif kind == "line":
                    self._handle_line(item[1], item[2])
                elif kind == "append":
                    self._handle_append(item[1])
                elif kind == "note":
                    self._handle_note(item[1])
                if self._closing:
                    return  # quit() destroyed the window
        except queue.Empty:
            pass
        except Exception:
            log.exception("ui item failed")
            try:
                self.textbox.configure(state="disabled")  # an item that failed between _begin_insert and _end_insert
            except tk.TclError:
                pass
        if self._closing:
            return
        try:
            self._tick_ui()
        except Exception:
            log.exception("ui tick failed")
        self._drain_after = self.root.after(50, self._drain_ui)

    def _tick_ui(self):
        """Everything that is derived from the current state: band colour, orb, buttons, hint, countdown."""
        now = time.monotonic()
        self._tick_wake(now)
        self._end_stuck_turn()
        if self._aside and self.state != BUSY and not (self.state == APPROVING and self.turn_open):
            self._come_back()  # the desktop work is over (a card asked mid-work: the approved step comes next)
        if self.from_standby and self._maybe_back_to_standby(now):
            return  # the window is gone
        state, conv, muted = self.state, self.conversation, self.muted
        raw = self._status_raw
        key = classify_status(raw)
        text = raw
        if now < self._estop_until:
            key, text = "estopped", "已紧急停止"
        elif state == BUSY and conv and self.player is not None and getattr(self.player, "ducked", False):
            key, text = ("you_stopped", "停了，在听你说") if self.cut else ("you_talking", "你在说…")
        elif key == "waiting" and self.card_info.get("line"):
            text = f"{self.card_info['line']} 在等你"
        text = status_display(text, muted)
        mic_open = conv and self.cfg.barge_in and state == BUSY
        band = band_for(key, mic_open, muted)
        bg_token, edge_token = BAND_COLORS[band]
        bg = COLORS[bg_token]
        orb_kind, fg_token, _ = STATES[key]
        fg = COLORS[fg_token]
        if muted and key in ("listening", "recording", "you_talking", "you_stopped"):
            fg = COLORS["text_secondary"]
        barge = key in ("thinking", "tool", "speaking", "transcribing") and mic_open and not muted
        shown = (text, key, bg, fg, muted, barge)
        if shown != self._band_shown:
            self._band_shown = shown
            self.status_var.set(text)
            if self.overlay is not None and self.overlay.shown:
                self.overlay.set_status(text)
            self.root.after_idle(self._fit_chip)
            self.band.configure(bg=bg)
            self.edge.configure(bg=COLORS[edge_token] if edge_token else bg)
            self.status_label.configure(bg=bg, fg=fg)
            self.transparent_label.configure(bg=bg, fg=fg)
            self.orb.set(orb_kind, bg, muted, barge)
            self.chip.set(self.chip.name, self.chip.badge, self.chip.badge_kind, bg=bg, dark=(band == "ask"))
        self.orb.set_level(self._level)
        # buttons
        enabled = self.ready and not self.daemon_gone
        conv_text = "■ 结束对话" if conv else "● 开始对话"
        tap = {IDLE: "说一段", RECORDING: "发送", LISTENING: "发送", BUSY: "打断", APPROVING: "不行"}[state]
        if state == BUSY and self.queued:
            tap = f"撤销排队 · {len(self.queued)}"
        tap_kind = "disabled" if not enabled else "danger" if state == APPROVING else "primary"
        mute_text = "静" if self._bar_mode == 2 else ("取消静音" if muted else "静音")
        mute_kind = "disabled" if not enabled else "mute" if muted else "secondary"
        if state == APPROVING and self.card is not None and self.card_info.get("kind") == "approve":
            mute_text, mute_kind = "可以", ("disabled" if not enabled else "primary")
        for b, txt, kind in ((self.btn_tap, tap, tap_kind), (self.btn_conv, conv_text, "disabled" if not enabled else "secondary"),
                             (self.btn_mute, mute_text, mute_kind)):
            if b.cget("text") != txt:
                b.configure(text=txt)
            if b._kind != kind:
                style_button(b, self.theme, kind)
        # hint row and card footnote
        if not self.ready:
            situation = "disconnected" if key in ("failed", "disconnected") else "starting"
        elif self.daemon_gone:
            situation = "closed" if "已关闭" in self.daemon_gone else "disconnected"
        elif state == APPROVING or self.card is not None:
            situation = "ask_muted" if muted else "question" if self.card_info.get("kind") == "question" else "ask"
        elif muted:
            situation = "muted"
        elif state == RECORDING:
            situation = "recording"
        elif state == LISTENING:
            situation = "listening"
        elif state == BUSY:
            situation = ("busy_queue" if self.queued else "busy_conv") if conv else "busy_single"
        else:
            situation = "idle"
        hint = hint_for(situation, key_name(self.cfg.hotkey), key_name(self.cfg.send_key) if self.cfg.send_key else "", self.cfg.hold_seconds)
        text, strong = hint.text, hint.strong
        if self.card is not None and self.card_info.get("override"):
            text, strong = self.card_info["override"], "ask"
        if (text, strong) != self._hint_shown:
            self._hint_shown = (text, strong)
            self.hint_label.configure(font=self.theme.font("ctrl_bold" if strong else "cap"),
                                      fg=COLORS["state_listen"] if strong == "listen" else COLORS["state_ask"] if strong == "ask" else COLORS["text_secondary"])
            self.hint_var.set(text)
            self._fit_hint()
        self._tick_card()
        if self.follow and self.page == "transcript" and not self._at_bottom():
            self.textbox.see("end")
        # jobs disappear ten minutes after they ended
        stale = [jid for jid, j in self.jobs.items() if j.get("ended") and time.time() - j["ended"] > 600]
        if stale:
            for jid in stale:
                del self.jobs[jid]
            self._update_lines(*self._lines_snapshot)
        # the access page opens by itself when the service has no way to reach Claude
        if self.ready and not self._access_checked:
            self._access_checked = True
            acc = (self.client.info or {}).get("access")
            if isinstance(acc, dict):
                self._access_info = acc
                self._paint_access_summary()
                if not acc.get("ok"):
                    self._open_access(acc)


SPEAKERS = {"claude": "Claude", "deepseek": "DeepSeek", "openai": "GPT"}
