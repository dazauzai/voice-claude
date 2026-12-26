"""Nobody answers: where does the way there end? The computer has no network, a proxy is switched on whose program does not run,
the network wants a login first, or it is only the vendor. It looks and tells, one sentence with what to do. Nothing is
changed, and nothing but handshakes goes out: no key, not a word of yours."""
from __future__ import annotations

import base64
import ctypes
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
import urllib.request
from typing import Callable, NamedTuple
from urllib.parse import unquote, urlsplit

from . import testing
from .mcp_links import loopback

log = logging.getLogger("voiceclaude.network")

FIRST_S = 4.0  # so long before a conversation starts, until it is looked at more closely
STEP_S = 8.0  # for one step of it: the connection, the proxy's answer, the encryption
LOOK_S = 9.0  # for all of it, everybody asked at the same time
KNOWN = ("www.baidu.com", "cn.bing.com")  # they answer in China and elsewhere; web_search.py asks them too
HOME = ("api.deepseek.com", "api.moonshot.cn")
ABROAD = ("api.openai.com", "chatgpt.com", "api.anthropic.com", "api.moonshot.ai")  # out of reach from China without a proxy
NO_NETWORK, INTERNET, LOGIN = 1, 3, 4  # of what Windows itself says (level)
STILL = "试了几次，还是连不上。"  # ends an answer in which it has just been said what is in the way
AGAIN_S, LOOKED_S = 45.0, 600.0  # who asks again that soon (a task that waits asks every half minute) is told the same, for so long
_shut: dict[tuple, tuple[float, float, str]] = {}  # a way that was found shut: when it was asked for last, when it was looked at, the sentence


class Way(NamedTuple):
    """The proxy a request goes by; host "": it goes there directly."""
    host: str = ""
    port: int = 0
    variable: str = ""  # of the environment, which says so; "": Windows' own setting
    socks: bool = False
    secret: str = ""  # the name and password in its address, as they are sent

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}" if self.port else self.host

    def __repr__(self) -> str:  # it goes into the log: without the password
        return self.address or "straight"


class Stop(NamedTuple):
    """How far a handshake came. at "": it is through; else "proxy" (the proxy itself does not answer) or "there".
    how: refused, silent, name (no such address), gone (no way there), cut, or the proxy's answer ("502"); of the certificate: early
    (not valid yet), late (not any more), other (somebody else's), cert (from nobody this computer trusts)."""
    at: str = ""
    how: str = ""
    tun: bool = False  # its name leads to a made-up address: a proxy program in TUN mode has taken over the network


class Found(NamedTuple):
    to: Stop  # the address, by the way a request takes
    via: Way = Way()
    others: tuple[Stop, ...] = ()  # well-known sites, by the same way
    direct: Stop | None = None  # with a proxy: the address without it ...
    beside: tuple[Stop, ...] = ()  # ... and the well-known sites
    level: int = 0
    unused: Way = Way()  # Windows' proxy, where the program that asks does not go by it


def way(url: str, windows: bool = True) -> Way:
    """How urllib, and so every request of ours, gets there at this moment. windows=False: a program that goes by the
    environment only (Claude Code)."""
    u, env = urlsplit(url), urllib.request.getproxies_environment()
    if loopback(u.hostname or ""):  # (access.opener)
        return Way()
    said = env if env or not windows else urllib.request.getproxies()
    kind = u.scheme if windows or said.get(u.scheme) else "http"
    proxy = str(said.get(kind) or "")
    if not proxy or urllib.request.proxy_bypass(u.netloc):
        return Way()
    variable = f"{kind.upper()}_PROXY" if env else ""
    try:  # read as urllib reads it: a blank at the end and a # in the password are nothing to it
        scheme, user, password, place = urllib.request._parse_proxy(proxy)
    except ValueError:
        scheme, user, password, place = "", "", "", proxy
    place = unquote(place).strip()
    m = re.fullmatch(r"(\[.+\]|[^:]+)(?::(\d*))?", place)
    if not m or int(m[2] or 0) > 65535:  # no address at all: nobody will be there
        return Way(place.rsplit("@", 1)[-1], 0, variable)
    secret = "Basic " + base64.b64encode(f"{unquote(user)}:{unquote(password)}".encode()).decode() if user and password else ""
    return Way(m[1].strip("[]"), int(m[2] or (443 if u.scheme == "https" else 80)), variable, str(scheme).startswith("socks"), secret)


