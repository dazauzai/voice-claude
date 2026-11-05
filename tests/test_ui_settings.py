"""The settings area of the window: page navigation and where back goes,
the permissions sub-page, the font-size rebuild, and 退出 voice-claude (confirmations, one bye, the window closing).
The window is built hidden; no daemon, microphone or model is used, and the user's config is never written."""
import threading
import time
import tkinter as tk
import unittest
from unittest import mock

from voiceclaude import app as appmod, config


class FakeClient:
    """Only what the settings area touches. shutdown() records how it was asked."""

    def __init__(self, shutdown_reply=None):
        self.connected = True
        self.active = "p-1"
        self.info = {}
        self.shutdowns = []
        self.confirmed = []
        self.shutdown_reply = shutdown_reply or {"ok": True, "message": "后台服务正在关闭"}
        self.said = []
        self.phrases = []

    def phrase(self, key):
        self.phrases.append(key)
        return {"ok": True, "spoken": ""}

    def shutdown(self, jobs="ask", lines_confirmed=False):
        self.shutdowns.append(jobs)
        self.confirmed.append(lines_confirmed)
        return self.shutdown_reply

    def say(self, line, text):
        self.said.append((line, text))
        return {"ok": True}

    def access_status(self):
        return {"ok": True, "access": {"ok": True, "method": "subscription", "account": "a@b.c max", "provider": "claude"}}

    def close(self):
        self.connected = False


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(config, "save", lambda *a, **k: None),
                        mock.patch.object(config, "load", lambda *a, **k: self.cfg),
                        mock.patch.object(appmod.audio, "tone", lambda *a, **k: self.tones.append(a))]
        self.tones = []
        self.cfg = config.Config()
        for p in self.patches:
            p.start()
        try:
            self.app = appmod.App(self.cfg)
            self.app._build_window()
        except tk.TclError as e:  # no display
            self.skipTest(f"no display: {e}")
        self.app.root.withdraw()
        self.app.root.update()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def pump(self):
        """Run the window's queued items (what _drain_ui does every 50 ms)."""
        for _ in range(200):
            try:
                item = self.app.ui_q.get_nowait()
            except Exception:
                break
            kind = item[0]
            if kind == "call":
                item[1]()
            elif kind == "font":
                self.app._apply_font()
            if self.app._closing:
                return
        self.app.root.update()

    # ---------- pages ----------
    def test_navigation_and_back(self):
        a = self.app
        self.assertEqual(a.page, "transcript")
        a._toggle_settings()
        self.assertEqual((a.page, a.btn_settings._kind), ("settings", "selected"))
        a._open_permissions()
        self.assertEqual(a.page, "permissions")
        a._escape()
        self.assertEqual(a.page, "settings")
        a._open_access()  # from settings: back goes to settings
        self.assertEqual((a.page, a.access_return), ("access", "settings"))
        a._escape()
        self.assertEqual(a.page, "settings")
        a._escape()
        self.assertEqual((a.page, a.btn_settings._kind), ("transcript", "secondary"))
        a._open_access()  # from the conversation (spoken, or nothing works yet): back goes to the conversation
        self.assertEqual(a.access_return, "transcript")
        a._open_access()  # said again while open: the way back does not change
        self.assertEqual(a.access_return, "transcript")
        a.access_page.header.back.invoke()
        self.assertEqual(a.page, "transcript")
        a._open_settings()
        a._open_access()
        a._toggle_settings()  # the bar's 设置 / Ctrl+, close the whole area in one step
        self.assertEqual(a.page, "transcript")

    def test_the_board_opens_for_the_active_line(self):
        from voiceclaude import board_window
        self.app.lines = {"p-1": {"name": "论文"}}
        self.app.client = mock.Mock(active="p-1", connected=True)
        with mock.patch.object(board_window, "open_board") as opened:
            self.app._open_board()
        opened.assert_called_once_with("p-1", "论文")

    def test_a_line_that_wants_to_look_gets_its_board_opened(self):
        from voiceclaude import board_window
        self.app.lines = {"p-2": {"name": "日常"}}
        self.app.client = mock.Mock(active="p-1", connected=True)
        with mock.patch.object(board_window, "open_board") as opened:
            self.app._on_daemon("board", {"line": "p-2", "want": "look"})
            self.app._drain_ui()
        opened.assert_called_once_with("p-2", "日常")

    def test_the_window_has_the_mascot_icon(self):
        self.assertTrue(appmod.ICON.is_file(), appmod.ICON)
        with self.assertNoLogs(appmod.log, "WARNING"):  # Tk took the .ico (on Windows it reports nothing back)
            self.app._set_icon()

    def test_the_records_folder_opens_from_settings(self):
        import tempfile
        from pathlib import Path
        from voiceclaude import paths
        tmp = Path(tempfile.mkdtemp()) / "records"
        opened = []
        with mock.patch.object(paths, "RECORDS_DIR", tmp), mock.patch.object(appmod.os, "startfile", opened.append):
            self.app._open_records()
        self.assertEqual(opened, [str(tmp)])
        self.assertTrue(tmp.is_dir())  # made on first open, so the folder is there to look at

    def test_settings_rows(self):
        a = self.app
        a._toggle_settings()
        from voiceclaude.ui_theme import permissions_summary
        self.assertEqual(a.perm_nav.full_value, permissions_summary(config.DEFAULT_PERMISSIONS))  # not a fixed count
        self.assertTrue(a.perm_nav.full_value.startswith("询问 "))
        self.assertEqual(a.access_nav.full_value, "正在读取…")
        a._on_access_info({"ok": True, "method": "subscription", "account": "a@b.c max", "provider": "claude"})
        self.assertEqual((a.access_nav.full_value, a.access_nav.error), ("Claude · 已登录", False))
        a._on_access_info({"ok": False, "method": "none", "message": "没装"})
        self.assertEqual((a.access_nav.full_value, a.access_nav.error), ("未设置", True))
        self.assertEqual(a.config_caption.cget("text"), appmod.CONFIG_CAPTION)
        a.topmost_var.set(True)
        rows = [w for w in a.settings_body.winfo_children()]
        self.assertTrue(rows)

    def test_permission_change_goes_through_the_line(self):
        a = self.app
        a._open_permissions()
        self.assertEqual(len(a.perm_widgets), len(config.PERMISSION_LABELS))
        a._change_permission("click", "allow")  # not ready: nothing is sent, the reason shows on the page
        self.assertEqual(a.page, "permissions")
        self.assertEqual(a.perm_message.cget("text"), "后台服务未连接")
        a.client = FakeClient()
        a.ready = True
        a._change_permission("click", "allow")
        self.assertEqual(a.page, "transcript")
        for _ in range(100):
            if a.client.said:
                break
            time.sleep(0.01)
        self.assertEqual(a.client.said, [("p-1", "把点击的权限改成允许")])
        self.assertEqual(config.normalize_permission_value("允许"), "allow")  # the word Claude will hear is understood
        a.turn_open = True
        a._open_permissions()
        a._change_permission("screenshot", "deny")
        self.assertEqual(a.perm_message.cget("text"), "正在回答，请稍后再试")

    def test_transparent_row_asks_the_service_and_shows_what_it_reports(self):
        a = self.app
        a._open_permissions()
        self.assertFalse(a.transparent_var.get())
        a.transparent_row.toggle()  # not ready: nothing is sent
        self.assertEqual(a.perm_message.cget("text"), "后台服务未连接")
        self.assertFalse(a.transparent_var.get())
        a.client = FakeClient()
        a.ready = True
        a.transparent_row.toggle()
        self.assertEqual(a.page, "transcript")  # the service's question comes as a card there
        self.assertFalse(a.transparent_var.get())  # on only once the service says so
        for _ in range(100):
            if a.client.phrases:
                break
            time.sleep(0.01)
        self.assertEqual(a.client.phrases, ["transparent_on"])
        self.assertEqual(a.transparent_label.winfo_manager(), "")
        a._on_daemon("transparent", {"on": True})
        self.pump()
        self.assertTrue(a.transparent_var.get())
        self.assertEqual(a.transparent_label.winfo_manager(), "pack")
        a._toggle_settings()
        deny = sum(1 for v in a.cfg.permissions.values() if v == "deny")
        self.assertEqual(a.perm_nav.full_value, f"通透模式 · 禁止 {deny}" if deny else "通透模式")
        a._open_permissions()
        a.transparent_row.toggle()
        for _ in range(100):
            if len(a.client.phrases) > 1:
                break
            time.sleep(0.01)
        self.assertEqual(a.client.phrases[-1], "transparent_off")
        self.assertEqual(a.page, "permissions")  # turning it off needs no question
        a._on_daemon("transparent", {"on": False})
        self.pump()
        self.assertEqual(a.transparent_label.winfo_manager(), "")
        self.assertTrue(a.perm_nav.full_value.startswith("询问 "))

    def test_font_change_rebuilds_the_area_and_keeps_the_page(self):
        a = self.app
        a._open_permissions()
        old = a.perm_widgets["click"]
        a._set_font(a.font_size + 2)
        self.pump()
        self.assertEqual(a.page, "permissions")
        self.assertIsNot(a.perm_widgets["click"], old)
        self.assertFalse(old.winfo_exists())
        self.assertEqual(a.font_label.cget("text"), str(self.cfg.font_size + 2))
        a._open_access()
        a._set_font(a.font_size - 1)
        self.pump()
        self.assertEqual((a.page, a.access_return), ("access", "settings"))

    # ---------- 退出 voice-claude ----------
    def ready_with(self, client, lines=None):
        a = self.app
        a.client = client
        a.ready = True
        a._lines_snapshot = (lines or {}, "p-1", "Atlas")
        closed = []
        a.quit = lambda: (closed.append(True), setattr(a, "_closing", True))
        return closed

    def wait(self, pred, timeout=2.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return True
            time.sleep(0.01)
        return False

    def test_quit_asks_when_a_line_is_answering(self):
        client = FakeClient()
        closed = self.ready_with(client, {"p-1": {"line": "p-1", "name": "Atlas", "state": "working"}})
        with mock.patch.object(appmod, "ask_ok", lambda *a: False) as _:
            self.app._request_quit()
        self.assertEqual((client.shutdowns, closed, self.app._quit_requested), ([], [], False))
        asked = []
        with mock.patch.object(appmod, "ask_ok", lambda parent, title, text: (asked.append(text), True)[1]):
            self.app._request_quit()
        self.assertEqual(asked, ["Atlas 正在回答。\n仍要退出吗？"])
        self.assertTrue(self.wait(lambda: client.shutdowns))
        self.assertEqual(client.shutdowns, ["ask"])
        self.assertEqual(client.confirmed, [True])  # asked here already: the service must not ask again
        # the service's bye closes the window, without the error tone; the client's own second bye is ignored
        self.app._on_daemon("bye", {"reason": "后台服务已关闭"})
        self.app._on_daemon("bye", {"reason": "后台服务的连接断了"})
        self.pump()
        self.assertEqual(closed, [True])
        self.assertEqual(self.tones, [])
        self.assertEqual(self.app.daemon_gone, "后台服务已关闭")

    def test_quit_with_running_jobs(self):
        client = FakeClient()
        closed = self.ready_with(client, {"p-1": {"line": "p-1", "name": "Atlas", "state": "working"}})
        self.app.jobs = {"8a2f": {"id": "8a2f", "state": "running", "note": "过滤"}}
        asked = []
        with mock.patch.object(appmod, "ask_ok", lambda parent, title, text: (asked.append(text), False)[1]):
            self.app._request_quit()
        self.assertEqual(client.shutdowns, [])
        # one question covers both the answering line and the job
        self.assertEqual(asked, ["Atlas 正在回答。\n有 1 个后台任务正在运行，退出会停止它。\n仍要退出吗？"])
        with mock.patch.object(appmod, "ask_ok", lambda *a: True):
            self.app._request_quit()
        self.assertTrue(self.wait(lambda: client.shutdowns))
        self.assertEqual(client.shutdowns, ["stop"])  # stopped, never left running unattended
        self.assertEqual(closed, [])  # the window closes on the service's bye, not before

    def test_quit_without_anything_running_asks_nothing(self):
        client = FakeClient()
        self.ready_with(client, {"p-1": {"line": "p-1", "name": "Atlas", "state": "idle"}})
        with mock.patch.object(appmod, "ask_ok", lambda *a: self.fail("nothing to confirm")):
            self.app._request_quit()
        self.assertTrue(self.wait(lambda: client.shutdowns))
        self.assertEqual(client.shutdowns, ["ask"])  # jobs the window has not seen are asked about by the service

    def test_quit_when_the_service_is_already_gone_just_closes(self):
        closed = self.ready_with(FakeClient())
        self.app.daemon_gone = "后台服务已关闭"
        self.app._request_quit()
        self.assertEqual(closed, [True])

    def test_a_disconnect_without_quit_still_reports(self):
        self.ready_with(FakeClient())
        self.app._on_daemon("bye", {"reason": "后台服务的连接断了"})
        self.app._on_daemon("bye", {"reason": "后台服务已关闭"})  # a late second bye changes nothing
        self.assertEqual(self.app.daemon_gone, "后台服务的连接断了")
        self.assertEqual(len(self.tones), 1)

    def test_the_window_close_button_quits_like_the_quit_row(self):
        a = self.app
        a.client = FakeClient()
        a.ready = True
        a._close_window()  # what the window's × calls
        for _ in range(100):
            if a.client.shutdowns:
                break
            time.sleep(0.01)
        self.assertEqual(a.client.shutdowns, ["ask"])
        self.assertTrue(a._quit_requested)

    def test_line_menu_has_quit(self):
        a = self.app
        a._toggle_panel()
        self.assertIsNotNone(a.panel)
        kinds = [k for k, _, _ in a.panel.rows]
        self.assertEqual(kinds[-1], "quit")
        called = []
        a.panel.on_quit = lambda: called.append(True)
        a.panel._pick(len(a.panel.rows) - 1)
        self.assertEqual(called, [True])


if __name__ == "__main__":
    unittest.main()


class PetPackTests(SettingsTests):
    def test_switching_a_pack_and_back(self):
        """A pack is the bundled pictures copied under another name: the pet reloads them and config keeps the name."""
        import shutil
        from voiceclaude import pet_packs
        d = pet_packs.pack_dir("睦")
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
        shutil.copyfile(pet_packs.ASSETS / "pet.png", d / "pet.png")
        shutil.copytree(pet_packs.ASSETS / "pet", d / "pet")
        self.app.pet = mock.Mock(pack_name="")
        self.assertEqual(self.app._set_pet_pack("睦"), "桌宠换成「睦」了")
        self.app.pet.load_pack.assert_called_once()
        self.assertEqual(self.app.pet.load_pack.call_args[0][2], "睦")
        self.assertEqual(self.cfg.pet_pack, "睦")
        self.assertIn("没有叫「鬼」的桌宠包", self.app._set_pet_pack("鬼"))
        self.assertEqual(self.app._set_pet_pack("默认"), "桌宠换回自带的了")
        self.assertEqual(self.cfg.pet_pack, "")
        self.app.client = mock.Mock()
        t = threading.Thread(target=lambda: self.app._handle_request({"request": "r1", "path": "pet_switch", "data": {"name": "睦"}}))
        t.start()
        for _ in range(100):
            self.pump()
            if not t.is_alive():
                break
            time.sleep(0.05)
        t.join(6)
        self.assertEqual(self.app.client.reply.call_args[0][1], {"ok": True, "message": "桌宠换成「睦」了"})
        shutil.rmtree(d)


class PersonaTests(SettingsTests):
    def test_apply_persona_sets_engine_voice_and_speed(self):
        probe = mock.Mock(probe=lambda speed: "")
        self.app.client = mock.Mock()
        self.app.speaker = mock.Mock(speed=1.0, voice=3)
        with mock.patch.object(appmod.tts, "online_engine", lambda cfg, engine=None: probe):
            t = threading.Thread(target=lambda: self.app._handle_request(
                {"request": "r1", "path": "apply_persona", "data": {"engine": "fish", "voice": "a" * 32, "speed": 0.9}}))
            t.start()
            for _ in range(100):
                self.pump()
                if not t.is_alive():
                    break
                time.sleep(0.05)
            t.join(6)
        r = self.app.client.reply.call_args[0][1]
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.cfg.tts_engine, self.cfg.fish_voice, self.app.speaker.speed), ("fish", "a" * 32, 0.9))
        self.assertIn("语速 0.9", r["message"])

    def test_get_settings_names_the_persona(self):
        from voiceclaude import personas
        self.app.client = mock.Mock()
        self.app.speaker = mock.Mock(speed=1.0, voice=3)
        self.app.mic, self.app.player = mock.Mock(name="m"), mock.Mock(name="p")
        self.app.mic.name, self.app.player.name = "麦", "扬"
        with mock.patch.object(personas, "current", lambda: ("睦", {})):
            self.app._handle_request({"request": "r1", "path": "get_settings", "data": {}})
        self.assertIn("人设 睦", self.app.client.reply.call_args[0][1]["message"])


