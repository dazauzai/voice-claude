"""A small MCP client over stdio (JSON-RPC 2.0, one message per line): how the native engine reaches the same tool
servers Claude Code does (mcp_server.py, manager_server.py, desktop.py) and ok-use. Standard library only."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from typing import Any

from . import testing

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PROTOCOL = "2024-11-05"
GONE, SILENT = -5, -6  # codes of Lost: it is not there any more; it is there, and did not answer in time (mcp_links.py has more)


class McpError(RuntimeError):
    """What the server says instead of a result. code: its number for that."""
    asked = False  # it came for a call that had been sent already
    wait = 0.0  # seconds it wants to be left alone for, if it has said so

    def __init__(self, message: str = "", code: int = 0):
        super().__init__(message)
        self.code = code


class Lost(McpError):
    """No answer came: it is gone, silent or not to be reached. code: see mcp_links.py; 0 when there is nothing more to say."""


class Stopped(McpError):
    """The user stopped the turn while the tool was running."""


class McpClient:
    """One tool server as a child process. Thread-safe; started on first use, and again if it went away."""
    protocol = PROTOCOL
    me = {"name": "voice-claude", "version": "2"}  # as we say it when greeting

    def __init__(self, command: list[str] | None, env: dict[str, str] | None = None, name: str = "mcp"):
        self.command = command
        self.env = env
        self.name = name
        self.proc: subprocess.Popen | None = None
        self._write_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, dict[str, Any]] = {}
        self._tools: list[dict[str, Any]] | None = None
        self._closed = False

    # ---------- process ----------

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _command(self) -> list[str] | None:
        return self.command

    def _started(self) -> None:
        """A new process is about to run: nothing the last one said (ids, handles) holds any more."""

    def _gone(self) -> bool:
        """It is known that no answer will come."""
        return False

    def start(self) -> bool:
        with self._start_lock:
            if self.alive:
                return True
            if self._closed or (testing.under_test_runner() and self.command is None):
                return False
            cmd = self._command()
            if not cmd:
                return False
            self._started()
            env = None if self.env is None else {**os.environ, **self.env}
            try:
                self.proc = proc = subprocess.Popen(
                    cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=CREATE_NO_WINDOW)
            except OSError as e:
                log.warning("%s: could not start (%s)", self.name, e)
                return False
            threading.Thread(target=self._read, args=(proc,), daemon=True, name=f"{self.name}-out").start()
            try:
                self._hello(30.0)
                if self._closed:  # closed while it was starting: nobody else would end it
                    self._end()
                return not self._closed
            except (McpError, OSError, ValueError) as e:
                log.warning("%s: initialize failed (%s)", self.name, e)
                self._end()
                return False

    def _hello(self, timeout: float, stop: threading.Event | None = None) -> dict[str, Any]:
        said = self._rpc("initialize", {"protocolVersion": self.protocol, "capabilities": {},
                                        "clientInfo": self.me}, timeout=timeout, stop=stop)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return said

    def _end(self) -> None:
        proc, self.proc = self.proc, None
        for slot in list(self._pending.values()):
            slot["error"] = slot["error"] or f"{self.name} 已关闭"
            slot["event"].set()
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    def close(self) -> None:
        self._closed = True
        self._end()

    # ---------- messages ----------

    def _send(self, msg: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise Lost(f"{self.name} 没有在运行")
        try:
            with self._write_lock:
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise Lost(f"{self.name} 退出了") from e

    def _rpc(self, method: str, params: dict, timeout: float = 60.0, stop: threading.Event | None = None, progress: bool = False) -> dict[str, Any]:
        """progress: the server may say that it is still at it, and is given its time again whenever it does."""
        slot: dict[str, Any] = {"event": threading.Event(), "result": None, "error": None, "seen": time.monotonic()}
        with self._write_lock:
            self._next_id += 1
            rid = self._next_id
            self._pending[rid] = slot
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": {**params, "_meta": {"progressToken": rid}} if progress else params})
            while not slot["event"].wait(0.1 if stop is not None else min(timeout, 0.5)):
                if stop is not None and stop.is_set():
                    self._cancel(rid)
                    raise Stopped("已停止")
                if self._gone():
                    raise Lost(f"{self.name} 退出了", GONE)
                if time.monotonic() - slot["seen"] > timeout:
                    self._cancel(rid)
                    raise Lost(f"{self.name} {method} 等了 {timeout:g} 秒没有回应", SILENT)
            if slot["error"] is not None:
                e = slot["error"]
                if isinstance(e, McpError):
                    raise e
                code = e.get("code") if isinstance(e, dict) else 0
                raise McpError(str(e.get("message") or e if isinstance(e, dict) else e), code if isinstance(code, int) else 0)
            return slot["result"] or {}
        finally:
            self._pending.pop(rid, None)

    def _cancel(self, rid: int) -> None:
        try:
            self._send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": rid}})
        except (McpError, OSError, ValueError):
            pass

    def _read(self, proc: subprocess.Popen) -> bool:
        """Until its output ends. Has it gone by itself then?"""
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.lstrip("\ufeff"))
            except ValueError:
                continue
            if isinstance(msg, dict):
                self._take(msg)
        if self.proc is proc or self.proc is None:  # its output ended: it is gone, or as good as
            if self.proc is proc:
                self.proc = None
            for slot in list(self._pending.values()):
                if not slot["event"].is_set():
                    slot["error"] = Lost(f"{self.name} 退出了", GONE)
                    slot["event"].set()
        try:
            proc.wait(timeout=2)
            return True
        except subprocess.TimeoutExpired:
            proc.kill()
            return False

    def _take(self, msg: dict) -> None:
        """One message of the server's."""
        rid = msg.get("id")
        if "method" in msg:
            if rid is not None:  # the server asks us something: only a ping has an answer here
                try:
                    self._send({"jsonrpc": "2.0", "id": rid, "result": {}} if msg["method"] == "ping" else
                               {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "not supported"}})
                except (McpError, OSError, ValueError):
                    pass
            else:
                self._told(str(msg["method"]), msg.get("params") if isinstance(msg.get("params"), dict) else {})
            return
        slot = self._pending.get(int(rid) if isinstance(rid, str) and rid.isdecimal() else rid) if isinstance(rid, (int, float, str)) else None  # (some send 1 back as 1.0)
        if slot is not None:
            if msg.get("error") is not None:  # (some write an empty one beside the result)
                slot["error"] = msg["error"] or "error"
            else:
                slot["result"] = msg.get("result")
            slot["event"].set()

    def _told(self, method: str, params: dict) -> None:
        """What it says by itself."""
        slot = self._pending.get(params.get("progressToken")) if method == "notifications/progress" and isinstance(params.get("progressToken"), (int, float)) else None
        if slot is not None:
            slot["seen"] = time.monotonic()

    # ---------- tools ----------

    def list_tools(self) -> list[dict[str, Any]]:
        """The server's tools; [] when it does not start."""
        if self._tools is None:
            if not self.start():
                return []
            tools, cursor = [], None
            while True:
                res = self._rpc("tools/list", {"cursor": cursor} if cursor else {}, timeout=30.0)
                tools += res.get("tools") or []
                cursor = res.get("nextCursor")
                if not cursor:
                    break
            self._tools = tools
        return self._tools

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float = 86_400.0,
                  stop: threading.Event | None = None) -> dict[str, Any]:
        """timeout: a tool may ask the user before it does anything; stop ends the wait sooner."""
        if not self.start():
            return {"content": [{"type": "text", "text": f"{self.name} 没有启动起来，这个工具现在用不了。"}], "isError": True}
        return self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout, stop=stop)
