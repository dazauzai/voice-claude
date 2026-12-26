"""ok-use (ok-oldking/ok-use: Windows computer use through the accessibility tree, background windows, Playwright)
behind voice-claude's approval gate.

Looking at windows and everyday clicking and typing run without a question; what can do damage is asked about first
(POST /ask, voice-claude's one gate): system commands, ending processes, starting scripts or something as
administrator, buttons and keys that delete or overwrite, and taking the real mouse and keyboard. The desktop entries
of the permissions table set to 禁止 hold here too, and only the line in front may work the desktop.

Used in two ways:
1. A stdio MCP server (`python -X utf8 voiceclaude/ok_use_mcp.py`) for Claude Code and Codex lines.
2. `OkUseBridge` in process, for the native engine.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from voiceclaude import mcp_client, risk, testing, wipes  # noqa: E402

log = logging.getLogger("ok_use_mcp")

PORT = os.environ.get("VOICECLAUDE_PORT", "")
LINE = os.environ.get("VOICECLAUDE_LINE", "")
ASK_TIMEOUT = 86_400  # seconds: a question waits until the user answers it
FOREGROUND_GRANT = 120.0  # seconds one yes to "take the mouse and keyboard" lasts: a task is many such steps

# Never the `ok-use setup` command: it rewrites the user's own Claude Code and Codex settings.
INSTALL_HELP = ("本机还没装 ok-use（后台操作 Windows 窗口的工具）。在 PowerShell 里运行：\n"
                "  uv tool install ok-use\n"
                "没有 uv 就用：py -m pip install --user ok-use")

# ok-use tool -> the permissions-table entry it falls under (禁止 there holds here; only the line in front may do it)
DESKTOP_KINDS = {
    **dict.fromkeys(("screenshot", "zoom", "inspect_window", "find_elements", "element_text", "list_controls", "list_windows",
                     "clipboard_read"), "screenshot"),
    **dict.fromkeys(("click", "double_click", "mouse_move", "mouse_down", "mouse_up", "drag", "element_action"), "click"),
    **dict.fromkeys(("type_text", "set_text", "clipboard_write"), "type"),
    "key": "hotkey", "scroll": "scroll", **dict.fromkeys(("launch", "window_action"), "open_app"),
}


def find_ok_use_command() -> list[str] | None:
    """The command that serves ok-use's MCP tools over stdio, wherever it was installed; None when it is not."""
    home = Path.home()
    for cand in (home / ".local" / "bin" / "ok-use.exe",  # uv tool install
                 home / ".ok-use" / "venv" / "Scripts" / "ok-use.exe",  # its own setup script
                 Path(sys.executable).parent / "ok-use.exe", Path(sys.executable).parent / "Scripts" / "ok-use.exe"):
        if cand.is_file():
            return [str(cand)]
    exe = shutil.which("ok-use.exe") or shutil.which("ok-use")
    if exe:
        return [exe]
    for root in (Path(os.environ.get("LOCALAPPDATA") or home) / "Programs" / "Python", Path(os.environ.get("APPDATA") or home) / "Python"):
        if root.is_dir():
            for cand in sorted(root.glob("Python*/Scripts/ok-use.exe"), reverse=True):
                return [str(cand)]
    if importlib.util.find_spec("ok_use") is not None:
        return [sys.executable, "-m", "ok_use"]
    return None


def is_installed() -> bool:
    return find_ok_use_command() is not None


# ---------- what is asked about ----------

Risk = tuple[bool, str, str, dict[str, Any]]  # (ask first, permissions-table action, the question, facts for risk.classify)
SAFE: Risk = (False, "", "", {})


def _short(text: str, n: int = 90) -> str:
    text = " ".join(str(text).split())
    return text[:n] + ("…" if len(text) > n else "")


def takes_over(tool: str, args: dict) -> bool:
    """Does this call use the real mouse and keyboard (the user cannot use theirs meanwhile)?"""
    mode = str(args.get("mode") or "auto").lower()
    if tool == "drag":
        return mode != "background"
    if tool == "element_action":
        return bool(args.get("allow_focus_change"))
    if tool in ("click", "double_click", "mouse_move", "mouse_down", "mouse_up", "scroll", "type_text", "key"):
        return mode == "foreground" or (mode != "background" and args.get("window") in (None, ""))
    return False


