"""The settings area of the window (docs/architecture.md, "The window"): the 设置 page with its rows, the 权限
sub-page and the AI 服务商 page, and the setters those rows (and the daemon's spoken tools) call: font, devices,
reading engine and voice, the pet, the sentence end, standby, updates. Mixed into App; separate because it is the
largest, most self-contained part of the window and none of the voice flow depends on how it looks."""
from __future__ import annotations

import logging
import os
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from . import __version__, access, audio, board_window, config, paths, personas, pet as petmod, pet_packs, standby, tts, update, usage_view, wake
from .app_quit import STANDBY_QUIT_WORDS, ask_ok
from .ui_access import AccessPage, describe as describe_access, describe_is_error
from .ui_theme import COLORS, PERMISSION_NAMES, PERMISSION_WORDS, permissions_summary
from .ui_widgets import CheckRow, NavGroup, Segmented, flat_button, header_padx, page_header, place_button, style_button

log = logging.getLogger("voiceclaude.app")  # the window's logger: tests watch voiceclaude.app's log

FONT_MIN, FONT_MAX = 8, 40
CONFIG_CAPTION = "快捷键、停顿时长、朗读声音和服务参数"


class SettingsPageMixin:
    """The settings pages and the setters behind their rows. Needs App's state, widgets and queues (self.cfg, self.theme,
    self.ui_q, self.speaker, …); every method runs on the Tk thread unless its docstring says otherwise."""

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
                return {"ok": True, "message": f"压缩包里的 {update.staged_version(staged)} 准备好了；说「应用更新」或点设置里的更新"}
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
            msg = f"更新到 {r['version']} 了，重启 voice-claude 生效（设置 → 退出，再双击打开）"
            if r["requirements_changed"]:
                msg += "；依赖有变化，重启前先双击 install.bat"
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
        if not ask_ok(self.root, "退回上一版", f"把程序文件退回到 {version}（更新前的备份）？模型和设置不动，之后要重启。"):
            return
        threading.Thread(target=self._undo_update, daemon=True, name="undo-update").start()

    def _settings_check_update(self) -> None:
        """The settings row's button: check, say, and turn the button into 更新到 X when there is one."""
        def work():
            info = self._check_update()
            self.ui_q.put(("note", f"（{update.words(info)}）"))
            if info.get("newer"):
                self.ui_q.put(("call", lambda: self._update_button.config(text=f"更新到 {info['latest']}", command=self._settings_update)))
        threading.Thread(target=work, daemon=True, name="check-update").start()

    def _settings_update(self) -> None:
        self._update_button.config(state="disabled", text="更新中…")

        def work():
            r = self._update("now")
            self.ui_q.put(("note", f"（{r['message']}）"))
            self.ui_q.put(("call", lambda: self._update_button.config(state="normal", text="检查更新", command=self._settings_check_update)))
        threading.Thread(target=work, daemon=True, name="update").start()

    # ---------- reading, the pet and the sentence end (settings page rows and spoken tools) ----------

    def _online_voice(self) -> str:
        """The voice id the online engine reads with now ("" for Kokoro)."""
        e = self.cfg.tts_engine
        if e == "minimax":
            return self.cfg.minimax_voice or tts.MiniMax.DEFAULT_VOICE
        if e == "openai":
            return self.cfg.openai_voice or "alloy"
        if e == "fish":
            return self.cfg.fish_voice or "默认"
        return ""

    def _set_online_voice(self, engine: str, vid: str) -> None:
        """Written to config and read with at once: the engine is built again with the new voice."""
        if engine == "minimax":
            self.cfg.minimax_voice = vid
            self._persist("tts", "minimax_voice", vid)
        elif engine == "fish":
            self.cfg.fish_voice = vid
            self._persist("tts", "fish_voice", vid)
        else:
            self.cfg.openai_voice = vid
            self._persist("tts", "openai_voice", vid)
        if self.speaker is not None and self.cfg.tts_engine == engine:
            self.speaker.online = self._online_engine()

    def _set_tts_engine(self, engine: str) -> None:
        engine = engine if engine in self.ENGINE_NAMES else "kokoro"
        self.cfg.tts_engine = engine
        self._persist("tts", "engine", engine)
        if self.speaker is not None:
            self.speaker.online = self._online_engine()
        if hasattr(self, "engine_var"):
            self.engine_var.set(self.ENGINE_NAMES[engine])

    def _save_fish(self) -> None:
        key = self.fish_key_entry.get().strip()
        ok, msg = access.set_fish_key(key)
        self._key_result(self.fish_key_state, ok, f"已保存（…{key[-4:]}）" if ok else msg)
        if ok:
            self.fish_key_entry.delete(0, "end")
            self._show_saved()
            if self.cfg.tts_engine == "fish" and self.speaker is not None:
                self.speaker.online = self._online_engine()

    def _save_fish_voice(self) -> None:
        """The settings page's voice box: an id is kept as is; a name is searched in the library (off the Tk thread)."""
        want = self.fish_voice_entry.get().strip()

        self._key_result(self.fish_voice_state, True, "在找…")

        def work():
            ok, msg = self._pick_fish_voice(want)
            self.ui_q.put(("call", lambda: self._key_result(self.fish_voice_state, ok, msg)))
        threading.Thread(target=work, daemon=True, name="fish-voice").start()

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

    def _switch_persona(self) -> None:
        """The page's 切换: through the service, so the style reaches every line's prompt too."""
        name = self.persona_var.get().strip()
        if not name or name == "无" or name not in personas.names():
            self._key_result(self.persona_state, False, "先选一个人设")
            return
        self._key_result(self.persona_state, True, "在切…")

        def work():
            try:
                r = self.client.persona_switch(name)
                ok, msg = bool(r.get("ok")), str(r.get("message") or "")
            except Exception as e:
                ok, msg = False, f"没切成：{e}"
            self.ui_q.put(("call", lambda: (self._key_result(self.persona_state, ok, msg), ok and self._show_saved())))
        threading.Thread(target=work, daemon=True, name="persona").start()

    def _save_minimax(self) -> None:
        key = self.minimax_key_entry.get().strip()
        ok, msg = access.set_minimax_key(key, self.minimax_group_entry.get())
        self._key_result(self.minimax_key_state, ok, f"已保存（…{key[-4:]}）" if ok else msg)
        if ok:
            self.minimax_key_entry.delete(0, "end")
            self._show_saved()
            if self.cfg.tts_engine == "minimax" and self.speaker is not None:
                self.speaker.online = self._online_engine()

    def _pet_action(self, key: str) -> None:
        """Tk thread. pet_come: to the mouse; pet_home: back where it lives; pet_hide / pet_show: off and on (kept)."""
        if self.pet is None:
            return
        if key == "pet_hide":
            self._set_pet(False)
        elif key == "pet_show":
            self._set_pet(True)
        elif key == "pet_home":
            self.pet.home()
        elif key == "pet_come":
            if not self.pet.shown:
                self._set_pet(True)
            x, y = self.root.winfo_pointerxy()
            self.pet.go(x, y)

    def _yield_to_board(self) -> None:
        """The board was just put in front: the main window and the pet are topmost and would sit on it, so they
        stop being topmost until this window gets the focus again (then _set_topmost's setting is back)."""
        self._yielded = True
        self.root.attributes("-topmost", False)
        if self.pet is not None:
            self.pet.win.attributes("-topmost", False)
            if self.pet.bubble.shown:
                self.pet.bubble.win.attributes("-topmost", False)

    def _unyield(self) -> None:
        if not getattr(self, "_yielded", False):
            return
        self._yielded = False
        if self.topmost_var.get():
            self.root.attributes("-topmost", True)
        if self.pet is not None:
            self.pet.win.attributes("-topmost", True)
            self.pet.bubble.win.attributes("-topmost", True)

    def _set_pet_pack(self, name: str) -> str:
        """Tk thread: show another pet pack (or the bundled one for "" / 默认) and keep the choice."""
        picture, face_dir, pack = pet_packs.resolve(name)
        if pet_packs.clean_name(name) and not pack:
            return f"没有叫「{name}」的桌宠包。{pet_packs.listing(self.cfg.pet_pack)}"
        self.cfg.pet_pack = pack
        self._persist("ui", "pet_pack", pack)
        if hasattr(self, "pet_pack_var"):
            self.pet_pack_var.set(pack or "默认")
        if self.pet is not None:
            self.pet.load_pack(picture, face_dir, pack)
        return f"桌宠换成「{pack}」了" if pack else "桌宠换回自带的了"

    def _set_pet(self, on: bool) -> None:
        on = bool(on)
        self.pet_var.set(on)
        petmod.save_on(on)
        if self.pet is not None:
            self.pet.show(on)

    def _set_end_by(self, mode: str) -> str:
        """停顿模式 (pause) or 说完了模式 (phrase); remembered. The words said back."""
        mode = "phrase" if mode == "phrase" else "pause"
        self.cfg.end_by = mode
        self._persist("audio", "end_by", mode)
        if hasattr(self, "end_by_var"):
            self.end_by_var.set(mode == "phrase")
        return "好，说「说完了」再发。" if mode == "phrase" else f"好，停 {self.cfg.silence_seconds:g} 秒就发。"

    def _set_silence(self, seconds: float) -> str:
        seconds = round(max(0.5, min(10.0, float(seconds))) * 2) / 2
        self.cfg.silence_seconds = seconds
        if self.endpointer is not None:
            self.endpointer.silence_blocks = int(seconds * audio.SAMPLE_RATE / audio.BLOCK)
        self._persist("audio", "silence_seconds", seconds)
        if hasattr(self, "silence_label"):
            self.silence_label.config(text=f"{seconds:g} 秒")
        return f"停顿 {seconds:g} 秒就发。"

    # ---------- settings ----------

    def _persist(self, section: str, key: str, value) -> None:
        """Write one setting back to config.toml and show 已保存 on the settings page for two seconds (the same
        spot every time). Any thread: the hint goes through the UI queue."""
        config.save(section, key, value)
        self.ui_q.put(("call", self._show_saved))

    def _show_saved(self, text: str = "已保存") -> None:
        lab = getattr(self, "saved_hint", None)
        if lab is None:
            return
        if not getattr(self, "_saved_hint_after", None):  # a fresh hint; a rebuilt page keeps the remaining time
            self._saved_until = max(getattr(self, "_saved_until", 0.0), time.monotonic() + 2.0)
        lab.config(text=text)
        if self._saved_hint_after:
            lab.after_cancel(self._saved_hint_after)
        left = max(100, int((self._saved_until - time.monotonic()) * 1000))
        self._saved_hint_after = lab.after(left, lambda: (lab.config(text=""), setattr(self, "_saved_hint_after", None)))

    def _key_result(self, label: tk.Label, ok: bool, text: str) -> None:
        """The line by a key row: green 已保存（…末四位）or the red reason; stays until the next action there."""
        label.config(text=text, fg=COLORS["state_listen"] if ok else COLORS["state_error"])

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

    # ----- the settings area: 设置, its 权限 sub-page, the AI 服务商 page -----
    def _page_frame(self, name: str, title: str, on_back) -> tuple[tk.Frame, tk.Frame, tk.Canvas]:
        """A page of the settings area: a fixed [←] 标题 header over a scrolling body. Returns (page, body, canvas)."""
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_card"]
        page = tk.Frame(self.card_frame, bg=bg)
        self.pages[name] = page
        head = page_header(page, t, title, on_back, bg)
        head.pack(side="top", fill="x", padx=header_padx(t), pady=(px(12), px(8)))
        canvas = tk.Canvas(page, bg=bg, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(page, orient="vertical", command=canvas.yview, style="Flat.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", pady=px(4))
        canvas.pack(side="left", fill="both", expand=True)
        body = tk.Frame(canvas, bg=bg)
        item = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(item, width=e.width))
        page.head = head
        return page, body, canvas

    def _build_settings(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_card"]
        page, body, self.settings_canvas = self._page_frame("settings", "设置", self._close_page)
        self.settings_body = body
        pad = px(16)

        def group(title, top=px(24)):
            tk.Label(body, text=title, font=t.font("sub"), fg=COLORS["text_primary"], bg=bg, anchor="w").pack(
                fill="x", padx=pad, pady=(top, px(8)))
            g = tk.Frame(body, bg=bg)
            g.pack(fill="x", padx=pad)
            return g

        def row(parent, name):
            r = tk.Frame(parent, bg=bg)
            r.pack(fill="x", pady=(0, px(4)))
            tk.Label(r, text=name, anchor="w", font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg).pack(side="left")
            return r

        self.saved_hint = tk.Label(body, text="", font=t.font("cap"), fg=COLORS["state_listen"], bg=bg, anchor="e")
        self.saved_hint.pack(fill="x", padx=pad, pady=(px(2), 0))
        self._saved_hint_after = None
        if time.monotonic() < getattr(self, "_saved_until", 0.0):  # the page was rebuilt (a font change) mid-hint
            self._show_saved()
        nav = NavGroup(body, t, bg)
        nav.pack(fill="x", padx=pad, pady=(px(4), 0))
        self.access_nav = nav.add("AI 服务商", lambda: self._open_access())
        self.perm_nav = nav.add("权限", self._open_permissions)

        self.usage_box = group("用量")
        self._paint_usage(self.usage_snapshot)

        g = group("声音")
        r = row(g, "麦克风")
        self.mic_var = tk.StringVar(value=self._devices[0])
        self.mic_box = ttk.Combobox(r, textvariable=self.mic_var, values=audio.list_devices(False), state="readonly",
                                    style="Card.TCombobox", font=t.font("ctrl"),
                                    postcommand=lambda: self.mic_box.configure(values=audio.current_devices(False)))
        self.mic_box.bind("<<ComboboxSelected>>", lambda e: threading.Thread(target=self._set_mic, args=(self.mic_var.get(),), daemon=True).start())
        self.mic_box.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(3))
        r = row(g, "扬声器")
        self.spk_var = tk.StringVar(value=self._devices[1])
        self.spk_box = ttk.Combobox(r, textvariable=self.spk_var, values=audio.list_devices(True), state="readonly",
                                    style="Card.TCombobox", font=t.font("ctrl"),
                                    postcommand=lambda: self.spk_box.configure(values=audio.current_devices(True)))
        self.spk_box.bind("<<ComboboxSelected>>",
                          lambda e: threading.Thread(target=self._set_speaker, args=(self.spk_var.get(),), daemon=True).start())
        self.spk_box.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(3))

        g = group("朗读", top=px(36))  # a little further from the speaker box: the two were easy to mix up
        r = row(g, "引擎")
        self.engine_var = tk.StringVar(value=self.ENGINE_NAMES.get(self.cfg.tts_engine, self.ENGINE_NAMES["kokoro"]))
        by_name = {v: k for k, v in self.ENGINE_NAMES.items()}
        box = ttk.Combobox(r, textvariable=self.engine_var, values=list(self.ENGINE_NAMES.values()), state="readonly",
                           style="Card.TCombobox", font=t.font("ctrl"))
        box.bind("<<ComboboxSelected>>", lambda e: self._set_tts_engine(by_name.get(self.engine_var.get(), "kokoro")))
        box.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(3))
        # the key rows: paste → 保存 → the answer on the line under the row (green 已保存（…末四位）or the red reason)
        def key_state(parent, text):
            lab = tk.Label(parent, text=text, font=t.font("cap"), fg=COLORS["text_secondary"], bg=bg, anchor="e")
            lab.pack(fill="x", pady=(0, px(6)))
            return lab

        def entry(parent, masked=False):
            e = tk.Entry(parent, show="•" if masked else "", font=t.font("ctrl"), bg=COLORS["bg_card"], fg=COLORS["text_primary"],
                         relief="flat", highlightthickness=1, highlightbackground=COLORS["stroke_control"],
                         highlightcolor=COLORS["accent"], insertbackground=COLORS["text_primary"])
            e.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(4))
            return e

        key, group_id = access.minimax_key()
        r = row(g, "MiniMax key")
        self.minimax_key_entry = entry(r, masked=True)
        r = row(g, "MiniMax GroupId")
        b = flat_button(r, t, "保存", self._save_minimax)
        place_button(b, t, side="right", padx=(px(8), 0))
        self.minimax_group_entry = entry(r)
        self.minimax_group_entry.insert(0, group_id)
        self.minimax_key_state = key_state(g, f"已填（{access.mask(key)}）" if key else "没填")
        self.minimax_key_entry.bind("<Return>", lambda e: self._save_minimax())
        self.minimax_group_entry.bind("<Return>", lambda e: self._save_minimax())
        fish = access.fish_key()
        r = row(g, "Fish Audio key")
        b = flat_button(r, t, "保存", self._save_fish)
        place_button(b, t, side="right", padx=(px(8), 0))
        self.fish_key_entry = entry(r, masked=True)
        self.fish_key_entry.bind("<Return>", lambda e: self._save_fish())
        self.fish_key_state = key_state(g, f"已填（{access.mask(fish)}）" if fish else "没填")
        r = row(g, "Fish 音色 id 或名字")
        b = flat_button(r, t, "保存", self._save_fish_voice)
        place_button(b, t, side="right", padx=(px(8), 0))
        self.fish_voice_entry = entry(r)
        self.fish_voice_entry.insert(0, self.cfg.fish_voice)
        self.fish_voice_entry.bind("<Return>", lambda e: self._save_fish_voice())
        self.fish_voice_state = key_state(g, (f"现在：{tts.fish_title(self.cfg.fish_voice) or self.cfg.fish_voice}" if self.cfg.fish_voice else "默认声音"))

        g = group("人设")
        r = row(g, "现在")
        self.persona_var = tk.StringVar(value=personas.current()[0] or "无")
        self.persona_box = ttk.Combobox(r, textvariable=self.persona_var, values=personas.names() or ["无"], state="readonly",
                                        style="Card.TCombobox", font=t.font("ctrl"),
                                        postcommand=lambda: self.persona_box.configure(values=personas.names() or ["无"]))
        b = flat_button(r, t, "切换", self._switch_persona)
        place_button(b, t, side="right", padx=(px(8), 0))
        self.persona_box.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(3))
        self.persona_state = key_state(g, "口头说「建一个人设」，线路带你建；程序不预置" if not personas.names() else "")

        g = group("断句")
        r = row(g, "停顿")
        b = flat_button(r, t, "＋", lambda: self._set_silence(self.cfg.silence_seconds + 0.5), padx=10)
        place_button(b, t, side="right")
        self.silence_label = tk.Label(r, text=f"{self.cfg.silence_seconds:g} 秒", font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg)
        self.silence_label.pack(side="right")
        b = flat_button(r, t, "－", lambda: self._set_silence(self.cfg.silence_seconds - 0.5), padx=10)
        place_button(b, t, side="right")
        self.end_by_var = tk.BooleanVar(value=self.cfg.end_by == "phrase")
        CheckRow(body, t, "说「说完了」再发", self.end_by_var, lambda on: self._set_end_by("phrase" if on else "pause"), bg).pack(
            fill="x", padx=(pad - px(2), pad), pady=(px(2), 0))

        g = group("唤醒词")
        keyword, _ = self.wake_settings()
        r = row(g, f"「{keyword}」")
        problem = self._wake_problem()
        tk.Label(r, text=problem or "可用", font=t.font("cap"), fg=COLORS["state_error"] if problem else COLORS["text_secondary"],
                 bg=bg).pack(side="right")
        r = row(g, "退出时")
        self.standby_quit_var = tk.StringVar(value=STANDBY_QUIT_WORDS.get(getattr(self.cfg, "standby_on_quit", "ask"), STANDBY_QUIT_WORDS["ask"]))
        by_word = {v: k for k, v in STANDBY_QUIT_WORDS.items()}
        sq = ttk.Combobox(r, textvariable=self.standby_quit_var, values=list(STANDBY_QUIT_WORDS.values()), state="readonly",
                          style="Card.TCombobox", font=t.font("ctrl"), width=14)
        sq.bind("<<ComboboxSelected>>", lambda e: self._set_standby_on_quit(by_word.get(self.standby_quit_var.get(), "ask")))
        sq.pack(side="right", ipady=px(3))
        self.autostart_var = tk.BooleanVar(value=standby.autostart_enabled())
        CheckRow(body, t, "开机自动进入值守", self.autostart_var, self._set_autostart, bg).pack(
            fill="x", padx=(pad - px(2), pad), pady=(px(2), 0))
        b = flat_button(body, t, "现在进入值守", self._enter_standby)
        place_button(b, t, anchor="w", padx=pad, pady=(px(4), 0))
        if standby.standby_running():
            b = flat_button(body, t, "关掉值守", self._stop_standby)
            place_button(b, t, anchor="w", padx=pad, pady=(px(4), 0))

        g = group("显示")
        r = row(g, "字号")
        self.font_plus = flat_button(r, t, "A+", lambda: self._set_font(self.font_size + 1), padx=10)
        place_button(self.font_plus, t, side="right")
        self.font_label = tk.Label(r, text=str(self.font_size), width=3, font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg)
        self.font_label.pack(side="right")
        self.font_minus = flat_button(r, t, "A−", lambda: self._set_font(self.font_size - 1), padx=10)
        place_button(self.font_minus, t, side="right")
        for b, at_limit in ((self.font_minus, self.font_size <= FONT_MIN), (self.font_plus, self.font_size >= FONT_MAX)):
            if at_limit:
                style_button(b, t, "disabled")
        # in the body, not the group: their 2 px focus ring sits outside the column, so the text lines up with 字号
        ring = (pad - px(2), pad - px(2))
        CheckRow(body, t, "始终置顶", self.topmost_var, self._set_topmost, bg).pack(fill="x", padx=ring, pady=(px(2), 0))
        CheckRow(body, t, "操作桌面时缩到角落", self.aside_var, self._set_aside, bg).pack(fill="x", padx=ring, pady=(px(2), 0))
        CheckRow(body, t, "显示快捷键提示", self.hints_var, self._set_hints, bg).pack(fill="x", padx=ring)
        CheckRow(body, t, "桌宠", self.pet_var, self._set_pet, bg).pack(fill="x", padx=ring)
        r = tk.Frame(body, bg=bg)
        r.pack(fill="x", padx=ring, pady=(0, px(4)))
        tk.Label(r, text="桌宠包", anchor="w", font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg).pack(side="left")
        self.pet_pack_var = tk.StringVar(value=self.cfg.pet_pack or "默认")
        self.pet_pack_box = ttk.Combobox(r, textvariable=self.pet_pack_var, values=["默认"] + pet_packs.names(), state="readonly",
                                         style="Card.TCombobox", font=t.font("ctrl"),
                                         postcommand=lambda: self.pet_pack_box.configure(values=["默认"] + pet_packs.names()))
        self.pet_pack_box.bind("<<ComboboxSelected>>", lambda e: self._set_pet_pack(self.pet_pack_var.get()))
        self.pet_pack_box.pack(side="right", fill="x", expand=True, padx=(px(16), 0), ipady=px(3))

        g = group("高级")
        r = row(g, f"版本 {__version__}")
        self._update_button = flat_button(r, t, "检查更新", self._settings_check_update)
        place_button(self._update_button, t, side="right")
        self._undo_button = flat_button(r, t, "退回上一版", self._settings_undo_update)
        place_button(self._undo_button, t, side="right")
        if update.latest_backup() is None:
            self._undo_button.config(state="disabled")
        r = row(g, "白板")
        b = flat_button(r, t, "打开", self._open_board)
        place_button(b, t, side="right")
        r = row(g, "记录")
        b = flat_button(r, t, "打开", self._open_records)
        place_button(b, t, side="right")
        r = row(g, "配置文件")
        b = flat_button(r, t, "打开", self._open_config)
        place_button(b, t, side="right")
        self.config_caption = tk.Label(g, text=CONFIG_CAPTION, font=t.font("cap"), fg=COLORS["text_secondary"], bg=bg,
                                       anchor="w", justify="left")
        self.config_caption.pack(fill="x")
        self.config_caption.bind("<Configure>", lambda e: self.config_caption.configure(wraplength=max(100, e.width - 4)))

        tk.Frame(body, bg=COLORS["stroke_divider"], height=1).pack(fill="x", padx=pad, pady=(px(24), px(16)))
        b = flat_button(body, t, "退出 voice-claude", self._request_quit)
        place_button(b, t, anchor="w", padx=pad, pady=(0, pad))
        self._paint_access_summary()
        self._refresh_permissions()

    def _build_permissions(self):
        t, px = self.theme, self.theme.px
        bg = COLORS["bg_card"]
        page, body, self.perm_canvas = self._page_frame("permissions", "权限", lambda: self._show_page("settings"))
        pad = px(16)
        self.perm_message = tk.Label(body, text="", font=t.font("cap"), fg=COLORS["state_error"], bg=bg, anchor="w")
        self.transparent_var = tk.BooleanVar(value=self.transparent)
        self.transparent_row = CheckRow(body, t, "通透模式", self.transparent_var, self._set_transparent, bg)
        self.transparent_row.pack(fill="x", padx=(pad - px(2), pad), pady=(px(4), 0))
        self.perm_table = tk.Frame(body, bg=bg)
        self.perm_table.pack(fill="x", padx=pad, pady=(px(4), pad))
        self.perm_widgets: dict[str, Segmented] = {}
        self._perm_rows: list[tuple[tk.Frame, tk.Label, Segmented]] = []
        options = [(k, PERMISSION_WORDS[k]) for k in ("ask", "allow", "deny")]
        for name, spoken in config.PERMISSION_LABELS.items():
            r = tk.Frame(self.perm_table, bg=bg)
            lab = tk.Label(r, text=PERMISSION_NAMES.get(name, spoken), anchor="w", font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg)
            seg = Segmented(r, t, options, self.cfg.permissions.get(name, "ask"), lambda v, name=name: self._change_permission(name, v), bg)
            self.perm_widgets[name] = seg
            self._perm_rows.append((r, lab, seg))
        self._perm_stacked = None
        self.perm_table.bind("<Configure>", lambda e: self._layout_permissions(e.width))
        self._layout_permissions(0)

    def _layout_permissions(self, width: int):
        """Name left, switch right; when the widest pair does not fit, the whole table goes name-over-switch."""
        px = self.theme.px
        need = max(l.winfo_reqwidth() for _, l, _ in self._perm_rows) + px(8) + max(s.winfo_reqwidth() for _, _, s in self._perm_rows)
        stacked = width > 1 and need > width
        if stacked == self._perm_stacked:
            return
        self._perm_stacked = stacked
        for r, lab, seg in self._perm_rows:
            for w in (r, lab, seg):
                w.pack_forget()
            r.pack(fill="x", pady=(px(10) if stacked else px(4), 0))
            if stacked:
                lab.pack(anchor="w")
                seg.pack(anchor="w", pady=(px(4), 0))
            else:
                lab.pack(side="left")
                seg.pack(side="right")

    def _build_access(self):
        self.access_page = AccessPage(self.card_frame, self.theme, self.client, lambda fn: self.ui_q.put(("call", fn)),
                                      self._access_back, self._on_access_info,
                                      lambda text: self.speaker.say(text) if self.speaker is not None else None)
        self.pages["access"] = self.access_page

    def _rebuild_settings_area(self):
        """A font change: the three pages are built again at the new size (their marks, switches and gaps are sized
        when built). The page that was open stays open, the settings page keeps its scroll position."""
        current = self.page
        try:
            top = self.settings_canvas.yview()[0]
        except tk.TclError:
            top = 0.0
        for name in ("settings", "permissions", "access"):
            p = self.pages.pop(name, None)
            if p is not None:
                p.destroy()
        self.perm_widgets = {}  # the old switches went with their page
        self._build_settings()
        self._build_permissions()
        self._build_access()
        self.page = ""  # nothing is packed in the card now except, maybe, the transcript
        self._show_page(current)
        if current == "access":
            self.access_page.show(self._access_info)
        self.settings_canvas.update_idletasks()
        self.settings_canvas.yview_moveto(top)

    # ----- pages -----
    def _show_page(self, name: str):
        if name == self.page:
            return
        self._close_panel()
        if self.page == "access":
            self.access_page.on_hide()
        for n, p in self.pages.items():
            if n == name:
                p.pack(fill="both", expand=True)
            else:
                p.pack_forget()
        self.page = name
        style_button(self.btn_settings, self.theme, "secondary" if name == "transcript" else "selected")
        if name != "transcript":
            self.pages[name].focus_set()  # Tab then starts at the page's ← (not at a control in the middle)

    def _close_page(self):
        self._show_page("transcript")

    def _toggle_settings(self):
        """The bar's 设置 and Ctrl+, open and close the whole settings area in one step."""
        if self.page != "transcript":
            self._close_page()
        else:
            self._open_settings()

    def _reload_permissions(self):
        try:  # the daemon may have changed the table since we started (spoken permission changes)
            self.cfg.permissions = config.load().permissions
        except Exception:
            log.debug("could not reload permissions", exc_info=True)
        self._refresh_permissions()

    def _wake_problem(self) -> str:
        """Why standby could not listen for the wake word, or ""."""
        if not wake.model_ready():
            return "唤醒词模型没下载"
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

    def _open_settings(self):
        self._close_panel()
        self._reload_permissions()
        self.config_caption.configure(text=CONFIG_CAPTION, fg=COLORS["text_secondary"])
        self._paint_access_summary()
        self._show_page("settings")
        self._fetch_usage()

    def _usage_changed(self):
        if self.page == "settings":
            self._fetch_usage()

    def _fetch_usage(self):
        """Today's and this run's totals and Claude's quota from the service, off the UI thread."""
        fn = getattr(self.client, "usage", None)
        if fn is None or not self.ready or self.daemon_gone:
            return

        def go():
            try:
                snap = fn()
            except Exception as e:
                log.info("usage: %s", e)
                return
            if isinstance(snap, dict) and snap.get("ok", True):
                self.ui_q.put(("call", lambda: self._paint_usage(snap)))
        threading.Thread(target=go, daemon=True, name="usage").start()

    def _paint_usage(self, snap: dict | None):
        self.usage_snapshot = snap
        box = getattr(self, "usage_box", None)
        if box is None or not box.winfo_exists():
            return
        for w in box.winfo_children():
            w.destroy()
        t, px, bg = self.theme, self.theme.px, COLORS["bg_card"]
        access = self._access_info or {}
        method = str(access.get("method", "")) if str(access.get("provider") or "claude") == "claude" else ""
        rows = usage_view.settings_rows(snap, method) if snap is not None else [("用量", "正在读取…", False)]
        for name, value, warn in rows:
            tk.Label(box, text=name, anchor="w", font=t.font("ctrl"), fg=COLORS["text_primary"], bg=bg).pack(fill="x")
            v = tk.Label(box, text=value, anchor="w", justify="left", font=t.font("cap"), bg=bg,
                         fg=COLORS["state_ask"] if warn else COLORS["text_secondary"])
            v.pack(fill="x", pady=(0, px(6)))
            v.bind("<Configure>", lambda e, v=v: v.configure(wraplength=max(100, e.width - 4)))

    def _open_permissions(self):
        self._reload_permissions()
        self.perm_message.pack_forget()
        self._show_page("permissions")

    def _set_transparent(self, on: bool):
        """The 通透模式 row says the same fixed phrase as 打开 / 关闭通透模式. The service asks out loud before it
        turns the mode on, so the row only ever shows what the service reports."""
        self.transparent_var.set(self.transparent)
        if not self.ready or self.daemon_gone:
            self.perm_message.configure(text="后台服务未连接")
            self.perm_message.pack(fill="x", padx=self.theme.px(16), pady=(0, self.theme.px(8)), before=self.transparent_row)
            return
        threading.Thread(target=self._phrase, args=("transparent_on" if on else "transparent_off",), daemon=True).start()
        if on:
            self._close_page()  # the request comes as a card on the transcript

    def _show_transparent(self, on: bool):
        self.transparent = on
        if hasattr(self, "transparent_var"):
            self.transparent_var.set(on)
        if on:
            self.transparent_label.pack(side="right", before=self.status_label, padx=(self.theme.px(8), 0))
        else:
            self.transparent_label.pack_forget()
        if hasattr(self, "perm_nav"):
            self._refresh_permissions()

    def _refresh_permissions(self):
        self.perm_nav.set_value(permissions_summary(self.cfg.permissions, self.transparent))
        for name, seg in getattr(self, "perm_widgets", {}).items():
            seg.set_value(self.cfg.permissions.get(name, "ask"))

    def _change_permission(self, name: str, value: str):
        """Not a direct edit of config.toml: the sentence goes to the line as if you had said it, so Claude asks
        out loud ("要把点击改成允许，可以吗？") exactly like a spoken change would."""
        label = PERMISSION_NAMES.get(name, config.PERMISSION_LABELS.get(name, name))
        sent, why = self._send_text(f"把{label}的权限改成{PERMISSION_WORDS.get(value, value)}")
        if sent:
            self._close_page()
            return
        self.perm_message.configure(text=why)
        self.perm_message.pack(fill="x", padx=self.theme.px(16), pady=(0, self.theme.px(8)), before=self.perm_table)
        self.root.after(4000, lambda: self.perm_message.winfo_exists() and self.perm_message.pack_forget())

    def _open_config(self):
        try:
            os.startfile(str(config.user_config_path()))
        except Exception as e:
            self.config_caption.configure(text=f"无法打开：{e}", fg=COLORS["state_error"])

    def _open_board(self, line: str = ""):
        """The whiteboard of a project line (the active one unless given), in its own window. 打开白板, the settings
        row, or a line asking to look at a board nobody shows."""
        line = line or str(getattr(self.client, "active", "") or "")
        if not line or self._gone():
            self._note("（没有连上后台服务，白板打不开）")
            return "没有连上后台服务，白板打不开"
        name = str((self.lines.get(line) or {}).get("name") or "")
        try:
            outcome = board_window.open_board(line, name)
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
            self.config_caption.configure(text=f"无法打开：{e}", fg=COLORS["state_error"])

    def _open_access(self, access: dict | None = None):
        if access is not None:
            self._access_info = access
        if self.page != "access":
            self.access_return = "settings" if self.page in ("settings", "permissions") else "transcript"
        self.access_page.show(self._access_info)
        self._show_page("access")

    def _access_back(self):
        self._show_page(self.access_return or "transcript")

    def _on_access_info(self, access: dict):
        """The AI 服务商 page (or a status check) has a fresh `access`: the settings row shows it."""
        if isinstance(access, dict) and access:
            self._access_info = access
        self._paint_access_summary()

    def _paint_access_summary(self):
        nav = getattr(self, "access_nav", None)
        if nav is not None and nav.winfo_exists():
            nav.set_value(describe_access(self._access_info), describe_is_error(self._access_info))

    def _recheck_access(self):
        """A line changed service (a spoken switch): read the access state again, off the UI thread."""
        def work():
            try:
                r = self.client.access_status()
            except Exception:
                return
            if isinstance(r, dict) and isinstance(r.get("access"), dict):
                self.ui_q.put(("call", lambda: self._on_access_info(r["access"])))
        threading.Thread(target=work, daemon=True, name="access-recheck").start()
