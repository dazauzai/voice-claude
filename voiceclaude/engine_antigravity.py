"""Google Antigravity over ACP v1. Only the official CLI handles the Google account."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time

from . import testing
from .engine_codex import CodexSession

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_agy():
    local = Path.home() / ".local" / "bin" / ("agy.exe" if os.name == "nt" else "agy")
    return str(local) if local.is_file() else shutil.which(local.name) or ""


def environment():
    keys = {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
    return {k: v for k, v in os.environ.items() if k.upper() not in keys}


def login_status():
    exe = find_agy()
    if not exe or testing.under_test_runner():
        return "", False, "请先安装 Google Antigravity CLI，安装后刷新。"
    try:
        status = subprocess.run([exe, "login", "--status"], timeout=5, env=environment(), creationflags=_NO_WINDOW,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return exe, False, "无法检查登录，请更新 Antigravity CLI 后刷新。"
    if status.returncode == 0:
        return exe, True, "Google 已登录，使用 Antigravity 账户额度。"
    return exe, False, "请在浏览器中登录 Google，使用 Antigravity 账户额度。"


_login = None
_lock = threading.Lock()


def start_login():
    global _login
    exe = find_agy()
    if not exe or testing.under_test_runner():
        return {"ok": False, "message": "请先安装 Antigravity CLI。"}
    with _lock:
        if _login is None or _login.poll() is not None:
            try:
                _login = subprocess.Popen([exe, "login"], env=environment(), creationflags=_NO_WINDOW,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                return {"ok": False, "message": "登录启动失败，请检查 Antigravity CLI。"}
    return {"ok": True, "pending": True, "message": "请在浏览器完成 Google 登录。完成后会自动刷新。"}


def gemini_model(session, requested):
    """Use the CLI's actual model IDs. Accept both ACP config options and legacy model state."""
    config = next((c for c in session.get("configOptions", []) if c.get("id") == "model"), {})
    models = session.get("models") or {}
    current = config.get("currentValue") or models.get("currentModelId")
    choices = config.get("options") or models.get("availableModels") or []
    ids = []
    for group in choices:
        for item in group.get("options", [group]):
            value = item.get("value") or item.get("modelId")
            if value and "gemini" in (str(value) + " " + str(item.get("name"))).lower():
                ids.append(value)
    if not ids and "gemini" in str(current).lower():
        ids.append(current)
    if not ids or (requested and requested not in ids):
        raise RuntimeError("Antigravity 未提供所需的 Gemini 模型，请核对账户可用模型。")
    return requested or (current if current in ids else ids[0]), current, bool(config)