def level() -> int:
    """What Windows says about the network: 1 there is none, 2 only the local one, 3 the internet, 4 a login page first (a
    hotel, a campus), 0 not known (before Windows 10 2004)."""
    try:
        said = (ctypes.c_int * 4)()  # NL_NETWORK_CONNECTIVITY_HINT: this first, then what it costs
        return said[0] if ctypes.WinDLL("iphlpapi").GetNetworkConnectivityHint(ctypes.byref(said)) == 0 and 0 < said[0] <= LOGIN else 0
    except (AttributeError, OSError):
        return 0


def _connect(there: list[tuple]) -> socket.socket:
    """To the first of these addresses that answers, all asked at the same time: one that leads nowhere (half an IPv6) holds up nothing."""
    def one(address):
        try:
            return socket.create_connection(address, timeout=STEP_S)
        except OSError as e:
            return e
    is_open = lambda s: isinstance(s, socket.socket)
    got = _at_once({a: lambda a=a: one(a) for a in there}, STEP_S, lambda got: any(map(is_open, got.values())))
    first, *late = sorted(got.values(), key=lambda s: (not is_open(s), not isinstance(s, ConnectionRefusedError))) or [TimeoutError()]
    for s in filter(is_open, late):
        s.close()
    if is_open(first):
        return first
    raise first


def _tunnel(sock: socket.socket, host: str, port: int, secret: str) -> str:
    """The proxy is asked to connect: the number it answers with, "" when it hangs up or says something else."""
    more = f"Proxy-Authorization: {secret}\r\n" if secret else ""
    sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{more}\r\n".encode("ascii"))
    head = b""
    while b"\r\n\r\n" not in head and len(head) < 65_536 and (some := sock.recv(4096)):
        head += some
    m = re.match(rb"HTTP/\d\.\d (\d{3})", head)
    return m[1].decode() if m else ""


def shake(host: str, port: int = 443, tls: bool = True, via: Way = Way()) -> Stop:
    """As far as a request gets before it says anything."""
    first = (via.host, via.port) if via.host else (host, port)
    if testing.under_test_runner() and not loopback(first[0]):
        raise RuntimeError(testing.REFUSAL)
    at, how, tun = "proxy" if via.host else "there", "gone", False
    try:
        there = list(dict.fromkeys(a[4][:2] for a in socket.getaddrinfo(*first, type=socket.SOCK_STREAM)))
        tun = not via.host and any(a[0].startswith(("198.18.", "198.19.")) for a in there)  # (kept free for tests: no site has one)
        with socket.create_connection(there[0], timeout=STEP_S) if len(there) == 1 else _connect(there) as sock:
            at, how = "there", "cut"
            if via.host and tls and (said := _tunnel(sock, host, port, via.secret)) != "200":
                return Stop(at, said or how)
            if tls:
                ssl.create_default_context().wrap_socket(sock, server_hostname=host).close()
        return Stop()
    except ssl.SSLCertVerificationError as e:
        how = {9: "early", 10: "late", 62: "other"}.get(e.verify_code, "cert")
    except socket.gaierror:
        how = "name"
    except ConnectionRefusedError:
        how = "refused"
    except TimeoutError:
        how = "silent"
    except (OSError, ValueError):  # (ValueError: a host that cannot be written as one)
        pass
    return Stop(at, how, tun)


