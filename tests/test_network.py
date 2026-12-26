"""network.py: by which way a request goes, how far it comes, and the one sentence for each way it can end. Nothing here leaves
the computer: the vendors, the proxies and the well-known sites are little servers on 127.0.0.1, or only said to be there."""
from __future__ import annotations

import http.server
import itertools
import json
import socket
import ssl
import threading
import time
import unittest
import urllib.request
from unittest import mock

from voiceclaude import access, client, config, native_api, network
from voiceclaude.network import Found, Stop, Way
from voiceclaude.text import fixed_phrase

DEEPSEEK, GPT = "https://api.deepseek.com/v1/chat/completions", "https://api.openai.com/v1/responses"
CLASH, ENV = Way("127.0.0.1", 7890), Way("127.0.0.1", 7890, "HTTPS_PROXY")
OK, OFF, NO, CUT = Stop(), Stop("proxy", "refused"), Stop("there", "silent"), Stop("there", "cut")
KEY = "sk-0123456789abcdef0123456789"


class Door:
    """A port of this computer, and what happens there to whoever comes in."""

    def __init__(self, test: unittest.TestCase, does):
        self.sock, self.heard, self.does = socket.create_server(("127.0.0.1", 0)), [], does
        self.port = self.sock.getsockname()[1]
        test.addCleanup(self.sock.close)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                sock = self.sock.accept()[0]
            except OSError:
                return
            threading.Thread(target=self.one, args=(sock,), daemon=True).start()

    def one(self, sock):
        with sock:
            try:
                self.does(self, sock)
            except OSError:
                pass


def says(*lines):
    """Each time something is heard, the next of these is said; then it hangs up. None: it goes on listening in silence."""
    def does(door, sock):
        for line in lines:
            door.heard.append(sock.recv(4096))
            if line is None:
                door.heard.append(sock.recv(4096))
                return
            sock.sendall(line)
    return does


class Tls:
    """In place of the encryption: the name goes out, and what comes back says how it went."""

    def wrap_socket(self, sock, server_hostname):
        sock.sendall(b"hello " + server_hostname.encode())
        said = sock.recv(64)
        if said == b"":
            raise ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
        if said != b"ok":
            e = ssl.SSLCertVerificationError(1, "certificate verify failed")
            e.verify_code = int(said)
            raise e
        return sock


def closed_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


class WayTests(unittest.TestCase):
    def way(self, env=None, windows=None, url=DEEPSEEK, by_windows=True, bypass=False):
        with mock.patch("urllib.request.getproxies_environment", lambda: dict(env or {})), \
                mock.patch("urllib.request.getproxies", lambda: dict(env or windows or {})), \
                mock.patch("urllib.request.proxy_bypass", lambda host: bypass):
            return network.way(url, by_windows)

    def test_the_way_urllib_takes(self):
        clash = {"https": "http://127.0.0.1:7890", "http": "http://127.0.0.1:7890"}
        self.assertEqual(self.way(), Way())
        self.assertEqual(self.way(windows=clash), CLASH)
        self.assertEqual(self.way(env=clash), ENV)
        self.assertEqual(self.way(env=clash, bypass=True), Way())
        self.assertEqual(self.way(env={"no": "a.cn"}, windows=clash), Way())  # as urllib has it: a variable of either kind, and Windows is not asked
        self.assertEqual(self.way(windows={"https": "socks4://127.0.0.1:1080"}), Way("127.0.0.1", 1080, socks=True))
        self.assertEqual(self.way(windows={"https": "proxy.corp.cn"}), Way("proxy.corp.cn", 443))
        self.assertEqual(self.way(windows={"http": "http://127.0.0.1:7890"}), Way())  # one for http only
        self.assertEqual(self.way(windows={"https": "http://me@10.0.0.8:3128"}).secret, "")  # (a name alone is not sent)
        bad = self.way(windows={"https": "http://me:secret@127.0.0.1:78901"})
        self.assertEqual((bad, bad.address), (Way("127.0.0.1:78901", 0), "127.0.0.1:78901"))
        locked = self.way(env={"https": "http://me:p%40ss@10.0.0.8:3128"})
        self.assertEqual((locked, repr(Found(OK, locked)).count("bWU6")), (Way("10.0.0.8", 3128, "HTTPS_PROXY", secret="Basic bWU6cEBzcw=="), 0))  # not in the log
        self.assertEqual(self.way(windows={"https": "http://127.0.0.1:7890"}, url="http://127.0.0.1:3000/v1"), Way())
        # and read the way urllib reads it, also when it is written badly
        for said, want in (("http://127.0.0.1:7890 ", CLASH), ("127.0.0.1:7890", CLASH), ("http://127.0.0.1:7890/", CLASH), ("http://[::1]:7890", Way("::1", 7890)),
                           ("http://10.0.0.8:", Way("10.0.0.8", 443)), ("http://me:p#s/s?@10.0.0.8:3128", Way("10.0.0.8", 3128, secret="Basic bWU6cCNzL3M/"))):
            self.assertEqual(self.way(windows={"https": said}), want, said)
        for said in ("http:/127.0.0.1:7890", "http://127.0.0.1:x", "http://"):
            self.assertEqual(self.way(windows={"https": said}).port, 0, said)

    def test_a_program_on_this_computer_is_asked_directly(self):
        asked, web = [], http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
        self.addCleanup(web.server_close)
        proxy = {"http": f"http://127.0.0.1:{closed_port()}"}
        with mock.patch("urllib.request.getproxies", lambda: proxy), mock.patch("urllib.request.getproxies_environment", lambda: proxy), \
                mock.patch("urllib.request.proxy_bypass", lambda host: False), \
                mock.patch("http.client.HTTPConnection.connect", lambda self: asked.append((self.host, self.port)) or (_ for _ in ()).throw(OSError("x"))):
            for url in (f"http://127.0.0.1:{web.server_address[1]}/v1", "http://relay.example.cn/v1"):
                with self.assertRaises(OSError):
                    access.opener().open(url)
            self.assertEqual((network.way("http://127.0.0.1:3000/v1"), network.way("http://localhost:3000/v1")), (Way(), Way()))
        self.assertEqual(asked, [("127.0.0.1", web.server_address[1]), ("127.0.0.1", int(proxy["http"].rsplit(":", 1)[1]))])

    def test_claude_code_goes_by_the_environment_only(self):
        self.assertEqual(self.way(windows={"https": "http://127.0.0.1:7890"}, by_windows=False), Way())
        self.assertEqual(self.way(env={"https": "http://127.0.0.1:7890"}, by_windows=False), ENV)
        self.assertEqual(self.way(env={"http": "http://127.0.0.1:7890"}, by_windows=False), Way("127.0.0.1", 7890, "HTTP_PROXY"))

    def test_the_real_setting_can_be_read(self):
        self.assertIsInstance(network.way(DEEPSEEK), Way)
        self.assertIn(network.level(), range(5))
        with mock.patch("ctypes.WinDLL", side_effect=AttributeError, create=True):  # an older Windows
            self.assertEqual(network.level(), 0)


class ShakeTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(network.ssl, "create_default_context", Tls), mock.patch.object(network, "STEP_S", 0.4)):
            p.start()
            self.addCleanup(p.stop)

    def test_straight_there(self):
        for lines, how in (((b"ok",), OK), ((), CUT), ((None,), NO), ((b"10",), Stop("there", "late")), ((b"9",), Stop("there", "early")), ((b"62",), Stop("there", "other")),
                           ((b"19",), Stop("there", "cert"))):
            door = Door(self, says(*lines) if lines else lambda door, sock: sock.recv(64))
            self.assertEqual(network.shake("127.0.0.1", door.port), how, lines)
        self.assertEqual(network.shake("127.0.0.1", door.port, tls=False), OK)  # a relay on this computer has no encryption
        with mock.patch("socket.create_connection", side_effect=[ConnectionRefusedError(), TimeoutError(), socket.gaierror(), OSError(10051, "x"), UnicodeError()]):
            self.assertEqual([network.shake("127.0.0.1").how for _ in range(5)], ["refused", "silent", "name", "gone", "gone"])

    def test_through_a_proxy(self):
        def ends(*lines, secret=""):
            door = Door(self, says(*lines) if lines else lambda door, sock: door.heard.append(sock.recv(4096)))
            return network.shake("api.deepseek.com", via=Way("127.0.0.1", door.port, secret=secret)), door.heard
        through, heard = ends(b"HTTP/1.1 200 Connection established\r\nX: y\r\n\r\n", b"ok", secret="Basic abc")
        self.assertEqual((through, heard[1]), (OK, b"hello api.deepseek.com"))
        self.assertEqual(heard[0].split(b"\r\n")[0::2], [b"CONNECT api.deepseek.com:443 HTTP/1.1", b"Proxy-Authorization: Basic abc", b""])
        yes = b"HTTP/1.1 200 OK\r\n\r\n"
        for lines, how in (((b"HTTP/1.1 502 Bad Gateway\r\n\r\n",), "502"), ((b"HTTP/1.0 407 x\r\n\r\n",), "407"), ((), "cut"), ((yes,), "cut"),
                           ((None,), "silent"), ((yes, None), "silent"), ((b"\x05\xff",), "cut"), ((yes, b"20"), "cert")):
            self.assertEqual(ends(*lines)[0], Stop("there", how), lines)
        gone = Way("127.0.0.1", closed_port())
        with mock.patch.object(network, "STEP_S", 5):
            self.assertEqual(network.shake("api.deepseek.com", via=gone), OFF)
        with mock.patch("socket.create_connection", side_effect=[TimeoutError(), socket.gaierror()]):
            self.assertEqual([network.shake("api.deepseek.com", via=gone) for _ in range(2)], [Stop("proxy", "silent"), Stop("proxy", "name")])

    def test_a_name_with_several_addresses(self):
        door, never = Door(self, says(b"ok")), threading.Event()
        self.addCleanup(never.set)

        def connect(address, timeout):
            if address[0] == "10.0.0.9":
                (s := socket.socket()).connect(("127.0.0.1", door.port))
                return s
            if address[0] == "2001:db8::1":  # leads nowhere
                never.wait(20)
            raise {"10.0.0.1": ConnectionRefusedError(), "198.18.0.5": TimeoutError()}.get(address[0], OSError(10051, "x"))

        def shake(*there):
            info = [(0, 0, 0, "", (ip, 443, 0, 0) if ":" in ip else (ip, 443)) for ip in there]
            with mock.patch.object(network.testing, "under_test_runner", lambda: False), mock.patch.object(network, "level", lambda: 3), \
                    mock.patch("socket.getaddrinfo", lambda *a, **k: info), mock.patch("socket.create_connection", connect):
                t0 = time.monotonic()
                return network.shake("api.deepseek.com"), time.monotonic() - t0
        for there, how in ((("2001:db8::1", "10.0.0.9"), OK), (("10.0.0.1", "10.0.0.9"), OK), (("10.0.0.2", "10.0.0.1"), Stop("there", "refused")), (("2001:db8::1", "10.0.0.1"), Stop("there", "refused")),
                           (("10.0.0.2",), Stop("there", "gone")), (("198.18.0.5",), Stop("there", "silent", True))):
            got, took = shake(*there)
            self.assertEqual(got, how, there)
            self.assertLess(took, 0.9)

    def test_a_test_does_not_leave_the_computer(self):
        for call in (lambda: network.shake("www.baidu.com"), lambda: network.shake("127.0.0.1", via=Way("10.0.0.8", 1)), lambda: network.look(DEEPSEEK)):
            with self.assertRaises(RuntimeError):
                call()