class AntigravitySession(CodexSession):
    """Reuse the stdio transport, pending requests, reader and process lifecycle. All wire messages use ACP."""

    def __init__(self, cfg, system_prompt, on_event, *, model=None, ask=None, **kwargs):
        super().__init__(cfg, system_prompt, on_event, model=model, **kwargs)
        self.provider, self.model = "antigravity", model or ""
        self.ask = ask or (lambda title, detail: False)
        self._initial = True

    def build_args(self):
        exe = self.exe or find_agy()
        if not exe:
            raise FileNotFoundError("找不到 Antigravity CLI")
        return [exe, "acp", "--process-per-session", "--sandbox"]

    def build_env(self):
        return environment()

    def _send(self, msg):
        super()._send({"jsonrpc": "2.0", **msg})

    def _mcp(self):
        result = []
        for name, spec in self.servers.items():
            env = {**spec.get("env", {}), "VOICECLAUDE_PORT": str(self.port), "VOICECLAUDE_LINE": self.line_id}
            result.append({"name": name, "command": spec["command"], "args": list(spec.get("args", [])),
                           "env": [{"name": k, "value": str(v)} for k, v in env.items()]})
        return result

    def _handshake(self, gen):
        try:
            info = self._request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                                 "clientInfo": {"name": "voice-claude", "version": "1"}}, 30)
            if info.get("protocolVersion") != 1:
                raise RuntimeError("请检查 Antigravity CLI 的 ACP 版本。")
            params = {"cwd": os.path.abspath(self.cwd), "mcpServers": self._mcp()}
            if self.session_id:
                params["sessionId"] = self.session_id
            response = self._request("session/load" if self.session_id else "session/new", params, 60)
            if gen != self.generation:
                return
            self.session_id = self.session_id or response["sessionId"]
            target, current, configurable = gemini_model(response, self.model)
            if target != current:
                if configurable:
                    self._request("session/set_config_option", {"sessionId": self.session_id, "configId": "model", "value": target}, 30)
                else:
                    self._request("session/set_model", {"sessionId": self.session_id, "modelId": target}, 30)
            if gen == self.generation:
                self.model, self._initial = target, True
                self.on_event("ready", {"session_id": self.session_id})
                self.ready.set()
        except Exception as err:
            if gen == self.generation:
                self.last_error = str(err)
                self.close()
                self.on_event("done", {"status": "error", "message": f"Antigravity 连接失败，{err}", "subtype": "handshake"})
                self.on_event("exit", -1)

    def send(self, text):
        gen = self.generation
        if self._wait_ready(gen, 100) != "ready":
            raise RuntimeError(self.last_error or "Antigravity 尚未连接，这句话没有发出去。")
        if self.turn_active:
            raise RuntimeError("Gemini 正在回答，请稍后再试。")
        self.turn_id = object()
        self.turn_active, self.interrupted, self.text = True, False, ""
        threading.Thread(target=self._prompt, args=(gen, text), daemon=True).start()

    def _prompt(self, gen, text):
        if gen != self.generation:
            return
        status, reason, error = "ok", "", ""
        try:
            sid = self.session_id
            mode = "plan" if self.looks_only() else "default"
            self._request("session/set_mode", {"sessionId": sid, "modeId": mode}, 30)
            content = [{"type": "text", "text": text}]
            if self._initial and self.system_prompt:
                content.insert(0, {"type": "text", "text": self.system_prompt})
            if gen != self.generation:
                return
            if mode == "default" and self.looks_only():
                self.interrupted = True
            if not self.interrupted:
                response = self._request("session/prompt", {"sessionId": sid, "prompt": content}, 3600)
                reason = response.get("stopReason", "")
                self._initial = False
                if reason not in ("end_turn", "cancelled"):
                    status, error = "error", f"Gemini 提前结束了回答（{reason}）"
        except Exception as err:
            status, error = "error", str(err)
        if gen != self.generation:
            return
        if self.interrupted or reason == "cancelled":
            status, error = "interrupted", ""
        self.turn_active, self.turn_id = False, None
        self.on_event("done", {"status": status, "message": error or self.text, "subtype": reason})

    def interrupt(self):
        self.interrupted = True
        if self.turn_active and self.transport:
            self._notify("session/cancel", {"sessionId": self.session_id})

    def _notification(self, method, p):
        if method != "session/update" or not self.turn_active or self.interrupted or p.get("sessionId") != self.session_id:
            return
        update = p.get("update") or {}
        kind, iid = update.get("sessionUpdate"), str(update.get("toolCallId") or "")
        if kind == "agent_message_chunk":
            text = (update.get("content") or {}).get("text") or ""
            self.text += text
            self.on_event("text", text)
        elif kind == "tool_call":
            raw = update.get("rawInput")
            self.on_event("tool", {"id": iid, "name": update.get("title") or "Antigravity",
                                   "input": raw if isinstance(raw, dict) else {}})
        elif kind == "tool_call_update" and update.get("status") in ("completed", "failed"):
            self.on_event("tool_result", {"id": iid, "name": "", "ok": update["status"] == "completed",
                                          "output": str(update.get("rawOutput") or "")[:4096], "duration_ms": 0})

    def _dispatch(self, msg):
        if "method" in msg and "id" in msg:
            threading.Thread(target=self._permission, args=(msg, self.transport, self.turn_id), daemon=True).start()
        else:
            super()._dispatch(msg)

    def _permission(self, msg, transport, turn):
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if msg["method"] != "session/request_permission":
            reply["error"] = {"code": -32601, "message": "Unsupported client method"}
        else:
            out = {"outcome": "cancelled"}
            reply["result"] = {"outcome": out}
            params = msg.get("params") or {}
            opts = {o.get("kind"): o.get("optionId") for o in params.get("options", [])}
            call = params.get("toolCall") or {}

            def active():
                return (turn is not None and turn is self.turn_id and self.turn_active and not self.interrupted
                        and params.get("sessionId") == self.session_id and not self.looks_only())

            if active() and opts.get("allow_once"):
                try:
                    yes = self.ask(call.get("title") or "工具调用", json.dumps(call, ensure_ascii=False)[:8000])
                except Exception:
                    yes = False
                choice = opts.get("allow_once" if yes else "reject_once")
                if active() and choice:
                    out.update(outcome="selected", optionId=choice)
        with self.write_lock:
            if transport is self.transport and transport:
                transport.send(json.dumps(reply))

    def rewind_to(self, *args, **kwargs):
        raise RuntimeError("Antigravity 暂不支持撤回对话。")


def probe(cfg, exe, model, timeout):
    from .config import Config
    t0 = time.monotonic()
    session = AntigravitySession(cfg or Config(), "", lambda *_: None, exe=exe, model=model)
    try:
        session.start()
        ok = session._wait_ready(session.generation, timeout) == "ready"
        msg = f"已连接 {session.model}，没有发送提示词。" if ok else session.last_error or "连接超时。"
    except Exception as err:
        ok, msg = False, str(err)
    finally:
        session.close()
    return {"ok": ok, "message": msg, "seconds": time.monotonic() - t0}
