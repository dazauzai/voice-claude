"""Google Antigravity over ACP v1. Only the official CLI handles the Google account."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time

from . import depths, testing
from .engine_codex import CodexSession, OUR_SERVERS

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_catalog_lock = threading.Lock()
_discovered_models: dict[str, str] = {}  # spoken/alias -> model_id discovered from live ACP configOptions
_discovered_thoughts: dict[str, tuple[str, ...]] = {}  # model_id -> supported thought_level values


def _alias_for(model_id: str) -> str:
    low = str(model_id or "").strip().lower()
    if low == "gemini-pro-orchestrator-neon":
        return "orchestrator-neon"
    if low == "gemini-pro-orchestrator":
        return "orchestrator"
    for prefix in ("gemini-4-", "gemini-"):
        if low.startswith(prefix) and len(low) > len(prefix):
            return low[len(prefix):]
    return low


def available_models(defaults: dict[str, str] | None = None) -> dict[str, str]:
    """Known Gemini models for Antigravity: configured defaults merged with any live models discovered via ACP."""
    merged = dict(defaults or {})
    with _catalog_lock:
        seen = set(merged.values())
        for alias, mid in _discovered_models.items():
            if mid not in seen:
                key = alias if alias not in merged else mid
                merged[key] = mid
                seen.add(mid)
    return merged


def thought_levels(model: str) -> tuple[str, ...] | None:
    """Thought levels observed from ACP for `model`, or None if not yet observed."""
    key = str(model or "").strip().lower()
    with _catalog_lock:
        return _discovered_thoughts.get(key)


def find_agy():
    local = Path.home() / ".local" / "bin" / ("agy.exe" if os.name == "nt" else "agy")
    return str(local) if local.is_file() else shutil.which(local.name) or ""


def environment():
    keys = {"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GENAI_USE_VERTEXAI",
            "GOOGLE_CLOUD_PROJECT", "GOOGLE_CLOUD_LOCATION",
            "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
    return {k: v for k, v in os.environ.items() if k.upper() not in keys}


_login = None
_lock = threading.Lock()
_login_cache_lock = threading.Lock()
_login_cache: tuple[float, str, bool, str] | None = None  # (ts, exe, ok, msg)
_last_ok_login: tuple[float, str, str] | None = None  # (ts, exe, msg) for transient timeout resilience


def invalidate_login_cache():
    global _login_cache
    with _login_cache_lock:
        _login_cache = None


def login_status(force: bool = False):
    global _login_cache, _last_ok_login
    exe = find_agy()
    if not exe or testing.under_test_runner():
        return "", False, "请先安装 Google Antigravity CLI，安装后刷新。"
    now = time.monotonic()
    if not force:
        with _login_cache_lock:
            if _login_cache is not None and _login_cache[1] == exe:
                ttl = 60.0 if _login_cache[2] else 5.0
                if now - _login_cache[0] < ttl:
                    return _login_cache[1], _login_cache[2], _login_cache[3]
    try:
        status = subprocess.run([exe, "login", "--status"], timeout=12, env=environment(), creationflags=_NO_WINDOW,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        with _login_cache_lock:
            if _last_ok_login is not None and _last_ok_login[1] == exe and now - _last_ok_login[0] < 300.0:
                return exe, True, _last_ok_login[2]
        return exe, False, "无法检查登录，请更新 Antigravity CLI 后刷新。"
    ok = status.returncode == 0
    msg = "Google 已登录，使用 Antigravity 账户额度。" if ok else "请在浏览器中登录 Google，使用 Antigravity 账户额度。"
    with _login_cache_lock:
        _login_cache = (time.monotonic(), exe, ok, msg)
        if ok:
            _last_ok_login = (time.monotonic(), exe, msg)
    return exe, ok, msg


def start_login():
    global _login
    invalidate_login_cache()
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
    if config and not testing.under_test_runner():
        with _catalog_lock:
            for mid in ids:
                _discovered_models[_alias_for(mid)] = mid
    return requested or (current if current in ids else ids[0]), current, bool(config)


def thought_option(session):
    """Parse ACP `thought_level` configOption: (current_value, supported_levels, configurable)."""
    config = next((c for c in session.get("configOptions", [])
                   if c.get("id") == "thought_level" or c.get("category") == "thought_level"), {})
    if not config:
        return "", (), False
    found = []
    for group in config.get("options") or []:
        for item in group.get("options", [group]):
            val = str(item.get("value") or "").strip().lower()
            if val in depths.ORDER and val not in found:
                found.append(val)
    ordered = tuple(k for k in depths.ORDER if k in found)
    return str(config.get("currentValue") or "").strip().lower(), ordered, True


def _is_our_mcp(call: dict) -> bool:
    """Our own MCP servers gate themselves through Switchboard.gate(); never double-prompt at the ACP layer."""
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    srv = str(raw.get("ServerName") or raw.get("serverName") or raw.get("server") or "").strip().lower()
    if srv in OUR_SERVERS:
        return True
    for field in (call.get("title"), call.get("name")):
        low = str(field or "").strip().lower()
        for name in OUR_SERVERS:
            if low.startswith((f"mcp__{name}__", f"{name}:", f"{name}/", f"{name}.")):
                return True
    return False


def _call_paths(call: dict) -> list[str]:
    out = []
    for loc in call.get("locations") or []:
        if isinstance(loc, dict) and loc.get("path"):
            out.append(str(loc["path"]))
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    for k in ("Path", "path", "file_path", "TargetFile", "AbsolutePath", "DirectoryPath", "SearchPath"):
        v = raw.get(k)
        if isinstance(v, str) and v.strip() and v not in out:
            out.append(v.strip())
    return out


def _classify_tool_call(call: dict, cwd: str) -> tuple[str, str, str, dict]:
    """Map an ACP session/request_permission toolCall into Switchboard.gate(action, question, detail, facts)."""
    kind = str(call.get("kind") or "").strip().lower()
    title = str(call.get("title") or "工具调用").strip()
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    cmd = str(raw.get("CommandLine") or raw.get("command") or raw.get("cmd") or "").strip()
    file_paths = _call_paths(call)
    low_title = title.lower()
    if not kind or kind == "other":
        if cmd or low_title.startswith(("run_command", "bash", "shell")):
            kind = "execute"
        elif low_title.startswith(("write_file", "edit_file", "replace_file", "multi_replace")):
            kind = "edit"
        elif low_title.startswith(("read_file", "list_", "find_", "grep", "search_")):
            kind = "read"
    if kind == "execute" or cmd:
        shown = cmd or title
        return ("native_shell", f"允许 Gemini 运行命令：{shown[:80]}，可以吗？",
                cmd or json.dumps(call, ensure_ascii=False)[:8000], {"kind": "shell", "command": cmd, "cwd": cwd})
    if kind in ("edit", "delete", "move"):
        ckind = "delete" if kind == "delete" else "move" if kind == "move" else "update"
        changes = [{"path": p, "kind": ckind} for p in file_paths]
        verb = "删除" if kind == "delete" else "移动" if kind == "move" else "修改"
        return ("native_write", f"允许 Gemini {verb}文件（{title[:80]}）吗？",
                "\n".join(file_paths) or json.dumps(call, ensure_ascii=False)[:8000],
                {"kind": "delete_files" if kind == "delete" else "file_change", "changes": changes})
    if kind in ("read", "search", "think", "fetch"):
        return ("antigravity_read", f"允许 Gemini 查看「{title[:80]}」吗？",
                "\n".join(file_paths) or json.dumps(call, ensure_ascii=False)[:8000],
                {"kind": "read", "paths": file_paths})
    return ("native_shell", f"允许 Gemini 执行「{title[:80]}」吗？",
            json.dumps(call, ensure_ascii=False)[:8000], {"kind": "antigravity_tool", "title": title})


class AntigravitySession(CodexSession):
    """Reuse the stdio transport, pending requests, reader and process lifecycle. All wire messages use ACP."""

    def __init__(self, cfg, system_prompt, on_event, *, model=None, effort=None, ask=None, gated=False, **kwargs):
        super().__init__(cfg, system_prompt, on_event, model=model, effort=effort, **kwargs)
        self.provider, self.model = "antigravity", model or ""
        self.ask = ask or (lambda *a: (False, "") if gated else False)
        self._ask_gated = bool(gated)
        self._initial = True
        self._model_configurable = False
        self._thought_levels: tuple[str, ...] = ()
        self._thought_configurable = False
        self._applied_effort = ""
        self._thinking = False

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
            self._model_configurable = bool(configurable)
            after_model = response
            if target != current:
                if configurable:
                    updated = self._request("session/set_config_option", {"sessionId": self.session_id, "configId": "model", "value": target}, 30)
                    if isinstance(updated, dict) and updated.get("configOptions"):
                        after_model = updated
                else:
                    self._request("session/set_model", {"sessionId": self.session_id, "modelId": target}, 30)
            cur_thought, levels, thought_cfg = thought_option(after_model)
            self._thought_levels, self._thought_configurable = levels, thought_cfg
            if thought_cfg and not testing.under_test_runner():
                with _catalog_lock:
                    _discovered_thoughts[target.lower()] = levels
            self._applied_effort = cur_thought
            if thought_cfg and self.effort:
                want = depths.nearest(self.effort, levels)
                if want and want != cur_thought:
                    self._request("session/set_config_option",
                                  {"sessionId": self.session_id, "configId": "thought_level", "value": want}, 30)
                    self._applied_effort = want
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
        self._thinking = False
        try:
            sid = self.session_id
            if self._thought_configurable and self.effort:
                want = depths.nearest(self.effort, self._thought_levels)
                if want and want != self._applied_effort:
                    self._request("session/set_config_option",
                                  {"sessionId": sid, "configId": "thought_level", "value": want}, 30)
                    self._applied_effort = want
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
        if self._thinking:
            self._thinking = False
            self.on_event("thought", {"text": "", "done": True})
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
        if kind == "agent_thought_chunk":
            piece = (update.get("content") or {}).get("text") or ""
            if piece:
                self._thinking = True
                self.on_event("thought", {"text": piece, "done": False})
        elif kind == "agent_message_chunk":
            if self._thinking:
                self._thinking = False
                self.on_event("thought", {"text": "", "done": True})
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
                if self._ask_gated and _is_our_mcp(call):
                    yes = True
                elif self._ask_gated:
                    try:
                        action, question, detail, facts = _classify_tool_call(call, self.cwd)
                        ok, _ = self.ask(action, question, detail, facts)
                        yes = bool(ok)
                    except Exception:
                        yes = False
                else:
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

    def restart(self, model=None, provider=None, fresh=False):
        """Hot-switch model on the live ACP session when possible (avoiding a 6-8s full agy process restart)."""
        if (not fresh and model and provider in (None, "antigravity") and self.alive and self.ready.is_set()
                and self._model_configurable and self.session_id and not self.turn_active):
            try:
                if model != self.model:
                    updated = self._request("session/set_config_option",
                                            {"sessionId": self.session_id, "configId": "model", "value": model}, 30)
                    self.model = model
                    if isinstance(updated, dict) and updated.get("configOptions"):
                        cur_thought, levels, thought_cfg = thought_option(updated)
                        self._thought_levels, self._thought_configurable, self._applied_effort = levels, thought_cfg, cur_thought
                        if thought_cfg and not testing.under_test_runner():
                            with _catalog_lock:
                                _discovered_thoughts[model.lower()] = levels
                if self._thought_configurable and self.effort:
                    want = depths.nearest(self.effort, self._thought_levels)
                    if want and want != self._applied_effort:
                        self._request("session/set_config_option",
                                      {"sessionId": self.session_id, "configId": "thought_level", "value": want}, 30)
                        self._applied_effort = want
                return
            except CodexSession.Gone:
                pass
            except Exception:
                if not self.alive:
                    pass
                else:
                    raise
        super().restart(model=model, provider=provider, fresh=fresh)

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
