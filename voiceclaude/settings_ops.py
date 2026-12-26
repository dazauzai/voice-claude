"""The settings behind the rows of a window's settings page and behind the spoken tools (app_requests.py): sound
devices, the reading engine and voice, the sentence end, standby, updates, the whiteboard. No widgets: both windows
use it. A window provides _ask_ok(title, text) and, where it shows them, the _show_* methods."""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from . import access, audio, board_window, config, paths, standby, tts, update, wake
from .app_quit import STANDBY_QUIT_WORDS

log = logging.getLogger("voiceclaude.app")  # the window's logger

FONT_MIN, FONT_MAX = 8, 40


class SettingsOps:
    ENGINE_NAMES = config.TTS_ENGINES

    # ---------- updating ----------

    def _check_update(self) -> dict:
        info = update.check(proxies=self.cfg.update_proxy, mirror=self.cfg.update_mirror)
        self._update_info = info
        return info

    def _update(self, mode: str, path: str = "") -> dict:
        """download: stage the newest version; apply: copy the staged one over the program files; now: both;
        from_zip: stage a zip brought by hand. Never touches .venv, models or the configuration."""
        try:
            if mode == "from_zip":
                staged = update.from_zip(Path(path))
                return {"ok": True, "message": f"压缩包里的 {update.staged_version(staged)} 准备好了；说「应用更新」就换上"}
            if mode in ("download", "now"):
                info = getattr(self, "_update_info", None) or self._check_update()
                if info.get("error"):
                    return {"ok": False, "message": update.words(info)}
                if not info["newer"]:
                    return {"ok": True, "message": update.words(info)}
                staged = update.download(info)
                if mode == "download":
                    return {"ok": True, "message": f"{update.staged_version(staged)} 下载好了（程序文件，几 MB）；应用后重启生效"}
            else:
                staged = update.latest_staged()
                if staged is None:
                    return {"ok": False, "message": "还没下载：先 check_update，再 update download"}
            r = update.apply(staged)
            msg = f"更新到 {r['version']} 了，" + (f"依赖也有变化：退出 voice-claude，{paths.repair_hint()}" if r["requirements_changed"]
                                                else "重启 voice-claude 生效（设置 → 退出，再双击打开）")
            self._note(f"（{msg}）")
            return {"ok": True, "message": msg}
        except Exception as e:
            log.warning("update %s: %s", mode, e)
            return {"ok": False, "message": f"更新没成：{e}"}

    def _undo_update(self) -> dict:
        """Back to the version before the last update (the backup apply made); restart to take effect."""
        try:
            version = update.undo_latest()
        except Exception as e:
            log.warning("undo update: %s", e)
            return {"ok": False, "message": f"没退回去：{e}"}
        msg = f"退回到 {version} 了，重启 voice-claude 生效（设置 → 退出，再双击打开）"
        self._note(f"（{msg}）")
        return {"ok": True, "message": msg}

    def _settings_undo_update(self) -> None:
        backup = update.latest_backup()
        if backup is None:
            self._note("（没有可以退回的版本：还没更新过）")
            return
        version = backup.name[len("backup-"):]
        if not self._ask_ok("退回上一版", f"把程序文件退回到 {version}（更新前的备份）？模型和设置不动，之后要重启。"):
            return
        threading.Thread(target=self._undo_update, daemon=True, name="undo-update").start()

    # ---------- reading aloud and the sentence end ----------

    def _online_voice(self) -> str:
        """The voice id the online engine reads with now ("" for Kokoro)."""
        e = self.cfg.tts_engine
        return "" if e == "kokoro" else getattr(self.cfg, f"{e}_voice") or {"minimax": tts.MiniMax.DEFAULT_VOICE}.get(e, "默认")

    def _set_online_voice(self, engine: str, vid: str) -> None:
        """Written to config and read with at once: the engine is built again with the new voice."""
        setattr(self.cfg, f"{engine}_voice", vid)
        self._persist("tts", f"{engine}_voice", vid)
        self._voice_again(engine)

    def _voice_again(self, engine: str) -> None:
        """This engine's voice or key is another one: it reads with that from the next sentence on."""
        if self.speaker is not None and self.cfg.tts_engine == engine:
            self.speaker.online = self._online_engine()

    def _set_tts_engine(self, engine: str) -> None:
        engine = engine if engine in self.ENGINE_NAMES else "kokoro"
        self.cfg.tts_engine = engine
        self._persist("tts", "engine", engine)
        self._voice_again(engine)

    def _pick_fish_voice(self, want: str) -> tuple[bool, str]:
        """A Fish Audio voice from an id or a name (searched); set as the voice, kept among the recent ones."""
        if not want:
            self._set_online_voice("fish", "")
            return True, "Fish Audio 用它的默认声音"
        if tts.FISH_ID.match(want):
            vid, title = want, tts.fish_title(want)
        else:
            try:
                found = tts.FishAudio.search(want, access.fish_key())
            except Exception as e:
                return False, f"Fish Audio 音色库搜不了：{tts.plain_reason(e)}"
            if not found:
                return False, f"Fish Audio 音色库里没有叫「{want}」的"
            vid, title = found[0]["id"], found[0]["title"]
        self._set_online_voice("fish", vid)
        tts.fish_recent_add(vid, title or want)
        return True, f"声音已换成 {title or want}（{vid}）"

    def _set_read_aloud(self, on: bool) -> str:
        """Answers are read out, or only shown."""
        self.cfg.read_aloud = bool(on)
        self._persist("tts", "read_aloud", bool(on))
        if self.speaker is not None:
            self.speaker.quiet = not on
            if not on:
                self.speaker.stop()
        return "朗读打开了。" if on else "朗读关掉了，只显示文字。"

    def _set_notify(self, on: bool) -> str:
        """Windows notifications while you look at something else (notify.py)."""
        self.cfg.notify = bool(on)
        self._persist("ui", "notify", bool(on))
        return "通知打开了。" if on else "通知关掉了。"

    def _set_keep_awake(self, on: bool) -> None:
        """The service has this one: it asks Windows, and tells the windows what it is now."""
        def change() -> None:
            r = self._safe(self.client.set_keep_awake, bool(on))
            if r and not r.get("ok"):
                self._note(f"（{r.get('message') or '没有改成'}）")
        threading.Thread(target=change, daemon=True, name="keep-awake").start()

    def _show_keep_awake(self, on: bool) -> None:
        """It comes also when only what the computer stays awake for has changed."""
        if on != self.cfg.keep_awake:
            self.cfg.keep_awake = on
            self._show_saved()

    def _set_live_text(self, on: bool) -> str:
        """What you say is shown while you say it (live_text.py), or once you have finished."""
        self.cfg.live_text = bool(on)
        self._persist("audio", "live_text", bool(on))
        return "边说边出字打开了。" if on else "边说边出字关掉了，说完才出字。"

    def _set_end_by(self, mode: str) -> str:
        """停顿模式 (pause) or 说完了模式 (phrase); remembered. The words said back."""
        mode = "phrase" if mode == "phrase" else "pause"
        self.cfg.end_by = mode
        self._persist("audio", "end_by", mode)
        return "好，说「说完了」再发。" if mode == "phrase" else f"好，停 {self.cfg.silence_seconds:g} 秒就发。"

    def _set_silence(self, seconds: float) -> str:
        seconds = round(max(0.5, min(10.0, float(seconds))) * 2) / 2
        self.cfg.silence_seconds = seconds
        if self.endpointer is not None:
            self.endpointer.silence_blocks = int(seconds * audio.SAMPLE_RATE / audio.BLOCK)
        self._persist("audio", "silence_seconds", seconds)
        return f"停顿 {seconds:g} 秒就发。"

    # ---------- saved to config.toml ----------

    def _persist(self, section: str, key: str, value) -> None:
        """Write one setting back to config.toml and show 已保存 on the settings page for two seconds (the same
        spot every time). Any thread: the hint goes through the UI queue."""
        config.save(section, key, value)
        self.ui_q.put(("call", self._show_saved))

    def _show_saved(self, text: str = "已保存") -> None:
        """Any window: a setting was written."""

    def _set_font(self, size: int):
        self.font_size = max(FONT_MIN, min(FONT_MAX, size))
        self._persist("ui", "font_size", self.font_size)
        self.ui_q.put(("font", self.font_size))

    def _set_mic(self, name: str):
        with self.lock:
            try:
                new = audio.Microphone(name, self.audio_q.put)
            except ValueError:  # connected after startup: PortAudio does not know it yet
                self._restart_audio(name, self.player.name.strip())
                new = self.mic
            else:
                new.start()
                old, self.mic = self.mic, new
                if old:
                    old.stop()
            self.endpointer.reset()
        self._persist("audio", "microphone", name.strip())  # your choice, even when it is not there right now
        if name.strip().lower() in new.name.lower():
            self._note(f"麦克风已切换到 {new.name}")
        else:
            self._note(f"没找到麦克风「{name}」，先用 {new.name}；它接上后再选一次。")
        self.ui_q.put(("devices", self.mic.name, self.player.name))

    def _set_speaker(self, name: str):
        with self.lock:
            try:
                self.player.set_device(name)
            except ValueError:  # connected after startup: PortAudio does not know it yet
                self._restart_audio(self.mic.name.strip(), name)
            audio.OUTPUT_DEVICE = self.player.device
        self._persist("audio", "speaker", name.strip())  # your choice, even when it is not there right now: it used to
        # keep the fallback's name (Realtek) here, and the choice was lost for good
        if name.strip().lower() in self.player.name.lower():
            self._note(f"扬声器已切换到 {self.player.name}")
        else:
            self._note(f"没找到扬声器「{name}」，先用 {self.player.name}；它接上后再选一次。")
        self.ui_q.put(("devices", self.mic.name, self.player.name))

    def _restart_audio(self, mic_name: str, speaker_name: str) -> None:
        """A device connected after startup: close the microphone and the speaker, start PortAudio again so it sees
        it, and open both again (the one asked for must be there now; the other falls back to the default if it went
        away). What was being said stops."""
        with self.lock:
            if self.speaker is not None:
                self.speaker.stop()
            if self.mic is not None:
                self.mic.stop()
            old = self.player
            if old is not None:
                old.close()
                old.thread.join(1.0)
            audio.restart_portaudio()
            self.player = audio.Player(speaker_name, fallback=True)
            audio.OUTPUT_DEVICE = self.player.device
            if self.speaker is not None:
                self.speaker.replace_player(self.player)
            self.mic = audio.Microphone(mic_name, self.audio_q.put, fallback=True)
            self.mic.start()

    # ---------- standby (the wake word) ----------

    def _wake_problem(self) -> str:
        """Why standby could not listen for the wake word, or ""."""
        if not wake.model_ready():
            return f"唤醒词模型没下载，{paths.repair_hint()}"
        keyword, threshold = self.wake_settings()
        try:
            wake.keyword_lines(keyword, threshold)
        except wake.WakeWordError as e:
            return str(e)
        return ""

    def _set_standby_on_quit(self, value: str) -> None:
        value = value if value in STANDBY_QUIT_WORDS else "ask"
        self.cfg.standby_on_quit = value
        self._persist("ui", "standby_on_quit", value)

    def _stop_standby(self):
        try:
            standby.stop_standby()
        except Exception as e:
            self._note(f"（没能关掉值守：{e}）")
            return
        self.from_standby = False  # no standby to go back to: the window stays until you close it
        self._note("（值守关掉了；窗口关掉以后不再听唤醒词）")

    def _enter_standby(self):
        """Close this window and leave only the wake word listening (once the quit is confirmed)."""
        problem = self._wake_problem()
        if problem:
            self._note(f"（不能进入值守：{problem}）")
            return
        self._request_quit(then=standby.start_standby)

    def _set_autostart(self, on: bool):
        keyword, _ = self.wake_settings()
        problem = self._wake_problem() if on else ""
        if problem:
            self._note(f"（不能开机自动进入值守：{problem}）")
            self._show_autostart(False)
            return
        if on and not self._ask_ok("开机自动进入值守",
                             f"登录 Windows 后自动进入值守：麦克风一直开着，听到「{keyword}」才打开窗口。\n打开吗？"):
            self._show_autostart(False)
            return
        try:
            standby.set_autostart(on)
        except Exception as e:
            log.warning("autostart: %s", e)
            self._note(f"（开机自动进入值守没设好：{e}）")
        self._show_autostart(standby.autostart_enabled())

    def _show_autostart(self, on: bool) -> None:
        """Any window: whether standby starts with Windows, as it is now."""

    # ---------- things that open ----------

    def _open_board(self, line: str = ""):
        """The whiteboard of a conversation's project (the active one unless given), in its own window. 打开白板, the
        settings row, or a line asking to look at a board nobody shows."""
        line = line or str(getattr(self.client, "active", "") or "")
        if not line or self._gone():
            self._note("（没有连上后台服务，白板打不开）")
            return "没有连上后台服务，白板打不开"
        try:
            b = self.client.board_of(line)
            if not b.get("ok"):
                self._note(f"（{b.get('message') or '白板打不开'}）")
                return str(b.get("message") or "白板打不开")
            outcome = board_window.open_board(str(b["project"]), str(b["name"]))
            if outcome in (board_window.OPENED, board_window.FRONT, board_window.COMING):
                self._yield_to_board()
            return outcome
        except Exception as e:
            log.warning("board window: %s", e)
            self._note(f"（白板打不开：{e}）")
            return f"白板打不开：{e}"

    def _open_records(self):
        """The records folder: one <project>.md per project, voice-claude's long-term memory (written by the lines'
        record tool, read back into their prompts)."""
        try:
            paths.RECORDS_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(paths.RECORDS_DIR))
        except Exception as e:
            self._open_problem(f"无法打开：{e}")

    def _open_config(self) -> None:
        try:
            os.startfile(str(config.user_config_path()))
        except Exception as e:
            self._open_problem(f"无法打开：{e}")

    def _open_problem(self, text: str) -> None:
        self._note(f"（{text}）")

    def _yield_to_board(self) -> None:
        """The board was just put in front: a window that is always on top must let it."""