class LookTests(unittest.TestCase):
    """Who is asked, and how long that takes."""

    def look(self, table, via=Way(), level=3, url=DEEPSEEK, windows=True, stop=None, unused=Way()):
        """table: (host, by the proxy?) -> its Stop, or None for one that never comes back."""
        self.asked, never = set(), threading.Event()
        self.addCleanup(never.set)

        def shake(host, port=443, tls=True, via=Way()):
            self.assertEqual((port, tls), (443, True))
            self.asked.add((host, bool(via.host)))
            r = table.get((host, bool(via.host)), table.get(host, NO))
            if r is None:
                never.wait(20)
            return r
        t0 = time.monotonic()
        with mock.patch.object(network, "shake", shake), mock.patch.object(network, "level", lambda: level), mock.patch.object(network, "LOOK_S", 1.5), \
                mock.patch.object(network.testing, "under_test_runner", lambda: False), \
                mock.patch.object(network, "way", lambda url, by_windows=True: via if by_windows == windows else unused):
            f = network.look(url, windows, stop)
        self.took = time.monotonic() - t0
        return f

    def test_the_address_and_what_is_beside_it(self):
        f = self.look({"www.baidu.com": OK})
        self.assertEqual((f.to, f.via, set(f.others), f.direct, f.beside, f.level), (NO, Way(), {OK, NO}, None, (), 3))
        f = self.look({("api.deepseek.com", True): CUT, "api.deepseek.com": OK}, via=CLASH)
        self.assertEqual((f.to, f.via, f.others, f.direct, f.beside), (CUT, CLASH, (NO, NO), OK, (NO, NO)))
        self.assertEqual(len(self.asked), 6)

    def test_no_longer_than_it_takes(self):
        slow = {k: None for k in network.KNOWN}
        self.assertEqual(self.look({**slow, "api.deepseek.com": OK}).to, OK)
        self.assertLess(self.took, 1)
        self.assertEqual(self.look({**slow, ("api.deepseek.com", True): OFF}, via=CLASH).to, OFF)  # the proxy is not there: no need to look further
        self.assertLess(self.took, 1)
        f = self.look({**slow, ("api.deepseek.com", True): OFF}, via=CLASH, level=network.NO_NETWORK)  # ... except for a network
        self.assertGreater(self.took, 1.4)
        self.assertEqual((f.to, f.others), (OFF, ()))
        self.assertEqual(self.look({**slow, "api.deepseek.com": None}).to, NO)  # nothing at all came back
        stop = threading.Event()
        threading.Timer(0.2, stop.set).start()
        self.look({**slow, "api.deepseek.com": None}, stop=stop)
        self.assertLess(self.took, 1)

    def test_one_that_breaks_is_only_missing(self):
        with mock.patch.object(network, "KNOWN", ()), mock.patch.object(network, "shake", side_effect=RuntimeError("x")), mock.patch.object(network, "level", lambda: 3):
            self.assertEqual(network.look("http://127.0.0.1:1/v1").to, NO)

    def test_a_proxy_that_claude_code_does_not_see(self):
        self.assertEqual(self.look({}, windows=False, unused=CLASH).unused, CLASH)
        self.assertEqual(self.look({}, windows=False, via=ENV, unused=CLASH).unused, Way())
        self.assertEqual(self.look({}, unused=CLASH).unused, Way())


