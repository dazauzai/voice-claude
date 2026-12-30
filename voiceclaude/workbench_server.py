"""What the workbench's page talks to: a loopback-only HTTP server with a token of its own, JSON requests, and one
stream of server-sent events. No conversation logic here: every request goes to a method of the controller
(workbench.py)."""
from __future__ import annotations

import json
import logging
import queue
import secrets
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("voiceclaude.workbench")

UI_DIR = Path(__file__).resolve().parent / "workbench_ui"
ASSETS = {"/app.css": "text/css; charset=utf-8", "/app.js": "text/javascript; charset=utf-8"}
MAX_BODY = 4 * 1024 * 1024
PING_SECONDS = 15.0
# The page shows text written by models and by web pages. Only its own script runs, and it can only talk to this server
# (unsafe-eval: pywebview's own bridge evaluates its calls).
CSP = ("default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class EventBus:
    """Every event to every open page, numbered. A page that has fallen far behind is told to load the state again
    instead of silently missing part of an answer."""

    MAX_WAITING = 5000

    def __init__(self):
        self.lock = threading.RLock()
        self.seq = 0
        self._subs: list[queue.Queue] = []

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self._subs:
                self._subs.remove(q)

    @property
    def listeners(self) -> int:
        with self.lock:
            return len(self._subs)

    def publish(self, event: str, data: dict[str, Any] | None = None) -> None:
        with self.lock:
            self.seq += 1
            item = (event, {**(data or {}), "seq": self.seq})
            for q in self._subs:
                if q.qsize() >= self.MAX_WAITING:
                    try:
                        while True:
                            q.get_nowait()
                    except queue.Empty:
                        pass
                    q.put(("reload", {"seq": self.seq}))
                else:
                    q.put(item)


def make_http_server(ctrl) -> ThreadingHTTPServer:
    routes: dict[str, Callable[[dict], dict]] = ctrl.routes()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass  # the path of the first request carries the token

        def _authorized(self, qs: dict[str, list[str]]) -> bool:
            given = self.headers.get("X-VC-Token", "") or (qs.get("token") or [""])[0]
            return secrets.compare_digest(given.encode("utf-8", "replace"), ctrl.token.encode())

        def _send(self, body: bytes, kind: str, status: int = 200, headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: dict[str, Any], status: int = 200) -> None:
            self._send(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8", "replace"), "application/json; charset=utf-8", status)

        def _run(self, path: str, data: dict) -> None:
            fn = routes.get(path)
            if fn is None:
                self._json({"ok": False, "message": "没有这个请求"}, 404)
                return
            try:
                self._json(fn(data) or {"ok": True})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as e:
                log.exception("workbench request %s failed", path)
                self._json({"ok": False, "message": f"出错了：{e}"}, 500)

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(url.query)
            if url.path in ASSETS:  # no secrets in them
                self._send((UI_DIR / url.path[1:]).read_bytes(), ASSETS[url.path])
                return
            if not self._authorized(qs):
                if url.path in ("/", "/index.html"):
                    self._send(b"forbidden", "text/plain; charset=utf-8", HTTPStatus.FORBIDDEN)
                else:
                    self._json({"ok": False, "message": "没有权限"}, 403)
                return
            if url.path in ("/", "/index.html"):
                page = (UI_DIR / "index.html").read_text("utf-8").replace("__VC_TOKEN__", ctrl.token)
                self._send(page.encode("utf-8"), "text/html; charset=utf-8", headers={"Content-Security-Policy": CSP})
            elif url.path == "/api/events":
                self._events()
            elif url.path == "/api/image":
                body, kind, status, extra = ctrl.image_bytes({k: v[0] for k, v in qs.items() if k != "token"})
                self._send(body, kind, status, headers=extra)
            else:
                self._run("GET " + url.path, {k: v[0] for k, v in qs.items() if k != "token"})

        def _events(self) -> None:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = ctrl.bus.subscribe()
            try:
                self.wfile.write(b"event: hello\ndata: {}\n\n")  # subscribed: the page can ask for the state now
                self.wfile.flush()
                while not ctrl.closing:
                    try:
                        name, data = q.get(timeout=PING_SECONDS)
                        frames = [(name, data)]
                        while len(frames) < 200:  # a burst goes out in one write
                            try:
                                frames.append(q.get_nowait())
                            except queue.Empty:
                                break
                        self.wfile.write("".join(f"event: {n}\ndata: {json.dumps(d, ensure_ascii=False, default=str)}\n\n"
                                                 for n, d in frames).encode("utf-8", "replace"))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (OSError, ValueError):
                pass
            finally:
                ctrl.bus.unsubscribe(q)

        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                self.close_connection = True
                self._json({"ok": False, "message": "内容太长"}, 413)
                return
            raw = self.rfile.read(n) if n else b"{}"
            if not self._authorized(urllib.parse.parse_qs(url.query)):
                self._json({"ok": False, "message": "没有权限"}, 403)
                return
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(data, dict):
                    raise ValueError("not an object")
            except ValueError:
                self._json({"ok": False, "message": "请求不是 JSON"}, 400)
                return
            self._run("POST " + url.path, data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    return srv
