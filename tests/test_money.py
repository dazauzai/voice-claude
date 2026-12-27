"""money.py: what an answer costs (prices, DeepSeek's dear hours, another address), and what is left on the account."""
from __future__ import annotations

import datetime
import http.client
import http.server
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from voiceclaude import access, config, money, usage

QUIET = datetime.datetime(2026, 12, 26, 10, 0, tzinfo=money.BEIJING).timestamp()  # a Saturday


def at(text: str) -> float:
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=money.BEIJING).timestamp()


def cfg(**providers):
    c = config.Config()
    c.providers = providers
    return c


class PriceTests(unittest.TestCase):
    def test_the_models(self):
        want = {("deepseek", "deepseek-flash"): (1, 0.02, 4), ("deepseek", "deepseek-v4-flash-vision-exp"): (1, 0.02, 4), ("deepseek", "deepseek-v4-pro"): (4.5, 0.15, 13.5),
                ("kimi", "kimi-k3[1m]"): (20, 2, 100), ("kimi", "kimi-k3.1-pro"): (13, 1.3, 68), ("kimi", "kimi-k3.1-pro-highspeed"): (26, 1.3, 136),
                ("deepseek", "deepseek-v5"): None, ("kimi", "kimi-k3.5"): None, ("openai", "gpt-6.3"): None, ("claude", "opus"): None, ("deepseek", ""): None}
        self.assertEqual({k: money.price(*k, cfg(), QUIET) for k in want}, want)

    def test_deepseeks_dear_hours(self):
        """Double from 9 to 12 and from 14 to 18 in Beijing on working days (Monday to Friday, no public holidays)."""
        dear = {"2026-12-24 09:00": 12, "2026-12-24 11:59": 12, "2026-12-24 14:00": 18, "2026-12-24 17:59": 18, "2027-02-04 10:00": 12, "2028-03-01 10:00": 12}
        cheap = ["2026-12-24 08:59", "2026-12-24 12:00", "2026-12-24 13:59", "2026-12-24 18:00", "2026-12-26 10:00", "2027-01-01 10:00", "2027-02-05 10:00", "2027-02-12 15:00",
                 "2027-01-31 10:00", "2027-04-05 10:00", "2027-05-05 10:00", "2027-06-09 10:00", "2027-09-15 10:00", "2027-10-07 10:00", "2028-10-02 10:00"]
        self.assertEqual({t: money.dear_until(at(t)) for t in [*dear, *cheap]}, {**dear, **dict.fromkeys(cheap, 0)})
        self.assertEqual(money.price("deepseek", "deepseek-flash", cfg(), at("2026-12-24 10:00")), (2, 0.04, 8))
        self.assertEqual(money.price("kimi", "kimi-k3", cfg(), at("2026-12-24 10:00")), (20, 2, 100))

    def test_what_a_request_costs(self):
        used = {"input": 100_000, "cache_read": 900_000, "output": 5_000, "cache_write": 0}
        self.assertAlmostEqual(money.cost("deepseek", "deepseek-flash", used, cfg(), QUIET), 0.1 + 0.018 + 0.02)
        self.assertAlmostEqual(money.cost("kimi", "kimi-k3", {"cache_write": 1000}, cfg(), QUIET), 0.02)
        self.assertEqual(money.cost("deepseek", "deepseek-flash", {}, cfg(), QUIET), 0)
        self.assertIsNone(money.cost("openai", "gpt-6.3", used, cfg(), QUIET))

    def test_another_address_has_its_own_prices(self):
        for url in ("https://relay.example.com/v1", "http://api.deepseek.com/v1", "http://127.0.0.1:4000"):
            self.assertIsNone(money.price("deepseek", "deepseek-flash", cfg(deepseek={"base_url": url}), QUIET), url)
        self.assertEqual(money.price("deepseek", "deepseek-flash", cfg(deepseek={"base_url": "https://api.deepseek.com/anthropic"}), QUIET), (1, 0.02, 4))
        self.assertIsNone(money.price("kimi", "kimi-k3", cfg(kimi={"base_url": "https://api.moonshot.ai/anthropic"}), QUIET))  # dollars there
        own = cfg(deepseek={"base_url": "https://relay.example.com/v1", "price": [2, 0.5, 6]}, openai={"price": [9, 1, 70]})
        self.assertEqual((money.price("deepseek", "whatever", own, at("2026-12-24 10:00")), money.price("openai", "gpt", own)), ((2, 0.5, 6), (9, 1, 70)))
        table = cfg(deepseek={"base_url": "https://relay.example.com/v1", "price": {"Flash": [2, 0.5, 6], "deepseek-v4-pro": [9, 1, 30]}})
        self.assertEqual([money.price("deepseek", m, table) for m in ("deepseek-flash", "deepseek-v4-pro", "deepseek-v5")], [(2, 0.5, 6), (9, 1, 30), None])
        for bad in ([1, 2], "1,2,3", [1, "2", 3], [-1, 0, 0], None, {}, {"flash": "1"}):
            self.assertEqual(money.price("deepseek", "deepseek-flash", cfg(deepseek={"price": bad}), QUIET), (1, 0.02, 4), bad)