class WordsTests(unittest.TestCase):
    def said(self, *args, url=DEEPSEEK, vendor="DeepSeek", **kw):
        return network.words(Found(*args, **kw), url, vendor)

    def test_the_four_that_look_alike(self):
        turn_off = "到 Windows 设置 → 网络和 Internet → 代理，关掉「使用代理服务器」。"
        self.assertEqual(self.said(NO, others=(NO, NO), level=1), "电脑没有联网：看看 Wi-Fi 或者网线。")
        self.assertEqual(self.said(OFF, CLASH, level=3), f"代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件，或者{turn_off}")
        self.assertEqual(self.said(NO, others=(NO, OK), level=3), "网是通的，只有 DeepSeek 连不上：多半是它那边的问题，过一会儿再说；一直这样就换个网络试试。")
        self.assertEqual(access.api_error_line("deepseek", 401), "DeepSeek 的 API key 无效：设置 → AI 服务商，换一个。")
        self.assertEqual(self.said(OK, CLASH), "")

    def test_the_proxy(self):
        turn_off = "到 Windows 设置 → 网络和 Internet → 代理，关掉「使用代理服务器」。"
        far, socks = Way("10.0.0.8", 3128), Way("127.0.0.1", 1080, socks=True)
        for args, want in (
                ((OFF, ENV, (), None, (), 3), "代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件，或者去掉环境变量 HTTPS_PROXY，再重开 voice-claude。"),
                ((Stop("proxy", "silent"), CLASH, (), None, (), 3), f"代理软件没有回应（127.0.0.1:7890）：重开代理软件，或者{turn_off}"),
                ((OFF, far, (), None, (), 3), f"代理 10.0.0.8:3128 没有回应：看看它开着没有、这个网络能不能用它，或者{turn_off}"),
                ((OFF, CLASH, (OFF,), NO, (NO,), 1), "电脑没有联网：看看 Wi-Fi 或者网线。"),
                ((OFF, CLASH, (OFF,), NO, (OK,), 1), f"代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件，或者{turn_off}"),  # Windows was wrong
                ((Stop("there", "407"), far, (NO,), NO, (NO,), 3), "代理 10.0.0.8:3128 要用户名和密码：写进环境变量 HTTPS_PROXY（http://用户名:密码@10.0.0.8:3128），再重开 voice-claude。"),
                ((CUT, socks, (CUT,), OK, (OK,), 3), "代理是 SOCKS 的（127.0.0.1:1080），voice-claude 用不了：在代理软件里换成 HTTP 代理（混合端口也行）。"),
                ((CUT, CLASH, (CUT, CUT), OK, (OK, OK), 3), f"代理软件开着，可是它连不上网：换个节点，或者{turn_off}"),
                ((CUT, CLASH, (CUT, CUT), NO, (OK, NO), 3), f"代理软件开着，可是它连不上网：换个节点，或者{turn_off}"),
                ((CUT, CLASH, (OK, OK), OK, (OK, OK), 3), f"走代理连不上 DeepSeek，不走代理连得上：在代理软件里让 api.deepseek.com 直连，或者{turn_off}"),
                ((CUT, CLASH, (OK, OK), NO, (OK, OK), 3), "网是通的，只有 DeepSeek 连不上：多半是它那边的问题，过一会儿再说；一直这样就换个网络试试。"),
                ((Stop("there", "403"), far, (OK, OK), NO, (NO, NO), 3), "代理 10.0.0.8:3128 不让连 DeepSeek（403）：请管代理的人放行，或者换个网络。"),
                ((Stop("there", "403"), far, (Stop("there", "403"),), NO, (OK,), 3), f"代理 10.0.0.8:3128 不让连 DeepSeek（403）：请管代理的人放行，或者{turn_off}"),
                ((CUT, CLASH, (CUT, CUT), NO, (NO, NO), 3), "连着网络，可是上不了网：看看路由器，或者换个网络。")):
            self.assertEqual(self.said(*args), want, args)

    def test_no_way_out_and_the_wrong_day(self):
        self.assertEqual(self.said(NO, others=(NO, NO), level=2), "连着网络，可是上不了网：看看路由器，或者换个网络。")
        self.assertEqual(self.said(NO, others=(), level=3), "连着网络，可是上不了网：看看路由器，或者换个网络。")
        self.assertEqual(self.said(NO, others=(), level=0), "电脑上不了网：看看 Wi-Fi、网线或者路由器。")  # an older Windows does not say
        lost = Stop("there", "name")
        dns = "连着网络，可是查不到网址（DNS 不通）：用代理软件的话先重开它，再不行就把 DNS 改成自动获取。"
        self.assertEqual([self.said(lost, others=o, level=n) == dns for o, n in (((lost, lost), 3), ((lost, NO), 3), ((), 3), ((lost, lost), 1), ((lost, lost), 2), ((lost, lost), 4), ((lost, lost), 0))], [True] + [False] * 6)
        login = "这个网络要先登录：打开浏览器，登录好再说。"
        forged = Stop("there", "cert")
        self.assertEqual([self.said(NO, others=(NO,), level=4), *(self.said(forged, others=(forged, NO), level=n) for n in (0, 2, 4))], [login] * 4)
        between = "有软件在中间检查加密连接（杀毒软件、抓包工具或者公司的网络），它的证书 voice-claude 不认：让它放过 api.deepseek.com。"
        self.assertEqual([self.said(forged, others=(forged,), level=3), self.said(forged, CLASH, (forged,), OK, (OK,), 3), self.said(forged, others=(forged,), level=1)], [between] * 3)
        strange = Stop("there", "other")  # a login page may have a good certificate, for its own name
        self.assertEqual([self.said(strange, others=(strange,), level=n) for n in range(5)][2:], [login] * 3)
        for one in (forged, strange):  # only theirs
            self.assertEqual(self.said(one, others=(OK,), level=3), "连到的不像是真的 DeepSeek（证书不对）：换个网络再试；开着杀毒软件、抓包工具的话，让它放过 api.deepseek.com。")
        early, late = Stop("there", "early"), Stop("there", "late")
        with mock.patch.object(network.time, "strftime", lambda f: "2019-01-01"):
            for one, others in ((late, (late, late)), (early, (early, early)), (early, (OK, OK))):
                self.assertEqual(self.said(one, others=others, level=3), "电脑的日期不对（现在是 2019-01-01），加密连接通不过：改对了再说。")
            self.assertEqual(self.said(late, others=(OK, OK), level=3), "DeepSeek 的证书过期了：看看电脑的日期对不对（现在是 2019-01-01），对的话是它那边的问题，过一会儿再说。")

    def test_a_proxy_program_that_has_taken_over_the_network(self):
        """TUN mode: Windows shows no proxy, and every name leads to an address of its own."""
        cut, mute = Stop("there", "cut", True), Stop("there", "silent", True)
        dead = "代理软件（TUN 模式）开着，可是它连不上网：换个节点，或者退出代理软件。"
        for f, want in ((Found(cut, others=(cut, cut), level=3), dead), (Found(CUT, CLASH, (CUT, CUT), cut, (cut, cut), 3), dead),
                        (Found(mute, others=(mute,), level=3), "代理软件（TUN 模式）没有回应：换个节点，或者重开代理软件。"),
                        (Found(cut, others=(OK, OK), level=3), "网是通的，只有 DeepSeek 连不上：在代理软件里让 api.deepseek.com 直连，或者换个节点；还不行就是它那边的问题，过一会儿再说。"),
                        (Found(cut, others=(OK, OK), level=3, unused=CLASH), "网是通的，只有 DeepSeek 连不上：在代理软件里让 api.deepseek.com 直连，或者换个节点；还不行就是它那边的问题，过一会儿再说。"),
                        (Found(cut, others=(cut,), level=1), "电脑没有联网：看看 Wi-Fi 或者网线。")):
            self.assertEqual(network.words(f, DEEPSEEK, "DeepSeek"), want)
        self.assertEqual(network.words(Found(cut, others=(OK,), level=3), GPT, "GPT"), "网是通的，代理也开着，就是连不上 GPT：在代理软件里换个节点再试。")

    def test_whose_address_it_is(self):
        for url, vendor, f, want in (
                (GPT, "GPT", Found(CUT, others=(OK,), level=3), "网是通的，只有 GPT 连不上：在国内要走代理才连得上，或者换一家（设置 → AI 服务商）。"),
                (GPT, "GPT", Found(CUT, CLASH, (OK,), NO, (OK,), 3), "网是通的，代理也开着，就是连不上 GPT：在代理软件里换个节点再试。"),
                # whoever needs a proxy is not told to switch it off
                (GPT, "GPT", Found(OFF, CLASH, level=3), "代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件。"),
                (GPT, "GPT", Found(OFF, ENV, direct=OK, level=3), "代理开着，可是代理软件没开（127.0.0.1:7890 上没有程序）：打开代理软件，或者去掉环境变量 HTTPS_PROXY，再重开 voice-claude。"),
                (GPT, "GPT", Found(CUT, CLASH, (CUT,), NO, (OK,), 3), "代理软件开着，可是它连不上网：换个节点。"),
                ("https://api.anthropic.com", "Claude", Found(CUT, others=(OK,), level=3, unused=CLASH),
                 "网是通的，只有 Claude 连不上。Claude Code 不看 Windows 的代理：设好环境变量 HTTPS_PROXY（http://127.0.0.1:7890），再重开 voice-claude。"),
                ("https://relay.example.cn/v1/chat/completions", "DeepSeek", Found(NO, others=(OK,), level=3),
                 "网是通的，只有 relay.example.cn 连不上：看看 config.toml 里的 base_url 填对没有，或者过一会儿再说。"),
                ("https://relay.example.cn/v1/chat/completions", "DeepSeek", Found(Stop("there", "name"), others=(OK,), level=3),
                 "没有 relay.example.cn 这个地址：看看 config.toml 里的 base_url 填对没有。"),
                ("http://127.0.0.1:3000/v1/chat/completions", "DeepSeek", Found(Stop("there", "refused"), others=(NO,), level=1), "127.0.0.1:3000 上没有程序在运行：先把它打开。"),
                ("https://127.0.0.1:3000/v1", "DeepSeek", Found(Stop("there", "refused"), others=(OK,), level=3), "127.0.0.1:3000 上没有程序在运行：先把它打开。"),
                ("https://127.0.0.1:3000/v1", "DeepSeek", Found(CUT, others=(OK,), level=3), "127.0.0.1:3000 的加密连接通不过：config.toml 里的 base_url 换成 http:// 开头试试。"),
                ("http://192.168.1.9:8000/v1/chat/completions", "DeepSeek", Found(NO, others=(NO,), level=2), "192.168.1.9:8000 没有回应：看看那台电脑开着没有，上面的程序在不在运行。"),
                ("http://192.168.1.9:8000/v1/chat/completions", "DeepSeek", Found(NO, others=(NO,), level=1), "电脑没有联网：看看 Wi-Fi 或者网线。")):
            self.assertEqual(network.words(f, url, vendor), want)

    def test_whatever_is_found_there_is_a_sentence_that_fits(self):
        stops = [OK, OFF, NO, CUT, *(Stop("there", how) for how in ("refused", "name", "gone", "cert", "other", "early", "late", "403", "407", "502")), Stop("proxy", "silent"),
                 Stop("there", "cut", True), Stop("there", "silent", True)]
        some = [(), (OK, NO), (NO, CUT), (Stop("there", "late"),) * 2, (Stop("there", "name"),) * 2]
        n = 0
        for to, via, others, direct, beside, level, url in itertools.product(
                stops, (Way(), CLASH, ENV, Way("10.0.0.8", 3128), Way("127.0.0.1", 1080, socks=True)), some, (None, OK, NO), some, range(5),
                (DEEPSEEK, GPT, "https://relay.example.cn/v1", "http://127.0.0.1:3000/v1", "http://192.168.1.9:8000/v1")):
            if not via.host and (to.at == "proxy" or direct is not None or beside):
                continue  # nothing of the kind is found without a proxy
            f, n = Found(to, via, others, direct, beside, level), n + 1
            said, got_out = network.words(f, url, "X"), OK in others or OK in beside or direct == OK
            self.assertEqual(bool(said), bool(to.at), f)
            if not said:
                continue
            self.assertTrue(said.endswith("。") and "：" in said and len(said) < 110, said)
            if got_out:
                self.assertNotIn("没有联网", said, f)
                self.assertNotIn("上不了网", said, f)
                self.assertNotIn("要先登录", said, f)
            if OK not in others:
                self.assertNotIn("网是通的", said, f)
            if not via.host:
                self.assertNotIn("关掉「使用代理服务器」", said, f)
                if not to.tun and "DNS" not in said:
                    self.assertNotIn("代理软件", said, f)
            self.assertEqual("环境变量 HTTPS_PROXY，再" in said, "Windows 设置" not in said and "或者去掉" in said, said)
        self.assertGreater(n, 5000)


