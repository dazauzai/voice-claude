"""The front end's only door to the background service. See docs/protocol.md."""
from __future__ import annotations

import json
import os
import logging
import queue
import socket
import threading
import time
from typing import Any, Callable

from . import daemon as daemonmod

log = logging.getLogger(__name__)

COMMAND_TIMEOUT = 15.0


class DaemonClient:
    def __init__(self, on_event: Callable[[str, dict], None]):
        self.on_event = on_event
        self.markdown = False  # the window draws Markdown and reads nothing out (answer_style)
        self.by_alarm = False  # opened for a 定时任务: it does not take the service from a window of yours
        self.sock: socket.socket | None = None
        self.wfile = None
        self.lock = threading.Lock()
        self.waiting: dict[int, dict] = {}
        self.next_id = 0
        self.active = ""
        self.connected = False
        self.closing = False
        self.said_bye = False  # the service's own 'bye' arrived: the reader must not add a second one
        self.info: dict = {}
        # Events are handed to on_event on their own thread, so a handler may call commands (answer, reply,
        # say ...) without deadlocking the socket reader.
        self.events: queue.Queue = queue.Queue()
        threading.Thread(target=self._dispatch, daemon=True, name="daemon-events").start()

    # ---------- connection ----------

    def connect(self, start_if_missing: bool = True, timeout: float = 60.0) -> dict:
        deadline = time.monotonic() + timeout
        info = daemonmod.read_info()
        spawned = False
        while True:
            if info is not None:
                try:
                    return self.connect_to(int(info["port"]), str(info["token"]))
                except (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError):
                    # The previous process can still own daemon.json while
                    # flushing its stores. Never replay a command or a refusal.
                    if not start_if_missing or time.monotonic() >= deadline:
                        raise
                    self.close()
            elif start_if_missing and not spawned:
                log.info("starting the background service")
                daemonmod.spawn_detached()
                spawned = True
            if not start_if_missing or time.monotonic() >= deadline:
                raise ConnectionError("后台服务起不来（看 ~/.voice-claude/daemon.log）")
            time.sleep(0.2)
            info = daemonmod.read_info()

    def connect_to(self, port: int, token: str) -> dict:
        sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.sock = sock
        self.wfile = sock.makefile("w", encoding="utf-8", errors="replace", newline="\n")
        rfile = sock.makefile("r", encoding="utf-8")
        self._send({"hello": token, "role": "frontend", "pid": os.getpid(), "markdown": self.markdown, "by_alarm": self.by_alarm})
        try:
            reply = json.loads(rfile.readline() or "{}")
        except (OSError, ValueError):
            self.close()
            raise
        if not reply.get("ok"):
            self.close()
            if reply.get("stopping"):
                raise ConnectionAbortedError("后台服务正在退出")
            raise ConnectionError(reply.get("message") or "后台服务拒绝了连接")
        sock.settimeout(None)  # bound only the handshake, never the event stream
        self.info = reply
        self.active = str(reply.get("active", ""))
        self.connected = True
        self.closing = False
        self.said_bye = False
        threading.Thread(target=self._reader, args=(rfile,), daemon=True, name="daemon-client").start()
        return reply

    def close(self) -> None:
        self.closing = True
        self.connected = False
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    # ---------- commands ----------

    def switch(self, line: str) -> dict:
        return self._call("switch", line=line)

    # The service's say waits for the line to take the words: a Codex line up to 90 s for its thread, a Claude Code
    # line up to 30 s for an interrupted turn. Giving up sooner would report "没发出去" while it still goes out.
    SAY_TIMEOUT = 120.0

    def say(self, line: str, text: str, turn: str = "", heard: str = "") -> dict:
        """turn: the id its turn gets; the reply has it (another one if that one could not be used). heard: what was
        recognized, where the text was spoken."""
        return self._call("say", timeout=self.SAY_TIMEOUT, line=line, text=text, turn=turn, heard=heard)

    def interrupt(self, line: str) -> dict:
        return self._call("interrupt", line=line)

    def plan(self, line: str, on: bool) -> dict:
        """先出方案 on or off, picked on the page."""
        return self._call("plan", line=line, on=on)

    def choose_depth(self, line: str, level: str) -> dict:
        """How deep it thinks in this conversation, picked on the page (depths.py)."""
        return self._call("depth", line=line, level=level)

    def stop_job(self, job: str) -> dict:
        """A background job, stopped on the page."""
        return self._call("stop_job", job=job)

    def words_wait(self, line: str, turn: str) -> dict:
        """Words wait here for the end of this turn ("" = none any more): the line may end it at its next step for them."""
        return self._call("words_wait", line=line, turn=turn)

    def usage(self) -> dict:
        """Tokens, money and quotas: ok, today / month / since_start ({provider: totals}), balances ({provider: latest}),
        limits ({provider: snapshot or None}), last_turn ({line: its latest usage event}); docs/protocol.md 5c."""
        return self._call("usage")

    def spoke(self, line: str, provider: str, chars: int, cny: float) -> dict:
        """The window read this much of a conversation aloud with a voice that costs money."""
        return self._call("spoke", line=line, provider=provider, chars=chars, cny=cny)

    TAKES = 86400.0  # a question may be up, and films that were put on another drive are copied back

    def rewind(self, line: str = "", turn: str | None = None, steps: int = 1) -> dict:
        """Back to just before a sentence: `turn` (from say's reply) and everything after it, or the last `steps`
        user turns. May ask out loud whether to put changed files back, so it can take a while: call it off the UI
        thread. Reply: ok, message (spoken), text (the first dropped sentence), files_restored."""
        return self._call("rewind", timeout=self.TAKES, line=line, turn=turn, steps=steps)

    def stop_all(self) -> dict:
        return self._call("stop_all")

    def answer(self, request: str, yes: bool, text: str = "", always: bool = False, picked: list[int] | None = None) -> dict:
        """always: 都允许, for the rest of the conversation. picked: which of the options, counted from 0."""
        return self._call("answer", request=request, yes=bool(yes), text=text, always=bool(always), picked=picked or [])

    def forget_allowed(self, what: str = "", line: str = "") -> dict:
        """Take back what was allowed for the rest of a conversation; "" = all of it, and the one in front."""
        return self._call("forget_allowed", line=line, what=what)

    def phrase(self, key: str) -> dict:
        return self._call("phrase", key=key)

    def persona_switch(self, name: str) -> dict:
        return self._call("persona_switch", name=name)

    def session_diffs(self, line: str = "", limit: int = 10) -> dict:
        return self._call("session_diffs", line=line, limit=limit)

    def rollback_diffs(self, line: str = "", turn_id: str = "", what: str = "") -> dict:
        return self._call("rollback_diffs", timeout=self.TAKES, line=line, turn_id=turn_id, what=what)

    def delivered(self, line: str, turn: str, n: int) -> dict:
        """Where the n-th file in the note of a turn is by now: path (docs/protocol.md)."""
        return self._call("delivered", line=line, turn=turn, n=n)

    def tasks(self) -> dict:
        """定时任务: ok, tasks, closed, startup (docs/protocol.md)."""
        return self._call("tasks")

    def task(self, task: str, do: str) -> dict:
        """do: on / off / now / delete, or seen (知道了); closed_on / closed_off, for all of them (task "")."""
        return self._call("task", task=task, do=do)

    def list_chats(self) -> dict:
        return self._call("list_chats")

    def create_chat(self, title: str = "", cwd: str = "", provider: str = "") -> dict:
        return self._call("create_chat", timeout=60.0, title=title, cwd=cwd, provider=provider)

    def select_chat(self, line: str, with_turns: bool = True) -> dict:
        return self._call("select_chat", timeout=60.0, line=line, with_turns=bool(with_turns))

    def rename_chat(self, line: str, title: str) -> dict:
        return self._call("rename_chat", line=line, title=title)

    def delete_chat(self, line: str, force: bool = False) -> dict:
        return self._call("delete_chat", timeout=30.0, line=line, force=force)

    def fork_chat(self, line: str, turn: str = "", title: str = "", activate: bool = True) -> dict:
        return self._call("fork_chat", timeout=30.0, line=line, turn=turn, title=title, activate=bool(activate))

    def compact_chat(self, line: str = "", focus: str = "") -> dict:
        return self._call("compact_chat", timeout=120.0, line=line, focus=focus)

    def set_auto_compact(self, line: str = "", on: bool = True) -> dict:
        return self._call("set_auto_compact", line=line, on=bool(on))

    def close_chat_line(self, line: str) -> dict:
        return self._call("close_chat_line", line=line)

    def background_summary(self) -> dict:
        return self._call("background_summary")

    def chat_history(self, line: str, earlier: bool = False) -> dict:
        return self._call("chat_history", line=line, earlier=earlier)

    def search_chats(self, words: str) -> dict:
        return self._call("search_chats", timeout=60.0, words=words)

    def export_chat(self, line: str, path: str = "") -> dict:
        return self._call("export_chat", timeout=60.0, line=line, path=path)

    def save_word(self, heard: str, means: str, was: str = "") -> dict:
        """What is recognized as heard is written as means from now on (words.py). was: what the row was for."""
        return self._call("save_word", heard=heard, means=means, was=was)

    def drop_word(self, heard: str, means: str = "", before: list | None = None) -> dict:
        """means, before: from the `word` event that said it is remembered; then the list is as it was before that."""
        return self._call("drop_word", heard=heard, means=means, before=before or [])

    def learn_words(self, heard: str, text: str, back: str = "") -> dict:
        """What was recognized as heard has been changed into this by the user, and sent again. back: what they were given to change.
        What it teaches comes as `word` events."""
        return self._call("learn_words", heard=heard, text=text, back=back)

    def fix_words(self, line: str, turn: str, text: str) -> dict:
        """改错字: a sentence of a conversation as the user has put it right. Reply: text; and `word` events."""
        return self._call("fix_words", line=line, turn=turn, text=text)

    def save_shortcut(self, name: str, text: str, was: str = "") -> dict:
        """was: the name it has had until now, "" for a new one."""
        return self._call("save_shortcut", name=name, text=text, was=was)

    def drop_shortcut(self, name: str) -> dict:
        return self._call("drop_shortcut", name=name)

    def board_of(self, line: str) -> dict:
        return self._call("board_of", line=line)

    def status(self) -> dict:
        return self._call("status")

    # ---------- access (how the daemon reaches Claude); used by the front end's AI 服务商 page ----------

    def access_status(self) -> dict:
        return self._call("access_status")

    def set_api_key(self, key: str) -> dict:
        return self._call("set_api_key", key=key)

    def clear_api_key(self) -> dict:
        return self._call("clear_api_key")

    def test_access(self) -> dict:
        """Starts a real claude process once (5-20 s); the daemon answers within its own 90 s limit, so call it off
        the UI thread."""
        return self._call("test_access", timeout=120.0)

    # ---------- providers (Claude / DeepSeek / Kimi / GPT): the AI 服务商 page, see protocol.md 7b ----------

    def list_providers(self, force: bool = False) -> dict:
        return self._call("list_providers", force=bool(force)) if force else self._call("list_providers")

    def set_provider_key(self, provider: str, key: str, switch: bool = False) -> dict:
        """switch=True: save and make it the default right away (the page's "save and use")."""
        return self._call("set_provider_key", provider=provider, key=key, switch=bool(switch))

    def clear_provider_key(self, provider: str) -> dict:
        return self._call("clear_provider_key", provider=provider)

    def test_provider(self, provider: str) -> dict:
        """Starts a real claude process (and, for openai, the translation gateway) once: 5-40 s, off the UI thread."""
        return self._call("test_provider", provider=provider, timeout=240.0)  # gateway start + a real turn

    def switch_provider(self, provider: str, line: str = "", model: str = "") -> dict:
        """line="" = the default (new lines; open lines follow after their turns); a line id = that line only."""
        return self._call("switch_provider", provider=provider, line=line, model=model)

    def choose_model(self, line: str, model: str) -> dict:
        return self._call("choose_model", line=line, model=model)

    def set_bypass(self, line: str, on: bool) -> dict:
        return self._call("set_bypass", line=line, on=on)

    def set_permission(self, name: str, value: str) -> dict:
        """Picked by the user on a settings page: changed without asking again."""
        return self._call("set_permission", name=name, value=value)

    def set_search_provider(self, provider: str) -> dict:
        return self._call("set_search_provider", provider=provider)

    def answer_style(self, markdown: bool) -> dict:
        """Answers written to be read on the page (Markdown), or to be listened to."""
        self.markdown = bool(markdown)
        return self._call("answer_style", markdown=self.markdown)

    def remember(self, text: str, instead_of: str = "") -> dict:
        """One more thing about the user, or one changed."""
        return self._call("remember", text=text, instead_of=instead_of)

    def forget(self, what: str) -> dict:
        return self._call("forget", what=what)

    def set_memory(self, on: bool) -> dict:
        return self._call("set_memory", on=bool(on))

    def service_settings(self) -> dict:
        """The permission table, 通透模式, the search engine and what is remembered, as the service has them."""
        return self._call("service_settings")

    def login_provider(self, provider: str, mode: str = "browser") -> dict:
        """Run the vendor's own login (claude auth login / codex login). mode "device" returns a code and url to
        show and read out; "browser" opens the browser. Off the UI thread (up to ~20 s)."""
        return self._call("login_provider", provider=provider, mode=mode, timeout=60.0)

    def logout_provider(self, provider: str) -> dict:
        return self._call("logout_provider", provider=provider, timeout=60.0)

    def reply(self, request: str, result: dict) -> None:
        self._send({"cmd": "reply", "request": request, "result": result})

    def shutdown(self, jobs: str = "ask", lines_confirmed: bool = False) -> dict:
        """jobs: "ask" = the service asks out loud about running background jobs (an 'ask' event follows);
        "stop" = stop them and exit; "keep" = leave them running and exit. The window asks with its own dialog.
        lines_confirmed: the window already asked about lines that are mid-turn; otherwise the service asks."""
        return self._call("shutdown", jobs=jobs, lines_confirmed=lines_confirmed)

    # ---------- plumbing ----------

    def _send(self, obj: dict) -> None:
        if self.wfile is None:
            raise ConnectionError("没有连上后台服务")
        with self.lock:
            try:
                self.wfile.write(json.dumps(obj, ensure_ascii=False) + "\n")
                self.wfile.flush()
            except (OSError, ValueError) as e:
                self.connected = False
                raise ConnectionError("后台服务的连接断了") from e

    def _call(self, cmd: str, timeout: float = COMMAND_TIMEOUT, **kw: Any) -> dict:
        if not self.connected:
            raise ConnectionError("没有连上后台服务")
        with self.lock:
            self.next_id += 1
            cid = self.next_id
            slot = {"event": threading.Event(), "result": None}
            self.waiting[cid] = slot
        try:
            self._send({"id": cid, "cmd": cmd, **kw})
            if not slot["event"].wait(timeout):
                raise TimeoutError(f"后台服务 {timeout:.0f} 秒没有回应（{cmd}）")
        finally:
            with self.lock:
                self.waiting.pop(cid, None)
        if slot["result"] is None:
            raise ConnectionError("后台服务的连接断了")
        return slot["result"]

    def _dispatch(self) -> None:
        while True:
            kind, data = self.events.get()
            try:
                self.on_event(kind, data)
            except Exception:
                log.exception("event handler failed: %s", kind)

    def _reader(self, rfile) -> None:
        try:
            for line in rfile:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "event" in d:
                    kind = d.pop("event")
                    if kind == "line" and d.get("active"):
                        self.active = str(d.get("line", ""))
                    if kind == "bye":
                        self.said_bye = True
                    self.events.put((kind, d))
                    continue
                cid = d.pop("id", None)
                with self.lock:
                    slot = self.waiting.get(cid)
                if slot:
                    slot["result"] = d
                    slot["event"].set()
        except (OSError, ValueError):
            pass
        finally:
            was = self.connected
            self.connected = False
            with self.lock:
                for slot in self.waiting.values():
                    slot["event"].set()
            if was and not self.closing and not self.said_bye:  # one bye only: the service's own, when it said one
                self.events.put(("bye", {"reason": "后台服务的连接断了"}))
