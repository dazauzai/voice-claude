"""Modern pywebview Desktop Workbench for voice-claude (v2-harness).

Replaces the legacy small Tk floating window as the default UI (`--classic` still launches legacy Tk App):
- Claude / ChatGPT desktop-style layout: persistent left sidebar with "+ 新建对话", instant conversation switching,
  rename/delete, model/provider switcher right next to the composer, Light/Dark theme toggle, rich Markdown + code
  blocks, inline collapsible Tool Call cards, inline syntax-colored File Diff cards with 1-click rollback, and inline
  high-risk Approval cards.
- Full voice capabilities preserved: local SenseVoice ASR, Silero VAD, Kokoro / online TTS (with toggleable read-aloud),
  tap-to-talk, continuous conversation, spoken approvals ("可以"/"不行"), and global hotkeys (Right Ctrl / Right Alt).
- Talks to the existing background `daemon.py` via `DaemonClient`; exposes a loopback-only token-authenticated HTTP +
  SSE server rendered inside a native Windows Edge WebView2 window via `pywebview`.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__, audio, board_window, config, paths, self_dev, testing, text as textmod, tts
from .client import DaemonClient

log = logging.getLogger("voiceclaude.workbench")

UI_DIR = Path(__file__).resolve().parent / "workbench_ui"


class EventBus:
    """Thread-safe fan-out bus for Server-Sent Events (SSE) clients."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs: list[queue.Queue] = []

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        payload = (event, data)
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except queue.Empty:
                    pass