class ToldTests(unittest.TestCase):
    """What becomes of it: before a conversation starts, and after a request that nobody answered."""

    def setUp(self):
        network._shut.clear()

    def test_before_it_starts(self):
        asked = []
        with mock.patch.object(network, "look", lambda *a: asked.append(a) or Found(NO, others=(OK,), level=3)):
            with mock.patch.object(network, "shake", lambda *a, **k: OK):
                self.assertEqual((network.check(DEEPSEEK, "DeepSeek"), asked), ((True, ""), []))  # nobody else is asked
            with mock.patch.object(network, "shake", lambda *a, **k: NO):
                ok, why = network.check(DEEPSEEK, "DeepSeek", False)
            self.assertEqual((ok, why.split("：")[0], asked), (False, "网是通的，只有 DeepSeek 连不上", [(DEEPSEEK, False)]))
        # a dead proxy says enough. Only where it may not be needed at all is there more to look at
        with mock.patch.object(network, "shake", lambda *a, **k: OFF), mock.patch.object(network, "way", lambda *a: CLASH), mock.patch.object(network, "level", lambda: 3), \
                mock.patch.object(network, "look", lambda *a: Found(OFF, CLASH, direct=OK, level=3)) as _:
            for url, vendor, end in ((DEEPSEEK, "DeepSeek", "关掉「使用代理服务器」。"), (GPT, "GPT", "关掉「使用代理服务器」。")):
                self.assertTrue(network.check(url, vendor)[1].endswith(end))
        with mock.patch.object(network, "shake", lambda *a, **k: OFF), mock.patch.object(network, "way", lambda *a: CLASH), mock.patch.object(network, "level", lambda: 3), \
                mock.patch.object(network, "look", side_effect=AssertionError):
            network.look_anew()
            self.assertIn("代理软件没开", network.check(DEEPSEEK, "DeepSeek")[1])
        with mock.patch.object(network, "shake", lambda *a, **k: time.sleep(0.6) or OK), mock.patch.object(network, "FIRST_S", 0.1), \
                mock.patch.object(network, "look", lambda *a: Found(OK)):
            self.assertEqual(network.check(DEEPSEEK, "DeepSeek"), (True, ""))  # slow, that is all
        for url in ("relay.example.cn/v1", "", "https://[::1/v1"):
            ok, why = network.check(url, "DeepSeek")
            self.assertEqual((ok, why), (False, f"DeepSeek 的地址不对（{url}）：config.toml 里的 base_url 要以 http:// 或者 https:// 开头。"))
            self.assertEqual(network.explain(url, "DeepSeek", "unknown url type"), why)

    def test_whoever_waits_does_not_ask_everybody_all_night(self):
        """A task that is due tries every half minute until the way is open."""
        clock, looked, state = [1000.0], [], {"to": NO, "level": 3, "why": Found(NO, others=(OK,), level=3)}
        with mock.patch.object(network.time, "monotonic", lambda: clock[0]), mock.patch.object(network, "level", lambda: state["level"]), \
                mock.patch.object(network, "_at_once", lambda jobs, limit: {"to": state["to"]}), mock.patch.object(network, "look", lambda *a: looked.append(clock[0]) or state["why"]):
            def tries(n, every=30):
                said, before = [], len(looked)
                for _ in range(n):
                    clock[0] += every
                    said.append(network.check(DEEPSEEK, "DeepSeek")[1].split("：")[0])
                return set(said), len(looked) - before
            self.assertEqual(tries(120), ({"网是通的，只有 DeepSeek 连不上"}, 6))  # an hour
            self.assertEqual(tries(3, every=60)[1], 3)  # somebody who asks now and then hears how it is now
            state.update(level=1, why=Found(NO, others=(NO,), level=1))
            self.assertEqual(tries(3), ({"电脑没有联网"}, 1))  # it ends in another way: looked at again at once
            network.look_anew()
            network.check(DEEPSEEK, "DeepSeek")
            self.assertEqual(len(looked), 11)
            state["to"] = OK
            self.assertEqual(tries(2), ({""}, 0))

    def test_after_a_request_that_nobody_answered(self):
        def told(found, raw="断了", **kw):
            with mock.patch.object(network, "look", found if callable(found) else lambda *a: found):
                return network.explain(DEEPSEEK, "DeepSeek", raw, **kw)
        off, up = Found(OFF, CLASH, level=3), Found(OK)
        self.assertTrue(told(off).startswith("代理开着，可是代理软件没开") and told(off).endswith("代理，关掉「使用代理服务器」。"))
        self.assertTrue(told(off, retrying=True).endswith("关掉「使用代理服务器」。正在重试。"))
        self.assertEqual(told(up), "和 DeepSeek 的连接断了，现在又连得上：再说一遍。")
        for raw in ("The read operation timed out", "Request timed out."):
            self.assertEqual(told(up, raw), "DeepSeek 半天没有回答：过一会儿再说。")
        for raw in ("timed out", "_ssl.c:989: The handshake operation timed out"):  # it was not there yet
            self.assertEqual(told(up, raw), "和 DeepSeek 的连接断了，现在又连得上：再说一遍。")
        self.assertEqual(told(up, retrying=True), "连不上 DeepSeek，正在重试。")
        stop = threading.Event()
        stop.set()
        for found, kw in ((off, {"stop": stop}), (mock.Mock(side_effect=OSError("x")), {})):  # not looked at, or not to the end
            self.assertEqual((told(found, "无法连接。", **kw), told(found, retrying=True, **kw)), ("连不上 DeepSeek：无法连接。", "连不上 DeepSeek，正在重试。"))