class EngineProbeTests(SettingsTests):
    """Switching to an online reading engine tries one short sentence first: a dead engine (no balance, bad key,
    no network) is not reported as switched to."""

    def ask(self, engine):
        self.app.client = mock.Mock()
        self.app._handle_request({"request": "r1", "path": "set_tts_engine", "data": {"engine": engine}})
        return self.app.client.reply.call_args[0][1]

    def test_a_failing_engine_is_not_switched_to(self):
        probe = mock.Mock(probe=lambda speed: "余额不足")
        with mock.patch.object(appmod.tts, "online_engine", lambda cfg, engine=None: probe):
            r = self.ask("minimax")
        self.assertFalse(r["ok"])
        self.assertEqual(r["message"], "MiniMax 余额不足，没换，还是本机（Kokoro）")
        self.assertEqual(self.cfg.tts_engine, "kokoro")

    def test_a_missing_key_is_not_switched_to(self):
        def no_key(cfg, engine=None):
            raise ValueError("MiniMax 没填 key 或 GroupId：设置 → 朗读")
        with mock.patch.object(appmod.tts, "online_engine", no_key):
            r = self.ask("minimax")
        self.assertFalse(r["ok"])
        self.assertIn("没填 key", r["message"])
        self.assertEqual(self.cfg.tts_engine, "kokoro")

    def test_a_working_engine_is_switched_to(self):
        probe = mock.Mock(probe=lambda speed: "")
        with mock.patch.object(appmod.tts, "online_engine", lambda cfg, engine=None: probe):
            t = threading.Thread(target=lambda: self.ask("openai"))
            t.start()
            for _ in range(100):
                self.pump()
                if not t.is_alive():
                    break
                time.sleep(0.05)
            t.join(6)
        r = self.app.client.reply.call_args[0][1]
        self.assertTrue(r["ok"])
        self.assertEqual(r["message"], "朗读引擎已换成OpenAI（试念了一句，能用）")
        self.assertEqual(self.cfg.tts_engine, "openai")

    def test_kokoro_needs_no_probe(self):
        with mock.patch.object(appmod.tts, "online_engine", mock.Mock(side_effect=AssertionError("not asked"))):
            t = threading.Thread(target=lambda: self.ask("kokoro"))
            t.start()
            for _ in range(100):
                self.pump()
                if not t.is_alive():
                    break
                time.sleep(0.05)
            t.join(6)
        self.assertTrue(self.app.client.reply.call_args[0][1]["ok"])