def classify_high_risk(tool_name: str, arguments: dict[str, Any] | None, *, label_of: Callable[[dict], str] | None = None,
                       window_of: Callable[[dict], dict] | None = None) -> Risk:
    """What to ask before this ok-use call, if anything. label_of(args): the name of the element or spot it acts on
    (element ids such as e12 say nothing by themselves). window_of(args): {"window": title, "program": exe,
    "session": a Claude session runs there}."""
    args = arguments if isinstance(arguments, dict) else {}
    name = (tool_name or "").strip().lower()

    if name == "run_command":
        cmd, admin = str(args.get("command") or "").strip(), bool(args.get("admin"))
        return (True, "ok_use_command", f"想{'用管理员权限' if admin else ''}运行系统命令：{_short(cmd)}，可以吗？",
                {"kind": "shell", "command": cmd, "admin": admin})
    if name == "kill_process":
        target = str(args.get("pid") or "")
        return True, "ok_use_kill", f"想结束进程 {target}，可以吗？", {"kind": "kill_process", "target": target}
    if name == "launch":
        target, more = str(args.get("target") or ""), str(args.get("arguments") or "")
        line = f"{target} {more}".strip()
        if args.get("elevated"):
            return (True, "ok_use_command", f"想用管理员权限打开：{_short(line)}，可以吗？",
                    {"kind": "shell", "command": line, "admin": True})
        why = risk.launch_dangers(target, more) or _wiped(line)
        return (True, "ok_use_command", f"想打开：{_short(line)}（{why}），可以吗？", {"kind": "shell", "command": line}) if why else SAFE

    where = window_of(args) if window_of is not None and name in DESKTOP_KINDS else {}
    if name == "key":
        keys_raw = str(args.get("keys") or "")
        facts = {**where, "kind": "hotkey", "keys": [k.strip().lower() for k in keys_raw.split("+") if k.strip()]}
        kind, why = risk.classify("hotkey", "", keys_raw, facts)
        return _ask("hotkey", kind, why, f"想按 {keys_raw}，可以吗？", facts)
    if name in ("type_text", "set_text") or (name == "element_action" and str(args.get("action") or "").lower() == "set_value"):
        text = str(args.get("value" if name == "element_action" else "text") or "")
        facts = {**where, "kind": "type", "text": text}
        kind, why = risk.classify("type", "", text, facts)
        title, program = str(where.get("window") or ""), str(where.get("program") or "")
        if not kind and (risk.hosts_commands(program) or risk.TERMINAL.search(title) or risk.LAUNCH_BOX.search(title)):
            danger = risk.shell_dangers(text) or _wiped(text)  # typed into a terminal: it is a command
            if danger:
                return True, "ok_use_command", f"想在命令行里输入：{_short(text)}（{danger}），可以吗？", {"kind": "shell", "command": text}
        return _ask("type", kind, why, f"想输入「{_short(text, 40)}」，可以吗？", facts)
    if name in ("element_action", "click", "double_click", "mouse_down"):
        label = label_of(args) if label_of is not None else ""
        facts = {**where, "kind": "click", "target": label}
        kind, why = risk.classify("click", "", label, facts)
        return _ask("click", kind, why, f"想点「{label}」，可以吗？" if label else "想在那里点一下，可以吗？", facts)
    if name == "drag" and where.get("session"):
        return _ask("click", risk.SEND, risk.SENDS_WHY, "想在那里拖动，可以吗？", {**where, "kind": "click", "target": ""})
    return SAFE


def _wiped(line: str) -> str:
    """What no yes lets through (wipes.py) has to come to the gate, which says so."""
    no = wipes.judge(line, "", False)
    return f"会{no.what}" if no else ""


def _ask(kind_of_step: str, kind: str | None, why: str, question: str, facts: dict) -> Risk:
    if kind is None:
        return SAFE
    if kind in (risk.CLAUDE, risk.SEND):  # words into another Claude: the gate asks it like a message and says why
        return True, kind_of_step, question, facts
    return True, "ok_use_delete", f"{why}：{question}", facts