class LostTests(unittest.TestCase):
    """Claude Code and Codex go on trying by themselves."""

    def lost(self, *found, times=1):
        said, left = [], list(found)
        lost = network.Lost(lambda event: said.append(event["text"]) if event["final"] is False else self.fail(event))
        with mock.patch.object(network, "look", lambda *a: left.pop(0)):
            for _ in range(times):
                lost.again(DEEPSEEK, "DeepSeek")
                for t in [t for t in threading.enumerate() if t.name == "network-lost"]:
                    t.join(5)
        self.assertEqual(left, [])
        return said

    def test_told_once_a_turn(self):
        off, up = Found(NO, others=(NO,), level=1), Found(OK)
        self.assertEqual(self.lost(off, times=4), ["电脑没有联网：看看 Wi-Fi 或者网线。正在重试。"])
        self.assertEqual(self.lost(up), [])  # a hiccup
        self.assertEqual(self.lost(up, up, times=5), ["连不上 DeepSeek，正在重试。"])
        self.assertEqual(self.lost(up, off, times=3), ["电脑没有联网：看看 Wi-Fi 或者网线。正在重试。"])

    def test_not_after_the_turn(self):
        said, go = [], threading.Event()
        lost = network.Lost(said.append)
        with mock.patch.object(network, "look", lambda *a: go.wait(5) and Found(NO, others=(NO,), level=1)):
            lost.again(DEEPSEEK, "DeepSeek")
            lost.over.set()  # stopped, or answered, while it was looked at
            go.set()
            for t in [t for t in threading.enumerate() if t.name == "network-lost"]:
                t.join(5)
            self.assertFalse(lost.ends(DEEPSEEK, "DeepSeek", "x"))
        self.assertEqual(said, [])

    def test_it_gives_up(self):
        said, off = [], Found(NO, others=(NO,), level=1)
        why = "电脑没有联网：看看 Wi-Fi 或者网线。"
        for told, text in (("", why), (why + "正在重试。", "试了几次，还是连不上。"), ("连不上 DeepSeek，正在重试。", why)):  # (not the same long sentence twice)
            lost = network.Lost(said.append)
            lost.told = told
            with mock.patch.object(network, "look", lambda *a: off):
                self.assertTrue(lost.ends(DEEPSEEK, "DeepSeek", "x"))
            self.assertEqual(said[-1], {"status": 0, "kind": "", "text": text, "why": why, "final": True})
            with mock.patch.object(network, "look", lambda *a: off):
                lost.again(DEEPSEEK, "DeepSeek")  # a look that was still going on beside it
                for t in [t for t in threading.enumerate() if t.name == "network-lost"]:
                    t.join(5)
        self.assertEqual(len(said), 3)

    def test_two_looks_at_once_tell_it_once(self):
        said, both = [], threading.Barrier(2, timeout=5)
        lost = network.Lost(said.append)
        with mock.patch.object(network, "look", lambda *a: both.wait() * 0 or Found(NO, others=(NO,), level=1)):
            lost.again(DEEPSEEK, "DeepSeek")
            lost.again(DEEPSEEK, "DeepSeek")
            for t in [t for t in threading.enumerate() if t.name == "network-lost"]:
                t.join(5)
        self.assertEqual([e["text"] for e in said], ["电脑没有联网：看看 Wi-Fi 或者网线。正在重试。"])