def _at_once(jobs: dict, limit: float, enough: Callable[[dict], bool] = bool, stop: threading.Event | None = None) -> dict:
    """Each in a thread of its own: looking up a name cannot be told to hurry. What is not there in time is missing."""
    got: dict = {}
    news = threading.Condition()

    def run(key, job) -> None:
        try:
            r = job()
        except Exception as e:
            log.debug("%s: %s", key, e)
            r = None
        with news:
            got[key] = r
            news.notify()
    for key, job in jobs.items():
        threading.Thread(target=run, args=(key, job), daemon=True, name="network-look").start()
    until = time.monotonic() + limit
    with news:
        while len(got) < len(jobs) and not enough(got) and not (stop and stop.is_set()) and (left := until - time.monotonic()) > 0:
            news.wait(min(left, 0.2))
        return {k: r for k, r in got.items() if r is not None}


def _parts(url: str) -> tuple[str, int, bool]:
    try:
        u = urlsplit(url)
        return (u.hostname or "").lower(), u.port or (443 if u.scheme == "https" else 80), u.scheme == "https"
    except ValueError:
        return "", 0, False


def _nearby(host: str) -> bool:
    """An address in the user's own network."""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def look(url: str, windows: bool = True, stop: threading.Event | None = None) -> Found:
    """The address, and beside it what tells whose fault it is. Up to LOOK_S; over at once when the address answers."""
    host, port, tls = _parts(url)
    if not host:
        return Found(Stop("there", "name"))
    via, now = way(url, windows), level()
    if testing.under_test_runner() and not loopback(host):
        raise RuntimeError(testing.REFUSAL)
    jobs: dict = {("to", host): lambda: shake(host, port, tls, via), **{("others", k): lambda k=k: shake(k, via=via) for k in KNOWN}}
    if via.host:
        jobs |= {("direct", host): lambda: shake(host, port, tls), **{("beside", k): lambda k=k: shake(k) for k in KNOWN}}

    def enough(got: dict) -> bool:
        to = got.get(("to", host))
        return to is not None and (not to.at or to.at == "proxy" and now != NO_NETWORK)
    got = _at_once(jobs, LOOK_S, enough, stop)
    others, beside = (tuple(s for (what, _), s in got.items() if what == name) for name in ("others", "beside"))
    return Found(got.get(("to", host), Stop("there", "silent")), via, others, got.get(("direct", host)), beside, now,
                 way(url) if not windows and not via.host else Way())