class ReadingTests(unittest.TestCase):
    def test_a_chinese_character_counts_twice(self):
        for text, billed in (("好的，我先看一下。", 16), ("README 改好了", 13), ("abc 123", 7), ("𠮷", 2), ("ァ한", 2), ("", 0)):
            self.assertAlmostEqual(money.reading("deepseek", text), billed * 1.5 / 1e4, msg=text)
        self.assertEqual((money.reading("", "好"), money.reading("openai", "好")), (0, 0))
        self.assertEqual((money.reading_words("deepseek"), money.reading_words("kokoro")), ("每千字约 0.3 元", ""))


class BalanceTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.ledger = usage.Ledger(Path(tempfile.mkdtemp()) / "usage.json", now=lambda: self.now[0])
        self.came, self.asked, self.answer = [], [], {"amount": 12.3, "currency": "CNY"}
        self.keys = {"deepseek": "sk-x"}
        p = mock.patch.object(access, "provider_key", lambda pid: self.keys.get(pid, ""))
        p.start()
        self.addCleanup(p.stop)

        def ask(provider, c):
            self.asked.append(provider)
            if isinstance(self.answer, Exception):
                raise self.answer
            return dict(self.answer)
        self.b = money.Balances(cfg(), self.ledger, self.came.append, now=lambda: self.now[0], asked=ask)

    def test_what_the_vendors_answer(self):
        self.assertEqual(money.left({"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "1.00"}, {"currency": "CNY", "total_balance": "110.00"}]},
                                    "api.deepseek.com"), {"amount": 110.0, "currency": "CNY"})
        self.assertEqual(money.left({"balance_infos": [{"currency": "USD", "total_balance": "1.50"}]}, "api.deepseek.com"), {"amount": 1.5, "currency": "USD"})
        two = {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "4.20"}, {"currency": "CNY", "total_balance": "-0.01"}]}
        self.assertEqual(money.left(two, "api.deepseek.com"), {"amount": 4.2, "currency": "USD"})  # the yuan are used up, the account is not
        two["balance_infos"][0]["total_balance"] = "0.00"
        two["balance_infos"][1]["total_balance"] = "0.00"
        self.assertEqual(money.left(two, "api.deepseek.com"), {"amount": 0.0, "currency": "CNY"})
        kimi = {"code": 0, "data": {"available_balance": 49.58894, "voucher_balance": 46.5, "cash_balance": 3.0}}
        self.assertEqual((money.left(kimi, "api.moonshot.cn"), money.left(kimi, "api.moonshot.ai")["currency"]), ({"amount": 49.58894, "currency": "CNY"}, "USD"))
        for odd in ({}, {"balance_infos": []}, [], None, {"data": None}, "x", {"balance_infos": [{"currency": "CNY", "total_balance": "?"}]}):
            for host in ("api.deepseek.com", "api.moonshot.cn"):
                with self.assertRaises(ValueError):
                    money.left(odd, host)

    def test_how_a_vendor_is_asked(self):
        with self.assertRaises(OSError):  # not from a test
            money.ask("deepseek", cfg())
        sent = []

        def fetch(req, timeout):
            sent.append((req.full_url, req.get_header("Authorization")))
            return io.BytesIO(b'{"balance_infos": [{"currency": "CNY", "total_balance": "7.5"}]}')
        with mock.patch.object(money.testing, "under_test_runner", lambda: False), \
                mock.patch.object(money.access, "opener", lambda: mock.Mock(open=fetch)):
            self.assertEqual(money.ask("deepseek", cfg()), {"amount": 7.5, "currency": "CNY"})
        self.assertEqual(sent, [("https://api.deepseek.com/user/balance", "Bearer sk-x")])

    def test_the_key_goes_to_no_other_address(self):
        """A redirect (a company's or a school's login page) is an error: urllib would take the key along."""
        seen = []

        class Server(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))  # else Windows now and then cuts the connection off (10053)
                self.send_response(302)
                self.send_header("Location", "/login")
                self.end_headers()
            do_POST = do_GET
            log_message = lambda *a: None  # noqa: E731
        srv = http.server.HTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        for body in (None, b"{}"):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/v1", data=body, headers={"Authorization": "Bearer sk-x"})
            with self.assertRaises(urllib.error.HTTPError) as c:
                access.opener().open(req, timeout=5)
            c.exception.close()
            self.assertEqual((c.exception.code, money._why(c.exception)), (302, "连不上"))
        self.assertEqual(seen, [("/v1", "Bearer sk-x")] * 2)

    def test_only_with_a_key_and_at_the_vendors_own_address(self):
        self.assertEqual(self.b.known(), {"deepseek": {}})  # no key for Kimi
        self.assertEqual(money.top_up("deepseek", cfg()), "https://platform.deepseek.com/top_up")
        self.b.cfg = cfg(deepseek={"base_url": "https://relay.example.com/v1"})
        self.assertEqual(money.top_up("deepseek", self.b.cfg), "")
        self.assertEqual((self.b.known(), self.b.get("deepseek"), self.b.get("openai"), self.asked), ({}, {}, {}, []))

    def test_asked_now_and_then(self):
        self.assertEqual(self.b.get("deepseek"), {"amount": 12.3, "currency": "CNY", "at": 1000.0})
        self.answer = {"amount": 11.0, "currency": "CNY"}
        self.now[0] += 59
        self.assertEqual(self.b.get("deepseek")["amount"], 12.3)
        self.now[0] += 1
        self.assertEqual((self.b.get("deepseek")["amount"], self.b.known()["deepseek"]["amount"]), (11.0, 11.0))
        self.assertEqual((self.asked, self.came), (["deepseek"] * 2, ["deepseek"] * 2))

    def test_no_answer_keeps_the_last_one(self):
        code = lambda n: urllib.error.HTTPError("u", n, "x", {}, io.BytesIO())  # noqa: E731
        for e, why in ((OSError("no route"), "连不上"), (code(401), "key 无效"), (code(403), "key 无效"), (code(429), "限流了"), (code(503), "服务器忙"),
                       (code(404), "对方回了 404"), (json.JSONDecodeError("x", "", 0), "连不上"), (http.client.IncompleteRead(b""), "连不上"),
                       (ValueError("no balance in the answer"), "没看懂对方的回答")):
            self.answer = e
            self.assertEqual(self.b.get("deepseek", older=0), {"problem": why})
        self.answer = {"amount": 5.0, "currency": "CNY"}
        self.b.get("deepseek", older=0)
        self.answer = OSError("no route")
        self.assertEqual(self.b.get("deepseek", older=0), {"amount": 5.0, "currency": "CNY", "at": 1000.0, "problem": "连不上"})
        self.answer = {"amount": 4.0, "currency": "CNY"}
        self.assertNotIn("problem", self.b.get("deepseek", older=0))

    def test_in_the_background_once(self):
        go, done = threading.Event(), threading.Event()
        ask = self.b.ask
        self.b.ask = lambda *a: (go.wait(5), ask(*a))[1]
        self.b.changed = lambda p: done.set()
        for _ in range(5):
            self.b.soon("deepseek")
        self.assertEqual(self.b.known(), {"deepseek": {}})  # nobody waits for it
        go.set()
        self.assertTrue(done.wait(5))
        self.b.soon("deepseek")
        self.b.soon("claude")
        self.b.soon("kimi")
        with self.b.asking["deepseek"], self.b.asking["kimi"]:
            self.assertEqual(self.asked, ["deepseek"])

    def test_all_of_them_at_the_same_time(self):
        self.keys["kimi"] = "sk-y"
        both = threading.Barrier(2, timeout=5)
        self.b.ask = lambda provider, c: (both.wait(), {"amount": 1.0 if provider == "kimi" else 2.0, "currency": "CNY"})[1]
        self.assertEqual({p: b["amount"] for p, b in self.b.all().items()}, {"deepseek": 2.0, "kimi": 1.0})
        self.b.ask = None  # not asked again so soon
        self.assertEqual({p: b["amount"] for p, b in self.b.all().items()}, {"deepseek": 2.0, "kimi": 1.0})

    def test_a_slow_one_is_not_waited_for(self):
        self.keys["kimi"] = "sk-y"
        self.b.get("kimi")
        self.now[0] += 100
        go = threading.Event()
        self.b.ask = lambda provider, c: (go.wait(5), {"amount": 5.0, "currency": "CNY"})[1]
        with mock.patch.object(money, "WAIT_S", 0.05):
            self.assertEqual(self.b.all(), {"deepseek": {"problem": "对方没有回"}, "kimi": {"amount": 12.3, "currency": "CNY", "at": 1000.0, "problem": "对方没有回"}})
        self.came.clear()
        go.set()
        with self.b.asking["deepseek"], self.b.asking["kimi"]:
            self.assertEqual({p: b["amount"] for p, b in self.b.known().items()}, {"deepseek": 5.0, "kimi": 5.0})

    def test_asked_more_often_while_little_is_left(self):
        asked = []
        self.b.soon = lambda provider, older: asked.append(older)
        for b in ({}, {"amount": 60.0, "currency": "CNY"}, {"amount": 19.0, "currency": "CNY"}, {"amount": 4.0, "currency": "USD"}, {"amount": 2.0, "currency": "USD"}):
            self.ledger.set_balance("kimi", b)
            self.b.after_turn("kimi")
        self.assertEqual(asked, [1200, 1200, 60, 1200, 60])

    def test_told_when_it_runs_out(self):
        said = []
        for amount in (12, 1.9, 1.8, 1.0, 0.9, 0.0, -0.2, 30, 1.5):
            self.ledger.set_balance("deepseek", {"amount": amount, "currency": "CNY"})
            said.append(self.b.low("deepseek"))
        self.assertEqual(said, ["", "DeepSeek 的余额只剩 1.9 元。", "", "", "DeepSeek 的余额只剩 0.9 元。", "DeepSeek 的余额用完了。", "", "",
                                "DeepSeek 的余额只剩 1.5 元。"])
        self.ledger.set_balance("deepseek", {"amount": 0.5, "currency": "USD"})  # some 3.5 yuan
        self.assertEqual((self.b.low("deepseek"), self.b.low("kimi")), ("", ""))
        self.ledger.set_balance("deepseek", {"amount": 0.2, "currency": "USD"})
        self.assertEqual((self.b.low("deepseek"), self.b.low("deepseek")), ("DeepSeek 的余额只剩 0.20 美元。", ""))

    def test_another_key_is_another_account(self):
        self.b.get("deepseek")
        self.ledger.tell_low("deepseek", 1.0)
        self.b.forget("deepseek")
        self.b.forget("claude")
        self.assertEqual((self.b.known(), self.ledger.told_low("deepseek")), ({"deepseek": {}}, None))
        self.b.get("deepseek")
        self.assertEqual(len(self.asked), 2)


if __name__ == "__main__":
    unittest.main()
