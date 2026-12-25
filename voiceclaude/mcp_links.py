"""The ways to an MCP server that is not ours (own_tools.py): a program on this computer, an address that speaks Streamable HTTP,
and one that speaks the older HTTP+SSE. Standard library only. Unlike our own servers these fail for reasons the user can do
something about, so every one of them can be told: Lost has a code of ours or the HTTP status and the server's words, `last_words` is
what a program has written before it went."""
from __future__ import annotations

import collections
import email.utils
import http.client
import json
import logging
import os
import queue
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterator

from . import win_job
from .mcp_client import CREATE_NO_WINDOW, GONE, SILENT, Lost, McpClient, McpError, Stopped

log = logging.getLogger(__name__)

SPOKEN = "2025-06-18"  # what we ask for; the server names the version it takes
ANSWER_S = 60.0  # to say hello and to list its tools
CALL_S = 600.0  # for one tool, without a sign of life
CONNECT_S = 15.0  # until somebody answers at an address
MOST = 64 * 1024 * 1024  # bytes of one message
WEB_PAGE, MOVED, LOGIN, EXPIRED, NOT_THERE, TOO_BIG = -1, -2, -3, -4, -7, -8  # codes of our own beside those of HTTP, for what is wrong without a status (GONE, SILENT: mcp_client.py)
TOO_NEW = -32022  # the server's: it speaks none of the versions we do


def perhaps_done(e: McpError) -> bool:
    """What was asked for may have been done, although nothing came back: it must not simply be asked for again."""
    return e.asked and (e.code in (0, GONE, SILENT, TOO_BIG) or e.code >= 500)


class Link(McpClient):
    """One such server, used by every conversation at once. connect() raises what start() of the others only logs."""
    protocol = SPOKEN

    def __init__(self, name: str):
        super().__init__([], None, name)
        self.used = time.monotonic()
        self.about = ""  # what it says of itself when it is greeted

    def _open(self, seconds: float, stop: threading.Event | None) -> None:
        raise NotImplementedError

    def _hello(self, timeout: float, stop: threading.Event | None = None) -> dict[str, Any]:
        said = super()._hello(timeout, stop)
        self.about = " ".join(str(said.get("instructions") or "").split())[:1500]
        return said

    def connect(self, seconds: float = ANSWER_S, stop: threading.Event | None = None) -> None:
        until = time.monotonic() + seconds
        while not self._start_lock.acquire(timeout=0.1):  # another conversation is opening it
            if stop is not None and stop.is_set():
                raise Stopped("已停止")
            if time.monotonic() > until:
                raise Lost(f"{self.name} 没有回应", SILENT)
        try:
            if self.alive:
                return
            if self._closed:
                raise Lost(f"{self.name} 已关闭", GONE)
            self._tools = None
            try:
                self._open(max(1.0, until - time.monotonic()), stop)
                if self._closed:
                    raise Lost(f"{self.name} 已关闭", GONE)
            except BaseException:
                self._end()
                raise
        finally:
            self._start_lock.release()

    def start(self) -> bool:
        try:
            self.connect()
            return True
        except McpError as e:
            log.info("%s: %s", self.name, e)
            return False

    def _told(self, method: str, params: dict) -> None:
        super()._told(method, params)
        if method == "notifications/tools/list_changed":
            self._tools = None

    def tools(self, stop: threading.Event | None = None) -> list[dict[str, Any]]:
        """What it has now; asked for again after it said that this has changed."""
        self.connect(stop=stop)
        got = self._tools
        if got is None:
            got, cursor = [], None
            for _ in range(100):
                page = self._rpc("tools/list", {"cursor": cursor} if cursor else {}, timeout=ANSWER_S, stop=stop)
                got += [t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")]
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            self._tools = got
        return got

    def use(self, name: str, arguments: dict[str, Any], stop: threading.Event | None = None, seconds: float = CALL_S) -> dict[str, Any]:
        """The result as it came. A session that has run out is opened anew, once: nothing was done in it yet."""
        self.used = time.monotonic()
        for again in (True, False):
            self.connect(stop=stop)
            session = self._session()
            try:
                return self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=seconds, stop=stop, progress=True)
            except McpError as e:
                if not (again and e.code == EXPIRED):
                    e.asked = True
                    raise
                with self._start_lock:
                    if self._session() == session:  # (another call may have found out before us)
                        self._forget()
            finally:
                self.used = time.monotonic()
        raise Lost(f"{self.name} 没有回应")

    def _session(self) -> str:
        """What the server knows this connection by."""
        return ""

    def _forget(self) -> None:
        """It does not know it any more: the next one who needs it opens another."""
        self._end()

    @property
    def closed(self) -> bool:
        """By us, for good."""
        return self._closed

    def _let_go(self, why: McpError) -> None:
        """Whoever still waits for an answer hears that none will come."""
        for slot in list(self._pending.values()):
            if not slot["event"].is_set():
                slot["error"] = why
                slot["event"].set()