def words(f: Found, url: str, vendor: str) -> str:
    """One sentence: what is in the way, and what to do. "" when nothing is."""
    (host, port, tls), via, how = _parts(url), f.via, f.to.how
    if not f.to.at:
        return ""
    if not host:
        return f"{vendor} 的地址不对（{url[:60]}）：config.toml 里的 base_url 要以 http:// 或者 https:// 开头。"
    if loopback(host):
        return f"{host}:{port} 上没有程序在运行：先把它打开。" if how == "refused" or not tls else \
            f"{host}:{port} 的加密连接通不过：config.toml 里的 base_url 换成 http:// 开头试试。"
    others, beside = any(not s.at for s in f.others), any(not s.at for s in f.beside)
    straight = f.direct is not None and not f.direct.at
    without = beside or straight  # it goes further without the proxy
    tun = f.to.tun or f.direct is not None and f.direct.tun
    today, alike = time.strftime("%Y-%m-%d"), any(s.how == how for s in (*f.others, *f.beside))  # not only the vendor's
    if how == "early" or how == "late" and alike:  # (nobody uses a certificate before its time)
        return f"电脑的日期不对（现在是 {today}），加密连接通不过：改对了再说。"
    if how == "cert" and alike and f.level in (NO_NETWORK, INTERNET):  # everybody's is from the same hand
        return f"有软件在中间检查加密连接（杀毒软件、抓包工具或者公司的网络），它的证书 voice-claude 不认：让它放过 {host}。"
    if f.level == NO_NETWORK and not others and not without:
        return "电脑没有联网：看看 Wi-Fi 或者网线。"
    if _nearby(host) and not via.host:
        return f"{host}:{port} 没有回应：看看那台电脑开着没有，上面的程序在不在运行。"
    off = f"去掉环境变量 {via.variable}，再重开 voice-claude" if via.variable else "到 Windows 设置 → 网络和 Internet → 代理，关掉「使用代理服务器」"
    or_off = f"，或者{off}" if straight or host not in ABROAD else ""  # (without one it is out of reach from China)
    if f.to.at == "proxy":
        if not loopback(via.host):
            return f"代理 {via.address} 没有回应：看看它开着没有、这个网络能不能用它{or_off}。"
        if how == "refused":
            return f"代理开着，可是代理软件没开（{via.address} 上没有程序）：打开代理软件{or_off}。"
        return f"代理软件没有回应（{via.address}）：重开代理软件{or_off}。"
    if how == "407":
        return f"代理 {via.address} 要用户名和密码：写进环境变量 HTTPS_PROXY（http://用户名:密码@{via.address}），再重开 voice-claude。"
    if via.socks and not others:
        return f"代理是 SOCKS 的（{via.address}），voice-claude 用不了：在代理软件里换成 HTTP 代理（混合端口也行）。"
    if others and straight:
        return f"走代理连不上 {vendor}，不走代理连得上：在代理软件里让 {host} 直连，或者{off}。"
    if how == "403":
        return f"代理 {via.address} 不让连 {vendor}（403）：请管代理的人放行，或者{off if without else '换个网络'}。"
    if others:
        if how == "late":
            return f"{vendor} 的证书过期了：看看电脑的日期对不对（现在是 {today}），对的话是它那边的问题，过一会儿再说。"
        if how in ("cert", "other"):
            return f"连到的不像是真的 {vendor}（证书不对）：换个网络再试；开着杀毒软件、抓包工具的话，让它放过 {host}。"
        return _only(f, host, vendor, tun)
    if without:
        return f"代理软件开着，可是它连不上网：换个节点{or_off}。"
    if tun:
        return "代理软件（TUN 模式）没有回应：换个节点，或者重开代理软件。" if how == "silent" else \
            "代理软件（TUN 模式）开着，可是它连不上网：换个节点，或者退出代理软件。"
    if f.level == LOGIN or how in ("cert", "other"):  # (the login page answers in its place)
        return "这个网络要先登录：打开浏览器，登录好再说。"
    if not f.level:
        return "电脑上不了网：看看 Wi-Fi、网线或者路由器。"
    if how == "name" and f.level == INTERNET and f.others and all(s.how == "name" for s in f.others):
        return "连着网络，可是查不到网址（DNS 不通）：用代理软件的话先重开它，再不行就把 DNS 改成自动获取。"
    return "连着网络，可是上不了网：看看路由器，或者换个网络。"


def _only(f: Found, host: str, vendor: str, tun: bool) -> str:
    if tun and host in HOME:  # its rules may send it by a node that is dead
        return f"网是通的，只有 {vendor} 连不上：在代理软件里让 {host} 直连，或者换个节点；还不行就是它那边的问题，过一会儿再说。"
    if f.unused.host and not tun:
        return f"网是通的，只有 {vendor} 连不上。Claude Code 不看 Windows 的代理：设好环境变量 HTTPS_PROXY（http://{f.unused.address}），再重开 voice-claude。"
    if host in HOME:
        return f"网是通的，只有 {vendor} 连不上：多半是它那边的问题，过一会儿再说；一直这样就换个网络试试。"
    if host in ABROAD:
        return f"网是通的，代理也开着，就是连不上 {vendor}：在代理软件里换个节点再试。" if f.via.host or tun else \
            f"网是通的，只有 {vendor} 连不上：在国内要走代理才连得上，或者换一家（设置 → AI 服务商）。"
    if f.to.how == "name":
        return f"没有 {host} 这个地址：看看 config.toml 里的 base_url 填对没有。"
    return f"网是通的，只有 {host} 连不上：看看 config.toml 里的 base_url 填对没有，或者过一会儿再说。"


def look_anew() -> None:
    """The user asks: what a task that waits has been told minutes ago is not the answer."""
    _shut.clear()