class WorkbenchController:
    """Owns DaemonClient connection, voice pipeline, approval flow, and HTTP/SSE API state."""

    def __init__(self, cfg: config.Config, *, woken: bool = False, from_standby: bool = False,
                 client_factory=None, enable_voice: bool = True):
        self.cfg = cfg
        self.woken = woken
        self.from_standby = from_standby
        self.enable_voice = enable_voice and not testing.under_test_runner()
        self.token = secrets.token_urlsafe(24)
        self.bus = EventBus()
        self.lock = threading.RLock()
        self.window: Any = None  # pywebview Window, set by WorkbenchApp

        # Daemon & chat state
        self.client: DaemonClient = (client_factory(self._on_daemon) if client_factory else DaemonClient(self._on_daemon))
        self.ready = False
        self.daemon_gone = ""
        self.active_line = ""
        self.turn_open = False
        self.reply_buf = ""
        self.splitter: textmod.SentenceSplitter | None = None
        self.approval: dict[str, Any] | None = None
        self.boards: dict[str, Any] = {}

        # Voice state
        self.voice_state = "idle"  # idle | recording | listening | busy | approving
        self.conversation = False
        self.muted = False
        self.tts_enabled = True
        self.voice_ready = False
        self.mic: Any = None
        self.player: Any = None
        self.recognizer: Any = None
        self.speaker: Any = None
        self.endpointer: Any = None
        self.answer_endpointer: Any = None
        self.hotkey: Any = None
        self.send_hotkey: Any = None
        self._rec_chunks: list[Any] = []
        self._transcribing = False
        self._closing = False

    # ---------- startup & shutdown ----------

    def start_background_init(self) -> None:
        threading.Thread(target=self._init_all, daemon=True, name="wb-init").start()

    def _init_all(self) -> None:
        try:
            self.bus.publish("status", {"state": "starting", "text": "正在连接后台服务…"})
            info = self.client.connect(start_if_missing=True)
            self.active_line = str(info.get("active") or "")
            # Ensure user lands directly in a real conversation (never stuck on "manager")
            chats_res = self.client.list_chats()
            chats = chats_res.get("chats") or []
            if chats:
                pick = next((c["line"] for c in chats if c.get("active")), chats[0]["line"])
                sel = self.client.select_chat(pick)
                if sel.get("ok"):
                    self.active_line = sel["line"]
            else:
                created = self.client.create_chat(title="新对话")
                if created.get("ok"):
                    self.active_line = created["line"]

            self.ready = True
            self.bus.publish("status", {"state": "idle", "text": "就绪"})
            self._push_chats_update()
            self._push_providers_update()

            if not testing.under_test_runner():
                try:
                    self_dev.write_health_heartbeat(__version__)
                    rb_msg = self_dev.consume_rollback_notice()
                    if rb_msg:
                        self.bus.publish("notice", {"text": rb_msg})
                except Exception:
                    log.debug("health heartbeat skipped", exc_info=True)

            if self.enable_voice:
                self._init_voice()
        except Exception as e:
            log.exception("workbench init failed")
            self.bus.publish("status", {"state": "error", "text": f"启动失败：{e}"})
            self.bus.publish("notice", {"text": f"启动失败：{e}"})

    def _init_voice(self) -> None:
        try:
            from . import asr
            from .hotkey import HotkeyListener
            missing = config.missing_models()
            if missing:
                self.bus.publish("notice", {"text": "语音模型未下载完整，文字对话可正常使用；补下模型请运行 install.bat。"})
                return
            self.bus.publish("status", {"state": "starting", "text": "正在加载本地语音模型…"})
            self.player = audio.Player(self.cfg.speaker)
            self.recognizer = asr.Recognizer()
            self.endpointer = audio.Endpointer(self.cfg.silence_seconds, self.cfg.min_level, self.cfg.level_ratio)
            self.answer_endpointer = audio.Endpointer(1.0, self.cfg.min_level, self.cfg.level_ratio)
            self.speaker = tts.Speaker(self.player, self.cfg.voice, self.cfg.speed,
                                       on_idle=self._on_speech_idle,
                                       online=tts.online_engine(self.cfg))
            self.mic = audio.Microphone(self.cfg.microphone, self._on_audio_chunk)
            self.mic.start()
            if not os.environ.get("VOICECLAUDE_NO_HOTKEY"):
                self.hotkey = HotkeyListener(self.cfg.hotkey, self.cfg.double_tap_seconds,
                                             self.voice_tap, self.voice_toggle_conversation,
                                             self._emergency_stop, self.cfg.hold_seconds)
                self.hotkey.start()
                if self.cfg.send_key:
                    self.send_hotkey = HotkeyListener(self.cfg.send_key, self.cfg.double_tap_seconds,
                                                      self._on_send_key_tap, self.interrupt_turn, delay_tap=True)
                    self.send_hotkey.start()
            self.voice_ready = True
            self._push_voice_state()
            self.bus.publish("status", {"state": "idle", "text": "就绪（语音已加载）"})
            if self.woken:
                self.voice_tap()
        except Exception as e:
            log.exception("voice init failed (text mode remains available)")
            self.bus.publish("notice", {"text": f"语音模块未启用（文字对话不受影响）：{e}"})
            self.bus.publish("status", {"state": "idle", "text": "就绪（文字模式）"})

    def shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        for obj in (self.hotkey, self.send_hotkey, self.mic, self.speaker, self.player):
            if obj is not None:
                try:
                    obj.stop()
                except Exception:
                    pass
        try:
            if self.client.connected:
                self.client.shutdown(jobs="keep", lines_confirmed=True)
                self.client.close()
        except Exception:
            pass

    # ---------- daemon event handling ----------

    def _on_daemon(self, kind: str, data: dict) -> None:
        if kind == "ask":
            threading.Thread(target=self._handle_ask, args=(data,), daemon=True).start()
            return
        if kind == "request":
            threading.Thread(target=self._handle_request, args=(data,), daemon=True).start()
            return
        if kind == "notice":
            txt = str(data.get("text") or "")
            if txt:
                self.bus.publish("notice", {"text": txt})
                if self.tts_enabled and self.speaker is not None:
                    self.speaker.say(txt)
            return
        if kind == "line":
            self._push_chats_update()
            return
        if kind == "bye":
            self.daemon_gone = str(data.get("reason") or "后台服务已断开")
            self.bus.publish("status", {"state": "error", "text": self.daemon_gone})
            self.bus.publish("notice", {"text": self.daemon_gone})
            return

        line_id = str(data.get("line") or self.active_line)
        if kind == "text":
            delta = str(data.get("text") or "")
            self.reply_buf += delta
            self.bus.publish("text", {"line": line_id, "text": delta})
            if self.tts_enabled and self.speaker is not None and self.splitter is not None:
                for sentence in self.splitter.feed(delta):
                    self.speaker.say(sentence)
        elif kind == "tool":
            self.bus.publish("tool", {"line": line_id, **data})
        elif kind == "tool_result":
            self.bus.publish("tool_result", {"line": line_id, **data})
        elif kind == "diff":
            self.bus.publish("diff", {"line": line_id, **data})
        elif kind == "usage":
            self.bus.publish("usage", {"line": line_id, **data})
        elif kind == "done":
            self.turn_open = False
            if self.tts_enabled and self.speaker is not None and self.splitter is not None and data.get("status") == "ok":
                for sentence in self.splitter.flush():
                    self.speaker.say(sentence)
            self.splitter = None
            with self.lock:
                if self.voice_state == "busy":
                    self.voice_state = "listening" if self.conversation else "idle"
            self._push_voice_state()
            self.bus.publish("done", {"line": line_id, **data})
            self._push_chats_update()

    def _handle_ask(self, data: dict) -> None:
        req_id = str(data.get("request") or "")
        question = str(data.get("question") or "")
        detail = str(data.get("detail") or "")
        kind = str(data.get("kind") or "approve")
        ev = threading.Event()
        with self.lock:
            prev = self.voice_state
            self.approval = {"request": req_id, "question": question, "detail": detail, "kind": kind,
                             "event": ev, "answer": None, "text": "", "prev": prev, "started": time.time()}
            self.voice_state = "approving"
            if self.answer_endpointer is not None:
                self.answer_endpointer.reset()
        self._push_voice_state()
        self.bus.publish("ask", {"request": req_id, "question": question, "detail": detail, "kind": kind, "timeout": 60})
        if self.tts_enabled and self.speaker is not None:
            self.speaker.say(question)
        ev.wait(60)
        with self.lock:
            a = self.approval or {}
            yes = a.get("answer") is True
            txt = str(a.get("text") or "")
            self.voice_state = a.get("prev", "idle") if self.voice_state == "approving" else self.voice_state
            self.approval = None
        self._push_voice_state()
        self.bus.publish("ask_resolved", {"request": req_id, "yes": yes, "text": txt})
        try:
            self.client.answer(req_id, yes, txt)
        except Exception:
            log.exception("failed to send approval answer")

    def resolve_approval(self, yes: bool, text: str = "") -> dict[str, Any]:
        with self.lock:
            if not self.approval:
                return {"ok": False, "message": "当前没有等待处理的申请"}
            self.approval["answer"] = bool(yes)
            self.approval["text"] = text
            self.approval["event"].set()
            return {"ok": True}

    def _handle_request(self, data: dict) -> None:
        path = str(data.get("path") or "")
        args = data.get("data") or {}
        req_id = str(data.get("request") or "")
        result: dict[str, Any] = {"ok": True, "message": "好了"}
        try:
            if path == "open_board":
                result = self.open_board(str(args.get("line") or self.active_line))
            elif path == "open_settings":
                self.bus.publish("open_modal", {"modal": "providers" if args.get("page") == "access" else "settings"})
                result = {"ok": True, "message": "已打开设置"}
            elif path == "get_settings":
                result = {"ok": True, "message": f"语音状态：{'已就绪' if self.voice_ready else '文字模式'}，朗读：{'开' if self.tts_enabled else '关'}"}
            else:
                result = {"ok": False, "message": f"工作台暂不支持请求 {path}"}
        except Exception as e:
            result = {"ok": False, "message": f"处理请求失败：{e}"}
        try:
            self.client.reply(req_id, result)
        except Exception:
            pass

    # ---------- voice pipeline ----------

    def _push_voice_state(self) -> None:
        self.bus.publish("voice_state", {
            "ready": self.voice_ready,
            "state": self.voice_state,
            "conversation": self.conversation,
            "muted": self.muted,
            "tts": self.tts_enabled,
        })

    def _on_speech_idle(self) -> None:
        with self.lock:
            if self.conversation and not self.turn_open and self.voice_state in ("busy", "idle"):
                self.voice_state = "listening"
                if self.endpointer is not None:
                    self.endpointer.reset()
        self._push_voice_state()

    def _on_send_key_tap(self) -> None:
        with self.lock:
            if self.approval is not None:
                self.resolve_approval(True)
                return
        self.voice_toggle_mute()

    def _emergency_stop(self) -> None:
        if self.speaker is not None:
            self.speaker.stop()
        self.resolve_approval(False)
        try:
            self.client.stop_all()
        except Exception:
            pass
        self.bus.publish("notice", {"text": "已紧急停止全部任务。"})

    def voice_tap(self) -> dict[str, Any]:
        if not self.voice_ready:
            return {"ok": False, "message": "语音模块未加载"}
        with self.lock:
            if self.approval is not None:
                self.resolve_approval(False)
                return {"ok": True, "state": self.voice_state}
            if self.voice_state == "recording":
                chunks = list(self._rec_chunks)
                self._rec_chunks.clear()
                self.voice_state = "idle"
                self._push_voice_state()
                if chunks:
                    import numpy as np
                    samples = np.concatenate(chunks)
                    threading.Thread(target=self._transcribe_and_send, args=(samples,), daemon=True).start()
                return {"ok": True, "state": "idle"}
            if self.turn_open or (self.speaker is not None and self.speaker.busy):
                self.interrupt_turn()
                return {"ok": True, "state": "idle"}
            self._rec_chunks.clear()
            self.voice_state = "recording"
        audio.tone("start")
        self._push_voice_state()
        return {"ok": True, "state": "recording"}

    def voice_toggle_conversation(self) -> dict[str, Any]:
        if not self.voice_ready:
            return {"ok": False, "message": "语音模块未加载"}
        with self.lock:
            self.conversation = not self.conversation
            if self.conversation:
                self.voice_state = "listening"
                if self.endpointer is not None:
                    self.endpointer.reset()
            elif self.voice_state == "listening":
                self.voice_state = "idle"
        audio.tone("start" if self.conversation else "stop")
        self._push_voice_state()
        return {"ok": True, "conversation": self.conversation}

    def voice_toggle_mute(self) -> dict[str, Any]:
        with self.lock:
            self.muted = not self.muted
        self._push_voice_state()
        return {"ok": True, "muted": self.muted}

    def voice_toggle_tts(self) -> dict[str, Any]:
        with self.lock:
            self.tts_enabled = not self.tts_enabled
            if not self.tts_enabled and self.speaker is not None:
                self.speaker.stop()
        self._push_voice_state()
        return {"ok": True, "tts": self.tts_enabled}

    def _on_audio_chunk(self, chunk) -> None:
        if self.muted or self._closing:
            return
        with self.lock:
            st = self.voice_state
            if st == "recording":
                self._rec_chunks.append(chunk.copy())
                return
            if st == "approving" and self.answer_endpointer is not None:
                done = self.answer_endpointer.feed(chunk)
                if done is not None:
                    threading.Thread(target=self._transcribe_answer, args=(done,), daemon=True).start()
                return
            if st == "listening" and self.endpointer is not None and not self._transcribing:
                done = self.endpointer.feed(chunk)
                if done is not None:
                    threading.Thread(target=self._transcribe_and_send, args=(done,), daemon=True).start()

    def _transcribe_answer(self, samples) -> None:
        try:
            spoken = self.recognizer.transcribe(samples)
        except Exception:
            return
        if not spoken or textmod.is_filler(spoken):
            return
        ans = textmod.yes_or_no(spoken)
        if ans is not None:
            self.resolve_approval(ans, spoken)

    def _transcribe_and_send(self, samples) -> None:
        self._transcribing = True
        try:
            spoken = self.recognizer.transcribe(samples)
            if not spoken or textmod.is_filler(spoken):
                return
            spoken = textmod.apply_replacements(spoken, self.cfg.replacements)
            if self.conversation and textmod.is_exit_phrase(spoken):
                self.voice_toggle_conversation()
                return
            self.send_message(spoken, line_id=self.active_line, from_voice=True)
        except Exception:
            log.exception("voice transcribe failed")
        finally:
            self._transcribing = False

    # ---------- chat & provider actions ----------

    def _push_chats_update(self) -> None:
        try:
            res = self.client.list_chats()
            if res.get("ok"):
                self.bus.publish("chats", res)
        except Exception:
            pass

    def _push_providers_update(self) -> None:
        try:
            res = self.client.list_providers()
            if res.get("ok"):
                self.bus.publish("providers", res)
        except Exception:
            pass

    def get_full_state(self) -> dict[str, Any]:
        chats_res = self.client.list_chats() if self.ready else {"chats": [], "active": ""}
        prov_res = self.client.list_providers() if self.ready else {"providers": [], "default": self.cfg.provider}
        turns: list[dict] = []
        active_chat = None
        if self.ready and self.active_line:
            try:
                sel = self.client.select_chat(self.active_line)
                if sel.get("ok"):
                    turns = sel.get("turns") or []
                    active_chat = sel.get("chat")
            except Exception:
                pass
        return {
            "ok": True,
            "ready": self.ready,
            "active": self.active_line,
            "active_chat": active_chat,
            "chats": chats_res.get("chats") or [],
            "turns": turns,
            "providers": prov_res,
            "voice": {
                "ready": self.voice_ready, "state": self.voice_state,
                "conversation": self.conversation, "muted": self.muted, "tts": self.tts_enabled,
            },
            "approval": ({k: self.approval[k] for k in ("request", "question", "detail", "kind")}
                         if self.approval else None),
        }

    def send_message(self, text: str, line_id: str = "", from_voice: bool = False) -> dict[str, Any]:
        msg = (text or "").strip()
        if not msg:
            return {"ok": False, "message": "消息不能为空"}
        if not self.ready:
            return {"ok": False, "message": "后台服务还在启动中，请稍等片刻"}
        target = line_id or self.active_line
        if not target:
            cr = self.client.create_chat(title="新对话")
            if not cr.get("ok"):
                return cr
            target = cr["line"]
            self.active_line = target
        self.active_line = target
        self.turn_open = True
        self.reply_buf = ""
        self.splitter = textmod.SentenceSplitter()
        with self.lock:
            self.voice_state = "busy"
        self._push_voice_state()
        self.bus.publish("user_echo", {"line": target, "text": msg, "from_voice": from_voice})

        def _go():
            try:
                r = self.client.say(target, msg)
                if not r.get("ok"):
                    self.turn_open = False
                    self.bus.publish("done", {"line": target, "status": "error", "last": r.get("message", "发送失败")})
                self._push_chats_update()
            except Exception as e:
                self.turn_open = False
                self.bus.publish("done", {"line": target, "status": "error", "last": str(e)})

        threading.Thread(target=_go, daemon=True, name="wb-say").start()
        return {"ok": True, "line": target}

    def interrupt_turn(self) -> dict[str, Any]:
        if self.speaker is not None:
            self.speaker.stop()
        if self.ready and self.active_line:
            try:
                self.client.interrupt(self.active_line)
            except Exception:
                pass
        self.turn_open = False
        with self.lock:
            self.voice_state = "listening" if self.conversation else "idle"
        self._push_voice_state()
        return {"ok": True}

    def create_chat(self, title: str = "", cwd: str = "", provider: str = "") -> dict[str, Any]:
        r = self.client.create_chat(title=title, cwd=cwd, provider=provider)
        if r.get("ok"):
            self.active_line = r["line"]
            self._push_chats_update()
        return r

    def select_chat(self, line_id: str) -> dict[str, Any]:
        r = self.client.select_chat(line_id)
        if r.get("ok"):
            self.active_line = r["line"]
            self._push_chats_update()
        return r

    def rename_chat(self, line_id: str, title: str) -> dict[str, Any]:
        r = self.client.rename_chat(line_id, title)
        if r.get("ok"):
            self._push_chats_update()
        return r

    def delete_chat(self, line_id: str) -> dict[str, Any]:
        r = self.client.delete_chat(line_id)
        if r.get("ok"):
            self.active_line = str(r.get("active") or "")
            self._push_chats_update()
        return r

    def open_board(self, line_id: str = "") -> dict[str, Any]:
        lid = line_id or self.active_line
        if not lid or lid == "manager":
            return {"ok": False, "message": "请先打开一个对话再开白板"}
        info = self.client.info or {}
        cport = int(info.get("control_port") or 0)
        btok = str(info.get("board_token") or "")
        if not cport:
            return {"ok": False, "message": "白板服务未就绪"}
        key = lid.removeprefix("p-")
        url = f"http://127.0.0.1:{cport}/board/?project={urllib.parse.quote(key)}&token={urllib.parse.quote(btok)}"
        import webbrowser
        webbrowser.open(url)
        return {"ok": True, "message": "白板已在浏览器打开", "url": url}

    def pick_folder(self) -> dict[str, Any]:
        if self.window is None:
            return {"ok": False, "path": ""}
        try:
            import webview
            res = self.window.create_file_dialog(webview.FOLDER_DIALOG)
            if res and len(res) > 0:
                return {"ok": True, "path": str(res[0])}
            return {"ok": False, "path": ""}
        except Exception as e:
            return {"ok": False, "path": "", "message": str(e)}


