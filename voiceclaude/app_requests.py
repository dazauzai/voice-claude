"""The daemon's `request` events (docs/protocol.md): settings only the window can change or read (font, devices,
the reading voice, standby, updates), one method per path, answered through client.reply. Mixed into both windows;
separate because the table of paths is long, flat and grows with every spoken tool, while nothing else in the
window needs to know it."""
from __future__ import annotations

import logging
import threading

from . import audio, board_window, config, personas, standby, tts, update, voices
from .app_quit import STANDBY_QUIT_WORDS

log = logging.getLogger("voiceclaude.app")  # the window's logger: tests watch voiceclaude.app's log

# request path -> the RequestsMixin method that answers it (args: the request's `data`, a dict; returns the reply)
REQUEST_PATHS = {
    "get_settings": "_req_get_settings",
    "set_silence_seconds": "_req_set_silence_seconds",
    "open_board": "_req_open_board",
    "open_settings": "_req_open_settings",
    "add_own": "_req_add_own",
    "check_update": "_req_check_update",
    "update": "_req_update",
    "standby": "_req_standby",
    "set_wake_word": "_req_set_wake_word",
    "apply_persona": "_req_apply_persona",
    "clipboard": "_req_clipboard",
    "set_tts_engine": "_req_set_tts_engine",
    "set_read_aloud": "_req_set_read_aloud",
    "set_notify": "_req_set_notify",
    "set_theme": "_req_set_theme",
    "set_end_by": "_req_set_end_by",
    "set_live_text": "_req_set_live_text",
    "list_voices": "_req_list_voices",
    "set_voice": "_req_set_voice",
    "set_speed": "_req_set_speed",
    "list_devices": "_req_list_devices",
    "set_font_size": "_req_set_font_size",
    "set_microphone": "_req_set_microphone",
    "set_speaker": "_req_set_speaker",
}