# ---------- a program ----------

class Program(Link):
    def __init__(self, name: str, how: Callable[[], tuple[list[str], dict[str, str], str]]):
        """how: its command line, the whole of its environment and the folder it runs in, looked up each time it is started."""
        super().__init__(name)
        self._how = how
        self._run: dict[str, Any] = {}  # of the one that is running: "out", what is still to be written to it; "job"; "reader"; "handed_on"
        self._said: collections.deque[str] = collections.deque(maxlen=60)
        self._saying: threading.Thread | None = None
        self.exit: int | None = None

    @property
    def alive(self) -> bool:
        """It is running; or it had started another one in its place and was gone before that greeted us."""
        proc = self.proc
        return proc is not None and (proc.poll() is None or bool(self._run.get("handed_on")))

    def _gone(self) -> bool:
        """It went, and something it has started still holds on to its output."""
        proc, run = self.proc, self._run
        if proc is None or proc.poll() is None or run.get("handed_on"):
            return False
        run.setdefault("since", time.monotonic())
        return time.monotonic() - run["since"] > (2 if "handed_on" in run else CONNECT_S * 4)  # before it has greeted us, another one may be starting in its place

    def _open(self, seconds: float, stop: threading.Event | None) -> None:
        argv, env, cwd = self._how()
        self._sweep(self._run)  # what is left of the last time
        self._said.clear()
        self.exit = None
        run: dict[str, Any] = {"out": queue.Queue()}
        try:
            proc = subprocess.Popen(argv, env=env, cwd=cwd or None, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace", bufsize=1, creationflags=CREATE_NO_WINDOW)
        except (OSError, ValueError) as e:
            raise Lost(f"启动不了：{getattr(e, 'strerror', None) or e}", GONE) from e
        run["job"] = win_job.bind(proc)
        run["reader"] = threading.Thread(target=self._read_all, args=(proc, run), daemon=True, name=f"{self.name}-out")
        self._run, self.proc = run, proc
        self._saying = threading.Thread(target=self._hear, args=(proc,), daemon=True, name=f"{self.name}-err")
        for t in (threading.Thread(target=self._write, args=(proc, run["out"]), daemon=True, name=f"{self.name}-in"), run["reader"], self._saying):
            t.start()
        self._hello(seconds, stop)
        run["handed_on"] = proc.poll() is not None

    def _send(self, msg: dict) -> None:
        if self.proc is None:
            raise Lost(f"{self.name} 退出了", GONE)
        self._run["out"].put(msg)

    @staticmethod
    def _write(proc: subprocess.Popen, out: queue.Queue) -> None:
        """In a thread of its own: one that is busy and reads nothing holds up neither who wants to stop it nor who ends it."""
        try:
            while (msg := out.get()) is not None:
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError):
            pass  # it is gone; who reads from it finds out
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass

    def _hear(self, proc: subprocess.Popen) -> None:
        for raw in proc.stderr.buffer:
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:  # Windows' own commands write as their window would
                line = raw.decode("oem" if os.name == "nt" else "latin-1", "replace")
            if line.strip():
                self._said.append(line.rstrip()[:2000])

    def last_words(self) -> list[str]:
        """What it has written beside its answers, the last lines."""
        if self._saying is not None:
            self._saying.join(1.0)
        return list(self._said)

    def _read_all(self, proc: subprocess.Popen, run: dict[str, Any]) -> None:
        went = super()._read(proc)
        self.exit = proc.poll()
        self._sweep(run, kill=not went)

    @staticmethod
    def _sweep(run: dict[str, Any], kill: bool = True) -> None:
        """What it has started goes with it. kill False: it went as it should, and nothing is tied to it any more: what is still there it has opened for the
        user, a table or a page in the browser."""
        win_job.end(run.pop("job", None), kill)
        if "out" in run:
            run["out"].put(None)

    def _end(self) -> None:
        proc, self.proc = self.proc, None
        self._let_go(Lost(f"{self.name} 已关闭", GONE))
        if proc is not None:
            run, until = self._run, time.monotonic() + 2
            run["out"].put(None)  # its input is closed: it may go by itself
            try:
                proc.wait(timeout=2)
                if run["reader"].is_alive():
                    run["reader"].join(max(0.3, until - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
            self._sweep(run)  # (when its output has ended, the reader has let go of the rest already)


# ---------- an address ----------

def loopback(host: str) -> bool:
    return host.lower() in ("localhost", "::1") or bool(re.fullmatch(r"127(?:\.\d{1,3}){3}", host))


def origin(url: str) -> tuple[str, str, int]:
    u = urllib.parse.urlsplit(url)
    return u.scheme.lower(), (u.hostname or "").lower(), u.port or (443 if u.scheme.lower() == "https" else 80)


def same_place(url: str, to: str) -> bool:
    """May what was meant for the one go to the other? The same server; or the same, now encrypted."""
    a, b = origin(url), origin(to)
    return a == b or a[1] == b[1] and (a[0], a[2], b[0], b[2]) == ("http", 80, "https", 443)


class _Within(urllib.request.HTTPRedirectHandler):
    """Follows a server to another address of its own (/mcp -> /mcp/), with everything that was sent; never to another server, which
    would get the key."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (code != 303 or req.get_method() == "GET") and same_place(req.full_url, newurl):
            return urllib.request.Request(newurl, data=req.data, headers=dict(req.header_items()), method=req.get_method())
        return None


def _kept(base, held: dict):
    class Connection(base):
        """Gives up soon when nobody answers, is patient once somebody did, and can be hung up on at any time."""

        def connect(self) -> None:
            patience, self.timeout = self.timeout, CONNECT_S
            super().connect()
            self.sock.settimeout(patience)
            try:  # who has gone without a word (this computer slept, the network changed) is noticed within a minute or two
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                self.sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 60_000, 5_000))
            except (AttributeError, OSError):
                pass
            held["sock"] = self.sock
            if held.get("over"):
                _hang_up(held)
    return Connection


def _hang_up(held: dict) -> None:
    held["over"] = True
    try:
        held["sock"].shutdown(socket.SHUT_RDWR)
    except (KeyError, OSError):
        pass  # not connected yet, or done


def _request(url: str, headers: dict[str, str], body: bytes | None, held: dict, patience: float):
    """The answer, still open. HTTPError for every status that is not a good one."""
    class Http(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(_kept(http.client.HTTPConnection, held), req)

    class Https(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_kept(http.client.HTTPSConnection, held), req, context=self._context)
    proxies = [urllib.request.ProxyHandler({})] if loopback(origin(url)[1]) else []  # the computer's own, looked up anew each time
    req = urllib.request.Request(url, data=body, headers=headers, method="GET" if body is None else "POST")
    return urllib.request.build_opener(_Within, Http, Https, *proxies).open(req, timeout=patience)


def _all_of(resp) -> str:
    raw = resp.read(MOST)
    if len(raw) >= MOST:
        raise Lost("给回来的东西太大", TOO_BIG)
    return raw.decode("utf-8", "replace")


def _events(resp) -> Iterator[tuple[str, str]]:
    """Server-sent events: (event, data)."""
    kind, data, size = "", [], 0
    while raw := resp.readline(MOST):
        size += len(raw)
        if size >= MOST:
            raise Lost("给回来的东西太大", TOO_BIG)
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield kind or "message", "\n".join(data)
            kind, data, size = "", [], 0
            continue
        what, _, value = line.partition(":")
        value = value[1:] if value[:1] == " " else value
        if what == "event":
            kind = value
        elif what == "data":
            data.append(value)
    if data:
        yield kind or "message", "\n".join(data)


def _messages(text: str) -> list[dict]:
    try:
        got = json.loads(text)
    except ValueError:
        return []
    return [m for m in (got if isinstance(got, list) else [got]) if isinstance(m, dict)]


def told_to_wait(headers) -> float:
    """The seconds a server wants to be left alone for: Retry-After is a number or a date. 0: it has not said."""
    said = str((headers or {}).get("Retry-After") or "").strip()
    try:
        return float(said) if said.isdecimal() else max(0.0, email.utils.parsedate_to_datetime(said).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def _refusal(e: urllib.error.HTTPError, expired: bool = False) -> McpError:
    """What the server says with a status that is not a good one. expired: it may be that it only does not know our session any more."""
    try:
        text = e.read(20_000).decode("utf-8", "replace")
    except Exception:
        text = ""
    said = ""
    for m in _messages(text)[:1]:
        inner = m.get("error") if m.get("error") is not None else m
        if isinstance(inner, dict) and inner.get("code") == TOO_NEW:
            return Lost(str(inner.get("message") or ""), TOO_NEW)
        said = str(inner.get("message") or inner.get("error_description") or inner.get("msg") or inner.get("detail") or "") if isinstance(inner, dict) else str(inner)
    if not said and "<" not in text:
        said = text
    said = " ".join(said.split())[:4000]  # (cut for good once the key is taken out of it)
    said = "" if said.lower().strip(".") == http.client.responses.get(e.code, "").lower() else said  # (Not Found: the number says it)
    if 300 <= e.code < 400:
        to = urllib.parse.urlsplit((e.headers or {}).get("Location") or "")
        return Lost(f"{to.scheme}://{to.netloc}" if to.netloc else "", MOVED)
    if e.code == 401 and "resource_metadata" in ((e.headers or {}).get("WWW-Authenticate") or "").lower():
        return Lost(said, LOGIN)
    if expired and (e.code == 404 or e.code == 400 and re.search(r"session|initiali[sz]ed", said, re.I)):  # (it was started anew, and many say 400 then)
        return Lost(said, EXPIRED)
    lost = Lost(said, e.code)
    lost.wait = told_to_wait(e.headers)
    return lost


def unreached(e: Exception) -> McpError:
    """No answer at all: in words, as far as they are known."""
    why = getattr(e, "reason", None) or e
    text = str(why)
    if isinstance(why, socket.gaierror) or "getaddrinfo" in text:
        return Lost("找不到这个网址，或者没有联网", NOT_THERE)
    if isinstance(why, ConnectionRefusedError) or "10061" in text:
        return Lost("对方没有在运行", NOT_THERE)
    if isinstance(why, TimeoutError) or "timed out" in text:
        return Lost("等了很久没有回应")
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
        return Lost("网站的证书不对", NOT_THERE)
    if "Tunnel connection failed" in text or "proxy" in text.lower():
        return Lost("代理没有让它过去", NOT_THERE)
    return Lost(f"连接断了（{' '.join(text.split())[:120] or type(why).__name__}）")


class Web(Link):
    """Streamable HTTP: every message is a request of its own, and its answer comes as JSON or as events."""

    def __init__(self, name: str, url: str, headers: dict[str, str]):
        super().__init__(name)
        self.url, self.headers = url, headers
        self._up = self._numbered = False  # _numbered: it gives each connection a session's number
        self._sid = self._version = ""
        self._calls: dict[int, dict] = {}  # the requests on their way, by the number of their message

    @property
    def alive(self) -> bool:
        return self._up

    def _open(self, seconds: float, stop: threading.Event | None) -> None:
        self._sid = self._version = ""
        self._hello(seconds, stop)
        self._up = True

    def _session(self) -> str:
        return self._sid

    def _forget(self) -> None:
        self._up = False  # what others wait for has connections of its own: they find out by themselves

    def _head(self) -> dict[str, str]:
        return {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "User-Agent": "voice-claude/2",
                **({"Mcp-Session-Id": self._sid} if self._sid else {}), **({"Mcp-Protocol-Version": self._version} if self._version else {}), **self.headers}

    def _send(self, msg: dict) -> None:
        if "method" in msg and "id" in msg:
            held: dict = {}
            self._calls[msg["id"]] = held
            threading.Thread(target=self._exchange, args=(msg, held), daemon=True, name=f"{self.name}-http").start()
        else:
            _first(msg, self._note, msg)

    def _note(self, msg: dict) -> None:
        """Nothing comes back for it."""
        try:
            _request(self.url, self._head(), _body(msg), {}, CONNECT_S).close()
        except urllib.error.HTTPError as e:
            e.close()
        except Exception as e:
            log.debug("%s: a note did not get there (%s)", self.name, e)

    def _exchange(self, msg: dict, held: dict) -> None:
        """One request and what comes for it, in its own thread: a stop never waits for the network."""
        rid, first = msg["id"], msg["method"] == "initialize"
        why: McpError
        try:
            with _request(self.url, self._head(), _body(msg), held, CALL_S) as resp:
                if first:
                    self._sid = resp.headers.get("Mcp-Session-Id") or ""
                    self._numbered = self._numbered or bool(self._sid)
                kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                came = ((m for _, data in _events(resp) for m in _messages(data)) if kind == "text/event-stream" else _messages(_all_of(resp)))
                for m in came:
                    mine = m.get("id") == rid and "method" not in m
                    if first and mine and isinstance(m.get("result"), dict):
                        self._version = str(m["result"].get("protocolVersion") or "")
                    self._take(m)
                    if mine:
                        return
            why = Lost("给的是网页", WEB_PAGE) if kind == "text/html" else Lost("没有回答就断了", GONE)
        except urllib.error.HTTPError as e:
            why = _refusal(e, expired=self._numbered and not first)
        except McpError as e:
            why = e
        except Exception as e:
            why = unreached(e)
        finally:
            self._calls.pop(rid, None)
        slot = self._pending.get(rid)
        if slot is not None and not slot["event"].is_set():
            slot["error"] = why
            slot["event"].set()

    def _cancel(self, rid: int) -> None:
        held = self._calls.pop(rid, None)
        if held is not None:
            _hang_up(held)
        if self._up:
            super()._cancel(rid)

    def _end(self) -> None:
        self._up = False
        for held in list(self._calls.values()):
            _hang_up(held)
        self._let_go(Lost(f"{self.name} 已关闭", GONE))


class Sse(Link):
    """The older way: one stream on which everything comes, and an address it names, to which everything is sent."""

    def __init__(self, name: str, url: str, headers: dict[str, str]):
        super().__init__(name)
        self.url, self.headers = url, headers
        self._to = ""
        self._stream: dict | None = None

    @property
    def alive(self) -> bool:
        return self._stream is not None and bool(self._to)

    def _open(self, seconds: float, stop: threading.Event | None) -> None:
        stream: dict = {}
        first: queue.Queue = queue.Queue()
        self._stream, self._to = stream, ""
        threading.Thread(target=self._listen, args=(stream, first), daemon=True, name=f"{self.name}-sse").start()
        until = time.monotonic() + min(seconds, 2 * CONNECT_S)
        while True:
            try:
                got = first.get(timeout=0.1)
                break
            except queue.Empty:
                if stop is not None and stop.is_set():
                    raise Stopped("已停止") from None
                if time.monotonic() > until:
                    raise Lost("等了很久没有回应") from None
        if isinstance(got, McpError):
            raise got
        to = urllib.parse.urljoin(self.url, got)
        if not same_place(self.url, to):
            raise Lost(urllib.parse.urlsplit(to).hostname or "", MOVED)
        self._to = to
        self._hello(seconds, stop)

    def _listen(self, stream: dict, first: queue.Queue) -> None:
        why, named = Lost("没有回答就断了", GONE), False
        try:
            head = {"Accept": "text/event-stream", "Cache-Control": "no-store", "User-Agent": "voice-claude/2", **self.headers}
            with _request(self.url, head, None, stream, 24 * 3600.0) as resp:  # it may be silent for hours
                kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if kind != "text/event-stream":
                    raise Lost("给的是网页", WEB_PAGE)
                for event, data in _events(resp):
                    if event == "endpoint" and not named:
                        named = True
                        first.put(data.strip())
                    elif event == "message":
                        for m in _messages(data):
                            self._take(m)
        except urllib.error.HTTPError as e:
            why = _refusal(e)
        except McpError as e:
            why = e
        except Exception as e:
            why = unreached(e)
        first.put(why)
        if self._stream is stream:
            self._stream, self._to = None, ""
            self._let_go(why)

    def _session(self) -> str:
        return self._to

    def _send(self, msg: dict) -> None:
        if not self._to:
            raise Lost("连接断了", GONE)
        _first(msg, self._post, msg, self._to)

    def _post(self, msg: dict, to: str) -> None:
        head = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "User-Agent": "voice-claude/2", **self.headers}
        why: McpError
        try:
            with _request(to, head, _body(msg), {}, ANSWER_S) as resp:
                if (resp.headers.get("Content-Type") or "").startswith("application/json"):  # some answer right here
                    for m in _messages(_all_of(resp)):
                        if m.get("jsonrpc"):
                            self._take(m)
            return
        except urllib.error.HTTPError as e:
            why = _refusal(e)
            if e.code in (400, 404, 410) and msg.get("method") != "initialize":  # it does not know this conversation any more
                why = Lost(str(why), EXPIRED)
        except McpError as e:
            why = e
        except Exception as e:
            why = unreached(e)
        slot = self._pending.get(msg.get("id")) if "method" in msg else None
        if slot is not None and not slot["event"].is_set():
            slot["error"] = why
            slot["event"].set()

    def _end(self) -> None:
        stream, self._stream, self._to = self._stream, None, ""
        if stream is not None:
            _hang_up(stream)
        self._let_go(Lost(f"{self.name} 已关闭", GONE))


def _first(msg: dict, send: Callable, *args: Any) -> None:
    """In a thread of its own: a stop never waits for the network. That we are ready is said before anything else is."""
    t = threading.Thread(target=send, args=args, daemon=True, name="mcp-post")
    t.start()
    if msg.get("method") == "notifications/initialized":
        t.join(5)


def _body(msg: dict) -> bytes:
    return json.dumps(msg, ensure_ascii=False).encode("utf-8", "replace")


def sound(url: str) -> str:
    """The address as it can be sent: what is not ASCII in it is written as %…"""
    return urllib.parse.quote(url.strip(), safe="%/:=&?~#+!$,;'@()*[]-._")


def looks_old(url: str) -> bool:
    return bool(re.search(r"/sse/?$", urllib.parse.urlsplit(url).path, re.I))


OTHER_WAY = {400, 404, 405, 406, 415, 422, 501, WEB_PAGE, GONE}  # what one says who only knows the other of the two


def reach(name: str, url: str, headers: dict[str, str], old: bool | None = None, seconds: float = ANSWER_S / 2,
          stop: threading.Event | None = None) -> tuple[Link, bool]:
    """(the open connection, is it the older kind). old: what is known of it; both are tried, the likelier one first."""
    first = looks_old(url) if old is None else old
    trouble: list[McpError] = []
    for kind in (first, not first):
        link = (Sse if kind else Web)(name, url, headers)
        try:
            link.connect(seconds, stop)
            return link, kind
        except McpError as e:
            link.close()
            trouble.append(e)
            if e.code not in OTHER_WAY or isinstance(e, Stopped):
                break
    raise max(trouble, key=lambda e: (e.code not in OTHER_WAY, e.code in (400, 422)))  # the one that says more