def make_http_server(ctrl: WorkbenchController) -> ThreadingHTTPServer:
    """Create the loopback-only HTTP + SSE server backing the pywebview workbench."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.debug("wb-http: " + fmt, *args)

        def _authorized(self, qs: dict[str, list[str]]) -> bool:
            hdr = self.headers.get("X-VC-Token", "")
            qtok = (qs.get("token") or [""])[0]
            return secrets.compare_digest(hdr or qtok, ctrl.token)

        def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path in ("/", "/index.html"):
                if not self._authorized(qs):
                    self.send_error(HTTPStatus.FORBIDDEN, "Missing token")
                    return
                html_path = UI_DIR / "index.html"
                raw = html_path.read_text("utf-8").replace("__VC_TOKEN__", ctrl.token)
                body = raw.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if not self._authorized(qs):
                self._send_json({"ok": False, "message": "Unauthorized"}, 403)
                return

            if parsed.path == "/api/state":
                self._send_json(ctrl.get_full_state())
                return

            if parsed.path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = ctrl.bus.subscribe()
                try:
                    while not ctrl._closing:
                        try:
                            ev, data = q.get(timeout=15.0)
                            frame = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(frame)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    ctrl.bus.unsubscribe(q)
                return

            self._send_json({"ok": False, "message": "Not found"}, 404)

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if not self._authorized(qs):
                self._send_json({"ok": False, "message": "Unauthorized"}, 403)
                return
            data = self._read_json()
            p = parsed.path
            try:
                if p == "/api/chats/new":
                    self._send_json(ctrl.create_chat(str(data.get("title") or ""), str(data.get("cwd") or ""), str(data.get("provider") or "")))
                elif p == "/api/chats/select":
                    self._send_json(ctrl.select_chat(str(data.get("line") or "")))
                elif p == "/api/chats/rename":
                    self._send_json(ctrl.rename_chat(str(data.get("line") or ""), str(data.get("title") or "")))
                elif p == "/api/chats/delete":
                    self._send_json(ctrl.delete_chat(str(data.get("line") or "")))
                elif p == "/api/send":
                    self._send_json(ctrl.send_message(str(data.get("text") or ""), str(data.get("line") or "")))
                elif p == "/api/interrupt":
                    self._send_json(ctrl.interrupt_turn())
                elif p == "/api/stop_all":
                    ctrl._emergency_stop()
                    self._send_json({"ok": True})
                elif p == "/api/answer":
                    self._send_json(ctrl.resolve_approval(bool(data.get("yes")), str(data.get("text") or "")))
                elif p == "/api/providers/switch":
                    r = ctrl.client.switch_provider(str(data.get("provider") or ""), str(data.get("line") or ""))
                    ctrl._push_providers_update()
                    ctrl._push_chats_update()
                    self._send_json(r)
                elif p == "/api/providers/key":
                    r = ctrl.client.set_provider_key(str(data.get("provider") or ""), str(data.get("key") or ""), bool(data.get("switch", True)))
                    ctrl._push_providers_update()
                    self._send_json(r)
                elif p == "/api/providers/clear":
                    r = ctrl.client.clear_provider_key(str(data.get("provider") or ""))
                    ctrl._push_providers_update()
                    self._send_json(r)
                elif p == "/api/providers/login":
                    r = ctrl.client.login_provider(str(data.get("provider") or ""), str(data.get("mode") or "browser"))
                    self._send_json(r)
                elif p == "/api/providers/test":
                    r = ctrl.client.test_provider(str(data.get("provider") or ""))
                    self._send_json(r)
                elif p == "/api/providers/refresh":
                    r = ctrl.client.list_providers()
                    ctrl.bus.publish("providers", r)
                    self._send_json(r)
                elif p == "/api/voice/tap":
                    self._send_json(ctrl.voice_tap())
                elif p == "/api/voice/conv":
                    self._send_json(ctrl.voice_toggle_conversation())
                elif p == "/api/voice/mute":
                    self._send_json(ctrl.voice_toggle_mute())
                elif p == "/api/voice/tts":
                    self._send_json(ctrl.voice_toggle_tts())
                elif p == "/api/diffs/rollback":
                    r = ctrl.client.rollback_diffs(str(data.get("line") or ctrl.active_line), str(data.get("turn_id") or ""))
                    self._send_json(r)
                elif p == "/api/pick_folder":
                    self._send_json(ctrl.pick_folder())
                elif p == "/api/board/open":
                    self._send_json(ctrl.open_board(str(data.get("line") or ctrl.active_line)))
                else:
                    self._send_json({"ok": False, "message": f"Unknown endpoint {p}"}, 404)
            except Exception as e:
                log.exception("wb-http POST %s failed", p)
                self._send_json({"ok": False, "message": str(e)}, 500)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    return srv


class WorkbenchApp:
    """Native Windows Edge WebView2 Desktop Workbench window."""

    def __init__(self, cfg: config.Config, *, woken: bool = False, from_standby: bool = False):
        self.cfg = cfg
        self.ctrl = WorkbenchController(cfg, woken=woken, from_standby=from_standby)
        self.srv: ThreadingHTTPServer | None = None

    def run(self) -> None:
        import webview

        self.srv = make_http_server(self.ctrl)
        port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True, name="wb-http").start()
        self.ctrl.start_background_init()

        url = f"http://127.0.0.1:{port}/?token={urllib.parse.quote(self.ctrl.token)}"
        win = webview.create_window(
            "voice-claude", url, width=1160, height=780, min_size=(840, 560), text_select=True,
        )
        self.ctrl.window = win
        try:
            webview.start(gui="edgechromium")
        finally:
            self.ctrl.shutdown()
            if self.srv is not None:
                try:
                    self.srv.shutdown()
                    self.srv.server_close()
                except Exception:
                    pass