def check(url: str, vendor: str, windows: bool = True) -> tuple[bool, str]:
    """Does a request get through there? Else what is in the way. Looked at a second time before it is a no: a slow
    network is none. As long as it ends the same way, the well-known sites are not asked every half minute, all night."""
    host, port, tls = _parts(url)
    if not host:
        return False, words(Found(Stop("there", "name")), url, vendor)
    via = way(url, windows)
    to = _at_once({"to": lambda: shake(host, port, tls, via)}, FIRST_S).get("to")
    if to and not to.at:
        return True, ""
    state, now = (url, vendor, via, (said := level()), to), time.monotonic()
    asked, looked, why = _shut.get(state, (0.0, 0.0, ""))
    if not why or now - asked > AGAIN_S or now - looked > LOOKED_S:
        plain = to and to.at == "proxy" and said != NO_NETWORK and host not in ABROAD  # (for those: do they need a proxy at all?)
        f = Found(to, via, level=said) if plain else look(url, windows)
        log.warning("%s cannot be reached: %s", host, f)
        looked, why = now, words(f, url, vendor)
    if why:
        _shut[state] = time.monotonic(), looked, why
    return not why, why


class Lost:
    """One turn of a program that goes on trying by itself (Claude Code, Codex): the user is told once what is in the way. It is
    looked at beside the turn. After the first failure only when something is in the way: it may have been a hiccup.
    say: takes line.py's api_error."""

    def __init__(self, say: Callable[[dict], None] = lambda event: None):
        self.say, self.times, self.told, self.lock = say, 0, "", threading.Lock()
        self.over = threading.Event()  # the turn has been stopped, or its program is gone

    def _event(self, text: str, **more) -> dict:
        return {"status": 0, "kind": "", "text": text, "final": False, **more}

    def again(self, url: str, vendor: str, windows: bool = True) -> None:
        self.times += 1
        if self.times <= 2 and not self.told:
            threading.Thread(target=self._look, args=(url, vendor, windows, self.times == 1), daemon=True, name="network-lost").start()

    def _look(self, url: str, vendor: str, windows: bool, first: bool) -> None:
        try:
            why = words(look(url, windows, self.over), url, vendor)
        except Exception as e:
            log.warning("could not look at the network: %s", e)
            why = ""
        with self.lock:
            if self.over.is_set() or self.told or first and not why:
                return
            self.told = f"{why}正在重试。" if why else f"连不上 {vendor}，正在重试。"
        self.say(self._event(self.told))

    def ends(self, url: str, vendor: str, raw: str, windows: bool = True) -> bool:
        """It has given up: that is told, unless the turn is stopped in the meantime."""
        why = explain(url, vendor, raw, windows, self.over)
        with self.lock:
            if self.over.is_set():
                return False
            self.over.set()  # (whoever still looks beside it comes too late)
        self.say(self._event(STILL if self.told == f"{why}正在重试。" else why, why=why, final=True))
        return True


def explain(url: str, vendor: str, raw: str, windows: bool = True, stop: threading.Event | None = None, retrying: bool = False) -> str:
    """For a request that got no answer (raw: how it failed), or is about to be sent again: what is in the way now."""
    said, answers = "", False
    try:
        f = look(url, windows, stop)
        if not (stop and stop.is_set()):  # (then it was not looked at to the end)
            log.info("no answer from %s (%s): %s", _parts(url)[0], raw[:200], f)
            said, answers = words(f, url, vendor), not f.to.at
    except Exception as e:  # what is told about a failure must not fail itself
        log.warning("could not look at the network: %s", e)
    if retrying:
        return f"{said}正在重试。" if said else f"连不上 {vendor}，正在重试。"
    if answers:
        slow = re.search("(read operation|request) timed out|idle timeout", raw.lower())  # (any other: it was not there yet)
        return f"{vendor} 半天没有回答：过一会儿再说。" if slow else f"和 {vendor} 的连接断了，现在又连得上：再说一遍。"
    return said or f"连不上 {vendor}：{raw[:80].rstrip('。 ')}。"
