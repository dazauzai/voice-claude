"""High-risk gated MCP proxy and Python client for ok-oldking/ok-use (Windows background computer use + UIA + Playwright).

Replaces legacy pyautogui-based desktop.py as the default desktop backend:
- Safe observe / accessibility / UI / browser actions run automatically without interrupting the user.
- High-risk actions (system shell commands via `run_command`, killing processes via `kill_process`, elevated
  launches, or destructive file-deletion/overwrite UI actions flagged by risk.py) go through voice-claude's
  spoken/UI approval gate (POST /ask to VOICECLAUDE_PORT) before forwarding to ok-use.

Can be used in two ways:
1. Standalone stdio MCP server (`python -X utf8 voiceclaude/ok_use_mcp.py`) for ClaudeSession & CodexSession.
2. In-process Python bridge (`OkUseBridge`) for NativeSession (DeepSeek / Kimi / OpenAI API key).
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from voiceclaude import risk, testing  # noqa: E402

log = logging.getLogger("ok_use_mcp")

PORT = os.environ.get("VOICECLAUDE_PORT", "")
LINE = os.environ.get("VOICECLAUDE_LINE", "")
ASK_TIMEOUT = 90
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Tools that ALWAYS require spoken/UI approval before executing
ALWAYS_GATED_TOOLS = {"run_command", "kill_process"}

INSTALL_HELP = (
    "本机尚未安装 ok-use（Windows 后台桌面与浏览器控制引擎）。\n"
    "安装命令（PowerShell）：\n"
    "  uv tool install ok-use\n"
    "  ok-use setup --admin off --auto-approve yes\n"
    "或者在当前 Python 环境中运行：pip install ok-use"
)


def find_ok_use_command() -> list[str] | None:
    """Locate the ok-use MCP stdio server command on Windows."""
    local_bin = Path.home() / ".local" / "bin" / "ok-use.exe"
    if local_bin.is_file():
        return [str(local_bin)]
    exe = shutil.which("ok-use.exe") or shutil.which("ok-use")
    if exe:
        return [exe]
    # Check Scripts next to current interpreter (e.g., venv or global Python)
    for cand in (
        Path(sys.executable).parent / "ok-use.exe",
        Path(sys.executable).parent / "Scripts" / "ok-use.exe",
    ):
        if cand.is_file():
            return [str(cand)]
    # Check standard per-user Windows Python installs (%LOCALAPPDATA%\Programs\Python\Python*\Scripts\ok-use.exe)
    py_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Python"
    if py_root.is_dir():
        for py_dir in sorted(py_root.glob("Python*"), reverse=True):
            cand = py_dir / "Scripts" / "ok-use.exe"
            if cand.is_file():
                return [str(cand)]
    if importlib.util.find_spec("ok_use") is not None:
        return [sys.executable, "-m", "ok_use", "--local"]
    return None


def is_installed() -> bool:
    return find_ok_use_command() is not None


def _command_is_destructive(cmd: str) -> bool:
    kind, _ = risk.classify("shell", "", cmd, {"kind": "shell", "command": cmd})
    return bool(kind)


def classify_high_risk(tool_name: str, arguments: dict[str, Any] | None) -> tuple[bool, str, str, dict[str, Any]]:
    """Classify an ok-use tool call.

    Returns (needs_approval, action_key, spoken_question, facts).
    Only high-risk operations (system commands, killing processes, elevated launches, destructive deletes/overwrites)
    return needs_approval=True; routine read, UIA, window, and browser operations return False.
    """
    args = arguments if isinstance(arguments, dict) else {}
    name = (tool_name or "").strip().lower()

    if name == "run_command":
        cmd = str(args.get("command") or args.get("cmd") or "").strip()
        admin = bool(args.get("admin"))
        prefix = "以管理员权限运行系统命令" if admin else "运行系统命令"
        short_cmd = cmd[:90] + ("…" if len(cmd) > 90 else "")
        return True, "ok_use_command", f"ok-use 想{prefix}：{short_cmd}，可以吗？", {"kind": "shell", "command": cmd, "admin": admin}

    if name == "kill_process":
        target = str(args.get("pid") or args.get("name") or args.get("process") or "未知进程")
        return True, "ok_use_kill", f"ok-use 想结束进程 {target}，可以吗？", {"kind": "kill_process", "target": target}

    if name == "launch":
        target = str(args.get("target") or args.get("path") or args.get("command") or "")
        elevated = bool(args.get("elevated") or args.get("admin"))
        if elevated:
            return True, "ok_use_command", f"ok-use 想以管理员权限启动 {target}，可以吗？", {"kind": "shell", "command": target, "admin": True}
        if _command_is_destructive(target):
            return True, "ok_use_command", f"ok-use 想执行删除/覆盖操作 {target}，可以吗？", {"kind": "shell", "command": target}
        return False, "", "", {}

    if name == "batch":
        steps = args.get("steps")
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                sub_name = str(step.get("tool") or step.get("name") or "")
                sub_args = {k: v for k, v in step.items() if k not in ("tool", "name")}
                need, act, q, facts = classify_high_risk(sub_name, sub_args)
                if need:
                    return True, act, f"批量操作中包含高危步骤：{q}", facts
        return False, "", "", {}

    if name == "key":
        keys_raw = str(args.get("keys") or args.get("key") or "")
        key_list = [k.strip().lower() for k in keys_raw.replace("+", " ").split() if k.strip()]
        kind, reason = risk.classify("hotkey", "", keys_raw, {"kind": "hotkey", "keys": key_list})
        if kind:
            return True, "ok_use_delete", f"ok-use 想执行删除按键（{keys_raw}，{reason}），可以吗？", {"kind": "hotkey", "keys": key_list}
        return False, "", "", {}

    if name in ("element_action", "click", "double_click"):
        target_label = str(args.get("name") or args.get("label") or args.get("target") or args.get("element") or "")
        kind, reason = risk.classify("click", "", target_label, {"kind": "click", "target": target_label})
        if kind:
            return True, "ok_use_delete", f"ok-use 想点击高危按钮「{target_label}」（{reason}），可以吗？", {"kind": "click", "target": target_label}
        return False, "", "", {}

    if name in ("type_text", "set_text"):
        txt = str(args.get("text") or "")
        win = str(args.get("window") or "")
        kind, reason = risk.classify("type", "", txt, {"kind": "type", "text": txt, "window": win})
        if kind:
            return True, "ok_use_delete", f"ok-use 想输入可能删除或覆盖文件的内容（{reason}），可以吗？", {"kind": "type", "text": txt, "window": win}
        return False, "", "", {}

    return False, "", "", {}


def post_ask(action: str, question: str, detail: str = "", facts: dict | None = None,
             *, port: str = "", line: str = "") -> tuple[bool, str]:
    """Send an approval request to voice-claude's local control endpoint (POST /ask)."""
    p = port or PORT
    ln = line or LINE
    if not p:
        return False, "语音助手控制端口未设置，已拒绝高危操作。"
    payload: dict[str, Any] = {"action": action, "question": question, "detail": detail, "line": ln}
    if facts:
        payload["facts"] = facts
    req = urllib.request.Request(
        f"http://127.0.0.1:{p}/ask",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=ASK_TIMEOUT) as r:
            d = json.load(r)
            return bool(d.get("ok")), str(d.get("message") or "")
    except urllib.error.HTTPError as e:
        try:
            d = json.load(e)
            return bool(d.get("ok")), str(d.get("message") or str(e))
        except Exception:
            return False, str(e)
    except Exception as e:
        return False, f"向用户申请高危操作失败（{e}），未执行。"