class TellTests(unittest.TestCase):
    """「查一下网络」: the way, then the key. The vendor is a server of this test."""

    def setUp(self):
        test, self.answer, self.asked = self, (200, {"object": "list", "data": [{"id": "m"}]}), []

        class Vendor(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append((self.path, self.headers["Authorization"]))
                if test.answer is None:
                    return
                status, body = test.answer
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode() if not isinstance(body, bytes) else body)

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Vendor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.cfg = config.Config()
        self.cfg.providers = {"deepseek": {"base_url": f"http://127.0.0.1:{server.server_address[1]}/v1"}}
        self.key = KEY
        for p in (mock.patch.object(network, "KNOWN", ()), mock.patch.object(network, "HOME", ("127.0.0.1",)), mock.patch.object(network, "way", lambda *a: Way()),
                  mock.patch.object(access, "provider_key", lambda pid, path=None: self.key)):
            p.start()
            self.addCleanup(p.stop)

    def told(self, answer=..., pid="deepseek", **kw):
        self.answer = self.answer if answer is ... else answer
        ok, said = access.tell_network(pid, self.cfg, **kw)
        self.assertNotIn(KEY, said)
        return ok, said

    def test_all_is_well(self):
        self.assertEqual(self.told(), (True, "连得上 DeepSeek，API key 能用。"))
        self.assertEqual(self.asked, [("/v1/models", f"Bearer {KEY}")])

    def test_the_key(self):
        self.assertEqual(self.told((401, {"error": {"message": "Authentication Fails", "type": "authentication_error"}})),
                         (False, "网是通的，DeepSeek 的 API key 无效：设置 → AI 服务商，换一个。"))
        self.assertEqual(self.told((402, {"error": {"message": "Insufficient Balance"}})), (False, "网是通的，DeepSeek 余额不足，充值后再说。"))
        self.key = ""
        self.assertEqual(self.told(), (False, "连得上 DeepSeek。还没填 API key：设置 → AI 服务商。"))
        self.key = "sk-0123456789\nabcdef0123"
        ok, said = self.told()
        self.assertEqual((ok, said), (False, "API key 里有不该有的字符：设置 → AI 服务商，重新粘贴一次。"))
        self.assertEqual(len(self.asked), 2)

    def test_the_vendor(self):
        self.assertEqual(self.told((503, {})), (False, "网是通的，DeepSeek 服务器忙：过一会儿再说。"))
        self.assertEqual(self.told(None), (False, "网是通的，可是 DeepSeek 没有回答：过一会儿再说。"))

    def test_what_the_list_does_not_tell(self):
        there = (True, "连得上 DeepSeek。")
        for answer in ((404, {}), (403, {"error": {"message": "Missing scopes: api.model.read"}}), (401, {"error": {"message": "Missing scopes: api.model.read"}}),
                       (429, {}), (200, b"<html>welcome</html>")):
            self.assertEqual(self.told(answer), there, answer)
        with mock.patch.object(network, "HOME", ()):  # a relay may show its list to everybody
            self.assertEqual(self.told((200, {"data": []})), there)

    def test_it_is_not_there(self):
        self.cfg.providers["deepseek"]["base_url"] = f"http://127.0.0.1:{(port := closed_port())}/v1"
        self.assertEqual(self.told(), (False, f"127.0.0.1:{port} 上没有程序在运行：先把它打开。"))
        self.assertEqual(self.asked, [])

    def test_a_login_of_its_own(self):
        looked = []
        with mock.patch.object(network, "check", lambda url, v, windows: looked.append((url, windows, bool(network._shut))) or (True, "")), mock.patch.object(network, "way", lambda *a: CLASH):
            network._shut["a task that waits"] = (1.0, 1.0, "x")
            self.assertEqual(self.told(pid="claude"), (True, "连得上 Claude（走代理 127.0.0.1:7890）。"))
            self.assertEqual(self.told(pid="openai", method="codex_login"), (True, "连得上 GPT（走代理 127.0.0.1:7890）。"))
        self.assertEqual((looked, self.asked), ([("https://api.anthropic.com", False, False), ("https://chatgpt.com", True, False)], []))