class RequestsMixin:
    """A daemon request runs on its own thread (see VoiceLoop._on_daemon): a handler either does the work itself or hands it
    to the Tk thread through self.ui_q and waits for it."""

    def _on_ui(self, fn, wait: float = 5.0):
        """Run fn where the window's own state may be touched, and wait for what it returns (None when it takes longer)."""
        out: list = []
        done = threading.Event()
        self.ui_q.put(("call", lambda: (out.append(fn()), done.set())))
        done.wait(wait)
        return out[0] if out else None

    def _handle_request(self, data: dict):
        """Settings the daemon's tools can only change here (font, devices)."""
        path, args = data.get("path", ""), data.get("data", {}) or {}
        try:
            handler = REQUEST_PATHS.get(path)
            if handler is not None:
                result = getattr(self, handler)(args)
            else:
                result = {"ok": False, "message": f"语音端不认识的操作 {path}"}
        except Exception as e:
            log.exception("request %s failed", path)
            result = {"ok": False, "message": f"出错了：{e}"}
        try:
            self.client.reply(data["request"], result)
        except Exception as e:
            log.warning("reply failed: %s", e)

    def _req_get_settings(self, args: dict) -> dict:
        return {"ok": True, "message": f"字号 {self.font_size}；麦克风 {self.mic.name}；扬声器 {self.player.name}；"
                                       f"朗读{'开' if self.cfg.read_aloud else '关'}；朗读引擎 {self.ENGINE_NAMES.get(self.cfg.tts_engine, '本机')}；"
                                       f"声音 {self._online_voice() or voices.name_of(self.speaker.voice)}；语速 {self.speaker.speed}；"
                                       f"停顿阈值 {self.cfg.silence_seconds:g} 秒；断句："
                                       + ("说完了再发（说完了模式）" if self.cfg.end_by == "phrase" else "停顿就发（停顿模式）")
                                       + f"；边说边出字{'开' if self.cfg.live_text else '关'}；通知{'开' if self.cfg.notify else '关'}；人设 {personas.current()[0] or '无'}"}

    def _req_apply_persona(self, args: dict) -> dict:
        """persona_switch's voice half: the engine (tried first, as set_tts_engine does), its voice and the speed."""
        engine = str(args.get("engine") or "kokoro").strip().lower()
        voice = str(args.get("voice") or "").strip()
        r = self._req_set_tts_engine({"engine": engine})
        if not r.get("ok"):
            return r
        parts = [str(r.get("message", ""))]
        if voice and engine != "kokoro":
            self._set_online_voice(engine, voice)
            parts.append(f"音色 {voice}")
        elif voice and engine == "kokoro" and self.speaker is not None:
            sid = voices.resolve(voice)
            if sid is not None:
                self.speaker.voice = self.cfg.voice = sid
                self._persist("tts", "voice", sid)
                parts.append(f"声音 {voices.name_of(sid)}")
        try:
            speed = max(0.6, min(1.6, float(args.get("speed", 1.0))))
        except (TypeError, ValueError):
            speed = 1.0
        self.cfg.speed = speed
        if self.speaker is not None:
            self.speaker.speed = speed
            self._persist("tts", "speed", speed)
        return {"ok": True, "message": "，".join(parts) + f"，语速 {speed:g}"}

    def _req_set_silence_seconds(self, args: dict) -> dict:
        return {"ok": True, "message": self._set_silence(float(args.get("seconds", self.cfg.silence_seconds)))}

    def _req_open_board(self, args: dict) -> dict:
        """The line's own request: open its board, or bring it to the front."""
        what = self._on_ui(lambda: self._open_board(str(args.get("line") or ""))) or ""
        return {"ok": what in (board_window.OPENED, board_window.FRONT, board_window.COMING),
                "message": {board_window.OPENED: "白板刚打开", board_window.FRONT: "白板本来就开着，拉到最前了",
                            board_window.COMING: "白板正在打开，稍等它出来"}.get(what, what or "白板打不开")}

    def _req_open_settings(self, args: dict) -> dict:
        page = str(args.get("page", "settings")).strip().lower()
        if page == "access":
            self.ui_q.put(("call", self._open_access))
            return {"ok": True, "message": "AI 服务商页打开了"}
        instead = {"tasks": "schedule_list", "own": "own_tools", "deleted": "deleted_chats"}.get(page)
        if instead:
            return {"ok": False, "message": f"小窗口里没有这一页：用 {instead} 看了说给用户。"}
        self.ui_q.put(("call", self._open_settings))
        return {"ok": True, "message": "设置页打开了"}

    def _req_add_own(self, args: dict) -> dict:  # one that needs something typed in; the workbench has a place for it
        return {"ok": False, "message": "小窗口里没有地方填：让用户打开工作台，在设置的「技能和工具」里加。"}

    def _req_check_update(self, args: dict) -> dict:  # read-only
        return {"ok": True, "message": update.words(self._check_update())}

    def _req_update(self, args: dict) -> dict:  # download / apply / now (both) / from_zip {path}; the backend asks the user first
        mode = str(args.get("mode", "now")).strip().lower()
        if mode == "undo":
            return self._undo_update()
        return self._update(mode, str(args.get("path") or ""))

    def _req_standby(self, args: dict) -> dict:  # the wake-word standby (守卫): a line can do what the settings page does
        action = str(args.get("action", "")).strip().lower()
        if action == "status":
            keyword, _ = self.wake_settings()
            return {"ok": True, "message": f"守卫{'在' if standby.standby_running() else '没在'}听；唤醒词「{keyword}」；"
                                           f"开机自动进入值守：{'开' if standby.autostart_enabled() else '关'}；"
                                           f"退出时：{STANDBY_QUIT_WORDS.get(getattr(self.cfg, 'standby_on_quit', 'ask'), '问我')}"}
        if action == "on":
            problem = self._wake_problem()
            if problem:
                return {"ok": False, "message": f"不能进入值守：{problem}"}
            if standby.standby_running():
                return {"ok": True, "message": "守卫已经在听了"}
            standby.start_standby()
            return {"ok": True, "message": "守卫起来了：窗口关掉后听唤醒词"}
        if action == "off":
            if standby.standby_running():
                standby.stop_standby()
                self.from_standby = False
                return {"ok": True, "message": "守卫关掉了；窗口关掉以后不再听唤醒词"}
            return {"ok": True, "message": "守卫本来就没在听"}
        if action in ("autostart_on", "autostart_off"):
            self._on_ui(lambda: self._set_autostart(action == "autostart_on"))
            on = standby.autostart_enabled()
            return {"ok": on == (action == "autostart_on"),
                    "message": f"开机自动进入值守：{'开' if on else '关'}" + ("" if on == (action == "autostart_on") else f"（没改成：{self._wake_problem()}）")}
        return {"ok": False, "message": "守卫的动作只有：on（起来）、off（关掉）、status、autostart_on、autostart_off"}

    def _req_set_wake_word(self, args: dict) -> dict:
        keyword = " ".join(str(args.get("keyword", "")).split()).lower()
        if not keyword:
            return {"ok": False, "message": "唤醒词不能为空（英文词组，比如 hi chat）"}
        self.cfg.wake_keyword = keyword
        self._persist("wake", "keyword", keyword)
        restarted = False
        if standby.standby_running():  # it read the old word at start: start it again
            standby.stop_standby()
            standby.start_standby()
            restarted = True
        return {"ok": True, "message": f"唤醒词改成「{keyword}」" + ("，守卫重新起来了" if restarted else "")}

    def _req_set_tts_engine(self, args: dict) -> dict:
        engine = str(args.get("engine", "")).strip().lower()
        if engine not in self.ENGINE_NAMES:
            return {"ok": False, "message": config.TTS_ENGINES_ARE}
        reason = ""  # an online engine is tried on one short sentence first (balance, key, network)
        if engine != "kokoro":
            try:
                probe = tts.online_engine(self.cfg, engine)
                reason = probe.probe(self.cfg.speed) if probe is not None else ""
            except ValueError as e:  # the key is missing
                reason = str(e)
        if reason:
            return {"ok": False, "message": f"{self.ENGINE_NAMES[engine]} {reason}，没换，还是{self.ENGINE_NAMES[self.cfg.tts_engine]}"}
        self._on_ui(lambda: self._set_tts_engine(engine))
        return {"ok": True, "message": f"朗读引擎已换成{self.ENGINE_NAMES[engine]}"
                                       + ("（试念了一句，能用）" if engine != "kokoro" else "")}

    def _req_set_read_aloud(self, args: dict) -> dict:
        return {"ok": True, "message": self._set_read_aloud(bool(args.get("on", True)))}

    def _req_set_notify(self, args: dict) -> dict:
        return {"ok": True, "message": self._set_notify(bool(args.get("on", True)))}

    def _req_set_live_text(self, args: dict) -> dict:
        return {"ok": True, "message": self._set_live_text(bool(args.get("on", True)))}

    def _req_set_theme(self, args: dict) -> dict:
        return {"ok": False, "message": "这个小窗口只有一种颜色，工作台才能换"}

    def _req_set_end_by(self, args: dict) -> dict:
        mode = str(args.get("mode", "")).strip().lower()
        if mode not in ("pause", "phrase"):
            return {"ok": False, "message": "断句只有两种：pause（停顿就发）或 phrase（说「说完了」再发）"}
        return {"ok": True, "message": self._set_end_by(mode)}

    def _req_list_voices(self, args: dict) -> dict:  # the voices of the engine reading now
        engine = self.cfg.tts_engine
        if engine == "fish":
            return {"ok": True, "message": f"Fish Audio 现在是 {self._online_voice()}。{tts.fish_menu()}。本机声音：" + voices.menu()}
        if engine in tts.ONLINE_VOICES:
            return {"ok": True, "message": f"{self.ENGINE_NAMES[engine]} 可选的声音：" + tts.online_voice_menu(engine)
                                           + f"。现在是 {self._online_voice()}。本机声音：" + voices.menu()}
        return {"ok": True, "message": "可选的声音：" + voices.menu() + f"。现在是{voices.name_of(self.speaker.voice)}。"}

    def _req_set_voice(self, args: dict) -> dict:  # for the engine reading now: an online voice id / description / 女声, or Kokoro's names
        name = str(args.get("name", ""))
        engine = self.cfg.tts_engine
        if engine == "fish":  # an id as is; a name searched in the library (first hit)
            ok, msg = self._pick_fish_voice(name.strip())
            return {"ok": ok, "message": msg}
        if engine in tts.ONLINE_VOICES:
            vid = tts.resolve_online_voice(engine, name, self._online_voice())
            if vid is None:
                return {"ok": False, "message": f"{self.ENGINE_NAMES[engine]} 没有这个声音。可选：" + tts.online_voice_menu(engine)}
            self._set_online_voice(engine, vid)
            return {"ok": True, "message": f"声音已换成{next((what for v, what, _ in tts.ONLINE_VOICES[engine] if v == vid), ' ' + vid)}"}
        sid = voices.resolve(name)
        if sid is None:
            return {"ok": False, "message": "没有这个声音。可选：" + voices.menu()}
        self.speaker.voice = self.cfg.voice = sid
        self._persist("tts", "voice", sid)
        return {"ok": True, "message": f"声音已换成{voices.name_of(sid)}"}

    def _req_set_speed(self, args: dict) -> dict:
        speed = max(0.6, min(1.6, float(args.get("speed", 1.0))))
        self.speaker.speed = self.cfg.speed = speed
        self._persist("tts", "speed", speed)
        return {"ok": True, "message": f"语速已改成 {speed:g}"}

    def _req_list_devices(self, args: dict) -> dict:
        return {"ok": True, "message": "麦克风：" + "；".join(audio.current_devices(False)) +
                                       "\n扬声器：" + "；".join(audio.current_devices(True))}

    def _req_set_font_size(self, args: dict) -> dict:
        self._set_font(int(args["size"]))
        return {"ok": True, "message": f"字号已改成 {self.font_size}"}

    def _req_set_microphone(self, args: dict) -> dict:
        self._set_mic(str(args["name"]))
        return {"ok": True, "message": f"麦克风已切换到 {self.mic.name}"}

    def _req_set_speaker(self, args: dict) -> dict:
        self._set_speaker(str(args["name"]))
        return {"ok": True, "message": f"扬声器已切换到 {self.player.name}"}