class OkUseBridge:
    """Manages an ok-use stdio MCP child process and enforces the high-risk gate on tool calls."""

    def __init__(self, *, command: list[str] | None = None,
                 ask_fn: Callable[[str, str, str, dict | None], tuple[bool, str]] | None = None):
        self.command = command
        self.ask_fn = ask_fn or (lambda a, q, d, f=None: post_ask(a, q, d, f))
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, dict[str, Any]] = {}
        self._initialized = False
        self._tools_cache: list[dict[str, Any]] | None = None

    def available(self) -> bool:
        return bool(self.command or find_ok_use_command())

    def start(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        if testing.under_test_runner() and self.command is None:
            return False
        cmd = self.command or find_ok_use_command()
        if not cmd:
            return False
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=CREATE_NO_WINDOW,
        )
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True, name="ok-use-mcp-out").start()
        try:
            self._rpc("initialize", {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "voice-claude-ok-use-bridge", "version": "1.0"},
            }, timeout=20.0)
            self._notify("notifications/initialized", {})
            self._initialized = True
            return True
        except Exception as e:
            log.warning("ok-use initialize failed: %s", e)
            self.close()
            return False

    def close(self) -> None:
        proc, self.proc = self.proc, None
        self._initialized = False
        for slot in list(self._pending.values()):
            slot["error"] = "ok-use closed"
            slot["event"].set()
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()

    def _notify(self, method: str, params: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            return
        with self._lock:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _rpc(self, method: str, params: dict, timeout: float = 60.0) -> dict[str, Any]:
        if self.proc is None or self.proc.stdin is None:
            raise RuntimeError("ok-use 进程未启动")
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            slot = {"event": threading.Event(), "result": None, "error": None}
            self._pending[rid] = slot
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        try:
            if not slot["event"].wait(timeout):
                raise RuntimeError(f"ok-use {method} 超时")
            if slot["error"] is not None:
                raise RuntimeError(str(slot["error"]))
            return slot["result"] or {}
        finally:
            self._pending.pop(rid, None)

    def _reader(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = msg.get("id")
            if rid in self._pending:
                slot = self._pending[rid]
                if "error" in msg:
                    slot["error"] = msg["error"]
                else:
                    slot["result"] = msg.get("result")
                slot["event"].set()
        for slot in list(self._pending.values()):
            if not slot["event"].is_set():
                slot["error"] = "ok-use 进程已退出"
                slot["event"].set()

    def list_tools(self) -> list[dict[str, Any]]:
        if self._tools_cache is not None:
            return self._tools_cache
        if not self.start():
            return [{
                "name": "ok_use_status",
                "description": "查看 ok-use 桌面控制引擎安装状态与安装指引。",
                "inputSchema": {"type": "object", "properties": {}},
            }]
        res = self._rpc("tools/list", {}, timeout=20.0)
        tools = res.get("tools") or []
        self._tools_cache = tools
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "ok_use_status" and not self.available():
            return {"content": [{"type": "text", "text": INSTALL_HELP}], "isError": False}

        needs_approval, action_key, question, facts = classify_high_risk(name, args)
        if needs_approval:
            detail = json.dumps(args, ensure_ascii=False)[:300]
            ok, why = self.ask_fn(action_key, question, detail, facts)
            if not ok:
                return {
                    "content": [{"type": "text", "text": why or "用户拒绝了这项高危操作，未执行。"}],
                    "isError": True,
                }

        if not self.start():
            return {"content": [{"type": "text", "text": INSTALL_HELP}], "isError": True}
        return self._rpc("tools/call", {"name": name, "arguments": args}, timeout=120.0)


def run_stdio_proxy() -> None:
    """Run as a lightweight JSON-RPC 2.0 MCP stdio server proxying to ok-use with high-risk gating."""
    bridge = OkUseBridge()
    write_lock = threading.Lock()

    def reply(obj: dict[str, Any]) -> None:
        with write_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            rid = msg.get("id")
            method = msg.get("method", "")
            params = msg.get("params") or {}
            if rid is None:
                continue  # notification
            try:
                if method == "initialize":
                    reply({
                        "jsonrpc": "2.0", "id": rid,
                        "result": {
                            "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "desktop-ok-use", "version": "1.0.0"},
                            "instructions": (
                                "桌面与浏览器控制由 ok-use 提供（后台不抢键鼠、支持 UIA 控件树、Playwright 浏览器与 UAC）。"
                                "常规观察与界面操作直接执行；删除文件、运行系统命令和结束进程会自动弹出审批确认。"
                            ),
                        },
                    })
                elif method == "tools/list":
                    reply({"jsonrpc": "2.0", "id": rid, "result": {"tools": bridge.list_tools()}})
                elif method == "tools/call":
                    tname = str(params.get("name") or "")
                    targs = params.get("arguments") or {}

                    def _handle_call(req_id=rid, tool_name=tname, tool_args=targs):
                        try:
                            res = bridge.call_tool(tool_name, tool_args)
                            reply({"jsonrpc": "2.0", "id": req_id, "result": res})
                        except Exception as exc:
                            reply({"jsonrpc": "2.0", "id": req_id, "result": {
                                "content": [{"type": "text", "text": f"ok-use 调用失败：{exc}"}], "isError": True,
                            }})

                    threading.Thread(target=_handle_call, daemon=True).start()
                elif method == "ping":
                    reply({"jsonrpc": "2.0", "id": rid, "result": {}})
                else:
                    reply({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}})
            except Exception as exc:
                reply({"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": str(exc)}})
    finally:
        bridge.close()


if __name__ == "__main__":
    run_stdio_proxy()