def questions(tool: str, args: dict, *, label_of=None, window_of=None) -> list[Risk]:
    """What to ask before this call; a batch: one question for each permission its steps fall under."""
    if (tool or "").strip().lower() != "batch":
        r = classify_high_risk(tool, args, label_of=label_of, window_of=window_of)
        return [r] if r[0] else []
    steps = args.get("steps")
    groups: dict[str, list[Risk]] = {}
    for step in steps if isinstance(steps, list) else []:
        for r in questions(*step_call(step), label_of=label_of, window_of=window_of) if isinstance(step, dict) else []:
            groups.setdefault(r[1], []).append(r)
    out = []
    for action, risky in groups.items():
        if len(risky) == 1:
            out.append((True, action, f"一串步骤里有一步要问你：{risky[0][2]}", risky[0][3]))
            continue
        says = "；".join(r[2].removesuffix("，可以吗？") for r in risky[:4]) + (f"；还有 {len(risky) - 4} 步" if len(risky) > 4 else "")
        out.append((True, action, f"一串步骤里有 {len(risky)} 步要问你：{says}。可以吗？", {"kind": "steps", "steps": [r[3] for r in risky]}))
    return out


def step_call(step: dict) -> tuple[str, dict]:
    """A batch step as ok-use reads it: the tool under "tool" (or "name"), its arguments under "args" or beside it."""
    step = dict(step)
    tool = step.pop("tool", None) or step.pop("name", None)
    args = step.pop("args", None)
    return str(tool or "").strip().lower(), args if isinstance(args, dict) and args else step


def desktop_kinds(tool: str, args: dict) -> set[str]:
    """The permissions-table entries a call falls under; "other" for one that touches no window."""
    name = (tool or "").strip().lower()
    if name == "batch":
        steps = args.get("steps")
        return set().union(*(desktop_kinds(*step_call(s)) for s in steps if isinstance(s, dict))) if isinstance(steps, list) else set()
    return set() if name == "wait" else {DESKTOP_KINDS.get(name, "other")}


# ---------- voice-claude's side ----------