class AddressTests(unittest.TestCase):
    def test_where_the_requests_go(self):
        cfg = config.Config()
        own = lambda pid, **over: (setattr(cfg, "providers", {pid: over}), access.address(pid, cfg))[1]
        self.assertEqual((access.address("claude"), access.address("deepseek"), access.address("openai")), (("", False), (DEEPSEEK, True), (GPT, True)))
        # a relay that only the native engine is told of is the one that is looked at, not the vendor's own address
        self.assertEqual(own("openai", openai_base_url="https://relay.example.cn/v1"), ("https://relay.example.cn/v1/chat/completions", True))
        self.assertEqual(own("deepseek", via="claude"), ("https://api.deepseek.com/anthropic", False))
        self.assertEqual(own("deepseek", via="claude", base_url="http://127.0.0.1:3000/anthropic"), ("http://127.0.0.1:3000/anthropic", False))
        self.assertEqual(own("claude", base_url="https://relay.example.cn"), ("https://relay.example.cn", False))
        self.assertEqual(own("deepseek", via="claude", host="a.example.cn"), ("https://a.example.cn", False))

    def test_a_check_before_the_start(self):
        asked = []
        with mock.patch.object(network, "check", lambda *a: asked.append(a) or (False, "电脑没有联网：看看 Wi-Fi 或者网线。")):
            self.assertEqual(access.check_reach("deepseek"), (False, "电脑没有联网：看看 Wi-Fi 或者网线。"))
            self.assertEqual((access.check_reach("claude"), access.check_reach("nobody")), ((True, ""),) * 2)
        self.assertEqual(asked, [(DEEPSEEK, "DeepSeek", True)])

    def test_a_key_that_no_header_takes(self):
        for bad in ("sk-0123456789\nabcdef0123", "sk-0123456789\tabcdef0123", "sk-0123456789abcdef钥匙", "sk-0123456789 abcdef012"):
            self.assertFalse(access.valid_provider_key("deepseek", bad), bad)
        self.assertTrue(access.valid_provider_key("deepseek", KEY))
        req = lambda key: urllib.request.Request("http://127.0.0.1:1/v1/models", headers={"Authorization": f"Bearer {key}"})
        for bad in (KEY + "\nx", KEY + "钥匙"):
            with self.assertRaises(ValueError) as told, mock.patch("socket.create_connection"):
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req(bad))
            e = native_api._refusal(told.exception)
            self.assertEqual((e.status, KEY in str(e), e.raw[:16]), (-1, False, "API key 里有不该有的字符"), bad)
        # an address that cannot be one never leaves the computer: no use to try again
        for url in ("https://relay.example.cn/v1。/models", "https://relay.example.cn/ v1/models", "https://a..cn/v1/models"):
            with self.assertRaises(Exception) as told, mock.patch("http.client.HTTPSConnection.connect"):
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(url))
            e = native_api._refusal(told.exception)
            self.assertEqual((e.status, e.raw), (-1, "服务商的地址里有不该有的字符：看看 config.toml 里的 base_url。") if ".." not in url else (e.status, e.raw), url)
        self.assertEqual(native_api._refusal(UnicodeError("label empty")).status, -1)


class PhraseTests(unittest.TestCase):
    def test_said_out_loud(self):
        for t in ("查一下网络", "检查网络。", "看看网络吧", "是不是断网了？", "网络通不通"):
            self.assertEqual(fixed_phrase(t), "network", t)
        for t in ("网络", "怎么连不上", "上网查一下", "查一下网络安全法", "帮我查一下网络上怎么说", "看看网络拓扑图", "连不上数据库"):
            self.assertIsNone(fixed_phrase(t), t)

    def test_the_window_waits_long_enough_for_the_answer(self):
        """Finding out what is in the way takes up to thirteen seconds, and the service has more to do than that."""
        c, waits = client.DaemonClient(lambda k, d: None), {}
        with mock.patch.object(c, "_call", lambda cmd, timeout=client.COMMAND_TIMEOUT, **kw: waits.update({kw.get("key") if cmd == "phrase" else cmd: timeout})):
            for ask in (lambda: c.set_provider_key("deepseek", KEY), lambda: c.clear_provider_key("deepseek"), lambda: c.switch_provider("deepseek"),
                        lambda: c.choose_model("a", "m"), lambda: c.phrase("network"), lambda: c.phrase("money")):
                ask()
        self.assertEqual((waits.pop("money"), len(waits), min(waits.values()) >= 30), (client.COMMAND_TIMEOUT, 5, True))


if __name__ == "__main__":
    unittest.main()