def _post(path: str, payload: dict, port: str = "", timeout: float = ASK_TIMEOUT) -> tuple[bool, str]:
    p = port or PORT
    if not p:
        return False, "语音助手没有在运行，没有执行。"
    req = urllib.request.Request(f"http://127.0.0.1:{p}/{path}", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            d = json.load(e)
        except Exception:
            return False, str(e)
    except Exception as e:
        return False, f"问不到用户（{e}），没有执行。"
    return bool(d.get("ok")), str(d.get("message") or "")


def post_ask(action: str, question: str, detail: str = "", facts: dict | None = None, *, port: str = "",
             line: str = "") -> tuple[bool, str]:
    """The approval question, through voice-claude's local control endpoint (POST /ask)."""
    payload: dict[str, Any] = {"action": action, "question": question, "detail": detail, "line": line or LINE}
    if facts:
        payload["facts"] = facts
    return _post("ask", payload, port)


def post_check(kinds: list[str], *, port: str = "", line: str = "") -> tuple[bool, str]:
    """May this line do these kinds of desktop steps now (in front, none set to 禁止)? Asks the user nothing."""
    return _post("desktop_check", {"kinds": kinds, "line": line or LINE}, port, timeout=15)


_ELEMENT = re.compile(r'^\s*(e\d+)\s+(\S+)\s+"((?:[^"\\]|\\.)*)"(?:.*?@\[\s*(-?\d+),\s*(-?\d+),\s*(\d+),\s*(\d+)\s*\])?', re.S)


class OkUseBridge(mcp_client.McpClient):
    """ok-use as a child process, with the gate in front of every call."""

    def __init__(self, *, command: list[str] | None = None,
                 ask_fn: Callable[[str, str, str, dict | None], tuple[bool, str]] | None = None,
                 check_fn: Callable[[list[str]], tuple[bool, str]] | None = None):
        super().__init__(command, name="ok-use")
        self.ask_fn = ask_fn or (lambda a, q, d, f=None: post_ask(a, q, d, f))
        self.check_fn = check_fn or post_check
        self._elements: dict[str, dict[str, Any]] = {}  # id -> {label, rect, window}, from what find_elements returned
        self._windows: tuple[float, list[dict]] = (0.0, [])
        self._foreground_until = 0.0

    def _command(self) -> list[str] | None:
        return self.command or find_ok_use_command()

    def _started(self) -> None:
        self._elements.clear()

    def available(self) -> bool:
        return bool(self._command())

    def list_tools(self) -> list[dict[str, Any]]:
        tools = super().list_tools()
        return tools or [{"name": "ok_use_status", "description": "看 ok-use（桌面控制）装没装，和怎么装。",
                          "inputSchema": {"type": "object", "properties": {}}}]

    # ----- what the ids and coordinates stand for -----

    def _learn(self, value: Any, window: Any) -> None:
        """Remember the elements a result lists: `e12 button "Save" @[x, y, w, h]`."""
        if isinstance(value, dict):
            for v in value.values():
                self._learn(v, window)
        elif isinstance(value, list):
            for v in value:
                self._learn(v, window)
        elif isinstance(value, str):
            m = _ELEMENT.match(value)
            if m:
                if len(self._elements) > 5000:
                    self._elements.clear()
                rect = tuple(int(x) for x in m.group(4, 5, 6, 7)) if m.group(4) is not None else None
                self._elements[m.group(1)] = {"label": m.group(3).replace('\\"', '"'), "rect": rect, "window": window}
            elif value[:1] in "{[":
                try:
                    self._learn(json.loads(value), window)
                except ValueError:
                    pass

    def _learn_result(self, args: dict, result: dict) -> None:
        for c in result.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                self._learn(str(c.get("text") or ""), args.get("window"))

    def label_of(self, args: dict) -> str:
        """The name of the element an id stands for, or of the listed element under a click's coordinates."""
        eid = re.match(r"\s*(e\d+)", str(args.get("element") or ""))
        if eid:
            return str((self._elements.get(eid.group(1)) or {}).get("label") or "")
        x, y = args.get("x"), args.get("y")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            return ""
        hits = [e for e in self._elements.values() if e["rect"] and e["label"] and str(e["window"]) == str(args.get("window"))
                and e["rect"][0] <= x < e["rect"][0] + e["rect"][2] and e["rect"][1] <= y < e["rect"][1] + e["rect"][3]]
        return str(min(hits, key=lambda e: e["rect"][2] * e["rect"][3])["label"]) if hits else ""

    def window_of(self, args: dict) -> dict:
        """The window a call acts in: its title, its program, and whether a Claude session runs there."""
        window = args.get("window")
        if window in (None, "") and args.get("element"):
            eid = re.match(r"\s*(e\d+)", str(args["element"]))
            window = (self._elements.get(eid.group(1)) or {}).get("window") if eid else None
        found = self._find_window(window)
        if not found:
            return {"window": str(window or "")}
        program, title = str(found.get("process") or "").lower(), str(found.get("title") or "")
        return {"window": title, "program": program, "session": _claude_window(int(found.get("hwnd") or 0), program)}

    def _list_windows(self, fresh: bool = False) -> list[dict]:
        at, windows = self._windows
        if fresh or time.monotonic() - at > 3.0:
            try:
                res = self._rpc("tools/call", {"name": "list_windows", "arguments": {}}, timeout=10.0) if self.start() else {}
                windows = json.loads(next(c["text"] for c in res.get("content") or [] if c.get("type") == "text")).get("windows") or []
            except (mcp_client.McpError, StopIteration, ValueError, KeyError, AttributeError, OSError):
                windows = []
            self._windows = (time.monotonic(), windows)
        return windows

    def _find_window(self, window: Any) -> dict | None:
        """The window ok-use would act in, read the way it reads `window` (control.py's resolve: the topmost match)."""
        want = str(window if window is not None else "").strip().lower()
        want = want.removeprefix("hwnd:")
        if want.startswith("0x"):
            want = str(int(want, 16)) if re.fullmatch(r"0x[0-9a-f]+", want) else want

        def match(w: dict) -> bool:
            if not want:
                return bool(w.get("foreground"))  # the screen: whatever is in front
            if want.isdigit():
                return str(w.get("hwnd")) == want
            if want.startswith("pid:"):
                return str(w.get("pid")) == want[4:].strip()
            if want.startswith("process:"):
                return str(w.get("process") or "").lower() in (want[8:], want[8:] + ".exe")
            return want.removeprefix("title:") in str(w.get("title") or "").lower()
        return next((w for w in self._list_windows() if match(w)), None) or \
            next((w for w in self._list_windows(fresh=True) if match(w)), None)

    # ----- the gate -----

    def _allowed(self, name: str, args: dict) -> str:
        """"" when the call may run; else what to tell the model."""
        kinds = desktop_kinds(name, args)
        if kinds:
            ok, why = self.check_fn(sorted(kinds))
            if not ok:
                return why or "现在不能动桌面，没有执行。"
        for _, action, question, facts in questions(name, args, label_of=self.label_of, window_of=self.window_of):
            ok, why = self.ask_fn(action, question, json.dumps(args, ensure_ascii=False)[:600], facts)
            if not ok:
                return why or "用户没有同意，没有执行。"
        steps = [step_call(s) for s in args.get("steps") or [] if isinstance(s, dict)] if name == "batch" else [(name, args)]
        if any(takes_over(t, a) for t, a in steps) and time.monotonic() > self._foreground_until:
            ok, why = self.ask_fn("ok_use_foreground", "接下来要用你的鼠标和键盘操作一会儿，可以吗？",
                                  json.dumps(args, ensure_ascii=False)[:600], {"kind": "foreground"})
            if not ok:
                return why or "用户没有同意占用鼠标键盘。换后台的做法：带上 window，用 find_elements / element_action / set_text。"
            self._foreground_until = time.monotonic() + FOREGROUND_GRANT
        return ""

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, *, timeout: float = 180.0,
                  stop: threading.Event | None = None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        if not self.available():
            return {"content": [{"type": "text", "text": INSTALL_HELP}], "isError": name != "ok_use_status"}
        if name == "ok_use_status":
            return {"content": [{"type": "text", "text": "ok-use 装好了。"}], "isError": False}
        why = self._allowed((name or "").strip().lower(), args)
        if why:
            return {"content": [{"type": "text", "text": why}], "isError": True}
        if stop is not None and stop.is_set():
            raise mcp_client.Stopped("已停止")
        res = super().call_tool(name, args, timeout=timeout, stop=stop)
        self._learn_result(args, res)
        return res


def _claude_window(hwnd: int, program: str) -> bool:
    """Does a Claude session run in this window? (desktop.runs_claude; loaded only for windows where one could)"""
    if program == "claude.exe":
        return True
    if not hwnd or not risk.hosts_commands(program) or testing.under_test_runner():
        return False
    try:
        from voiceclaude import desktop
        return desktop.runs_claude(hwnd, program)
    except Exception:
        log.warning("could not check the window for a Claude session", exc_info=True)
        return True  # a terminal we cannot look into: asked rather than missed


# ---------- the stdio server ----------

SERVER_INSTRUCTIONS = ("桌面和浏览器控制（ok-use）：在后台操作窗口，不占用户的鼠标键盘。平常的查看、点击、输入直接做；运行系统命令、结束进程、"
                       "删除或覆盖、占用鼠标键盘会自动问用户，被拒绝就不要再试同一个动作。")


def run_stdio_proxy(stdin=None, stdout=None, bridge: OkUseBridge | None = None) -> None:
    """Serve ok-use's tools over stdio with the gate in front (Claude Code and Codex lines start this)."""
    bridge = bridge or OkUseBridge()
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    write_lock = threading.Lock()

    def reply(rid, result: dict | None = None, error: str = "", code: int = -32000) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        msg.update({"error": {"code": code, "message": error}} if error else {"result": result or {}})
        with write_lock:
            stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
            stdout.flush()

    def work(rid, method: str, params: dict) -> None:
        try:
            if method == "tools/list":
                reply(rid, {"tools": bridge.list_tools()})
            else:
                reply(rid, bridge.call_tool(str(params.get("name") or ""), params.get("arguments") or {}))
        except Exception as e:
            log.warning("%s failed: %s", method, e)
            reply(rid, {"content": [{"type": "text", "text": f"没有做成：{e}"}], "isError": True}) if method == "tools/call" else reply(rid, error=str(e))

    try:
        for raw in stdin:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict) or msg.get("id") is None:
                continue  # not a request
            rid, method, params = msg["id"], msg.get("method", ""), msg.get("params") or {}
            if method == "initialize":
                reply(rid, {"protocolVersion": params.get("protocolVersion") or mcp_client.PROTOCOL, "capabilities": {"tools": {}},
                            "serverInfo": {"name": "desktop-ok-use", "version": "2.0.0"}, "instructions": SERVER_INSTRUCTIONS})
            elif method == "ping":
                reply(rid)
            elif method in ("tools/list", "tools/call"):
                threading.Thread(target=work, args=(rid, method, params), daemon=True).start()
            else:
                reply(rid, error=f"Method not found: {method}", code=-32601)
    finally:
        bridge.close()


if __name__ == "__main__":
    for _stream in (sys.stdin, sys.stdout):
        _stream.reconfigure(encoding="utf-8", errors="replace")
    run_stdio_proxy()
