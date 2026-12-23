import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from voiceclaude import usage

# what Claude Code sent on the user's login (the rate_limit_event of the first request)
INFO = {"status": "allowed", "resetsAt": 1792760400, "rateLimitType": "five_hour", "overageStatus": "rejected",
        "overageDisabledReason": "org_level_disabled", "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": 0.08, "resetsAt": 1792760400},
                           "seven_day": {"utilization": 0.75, "resetsAt": 1793200000}}}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.clock = [time.mktime((2026, 10, 23, 15, 0, 0, 0, 0, -1))]
        self.path = self.tmp / "usage.json"
        self.ledger = usage.Ledger(self.path, now=lambda: self.clock[0])

    def test_per_day_per_provider_and_since_start(self):
        self.ledger.add("claude", {"input": 1000, "output": 200, "cache_read": 30000, "cache_write": 500}, 0.0123)
        self.ledger.add("claude", {"input": 10, "output": 5}, 0.0001)
        self.ledger.add("deepseek", {"input": 70, "output": 9}, None)
        today = self.ledger.today()
        self.assertEqual(today["claude"], {"turns": 2, "input": 1010, "output": 205, "cache_read": 30000, "cache_write": 500,
                                           "web_search": 0, "read_aloud": 0, "cost_usd": 0.0124, "cost_cny": 0.0})
        self.assertEqual((today["deepseek"]["turns"], today["deepseek"]["cost_usd"]), (1, 0.0))
        self.assertEqual(self.ledger.since_start()["claude"]["turns"], 2)
        again = usage.Ledger(self.path, now=lambda: self.clock[0])  # read back from disk
        self.assertEqual(again.today(), today)
        self.assertEqual(again.since_start(), {})  # "since start" is this service run
        self.clock[0] += 91 * 86400  # three months on: old days are dropped
        again.add("claude", {"input": 1}, 0.0)
        self.assertEqual(list(json.loads(self.path.read_text("utf-8"))["days"]), [time.strftime("%Y-%m-%d", time.localtime(self.clock[0]))])

    def test_yuan_per_day_and_month(self):
        self.path.write_text(json.dumps({"days": {"2026-09-30": {"deepseek": {"turns": 1, "input": 5, "cost_cny": 9.0}},
                                                  "2026-10-01": {"deepseek": {"turns": 2, "input": 7, "output": 1, "cost_usd": 0.0}}}}), "utf-8")  # by an older version
        ledger = usage.Ledger(self.path, now=lambda: self.clock[0])
        ledger.add("deepseek", {"input": 70, "output": 9}, None, 0.0312)
        ledger.add("deepseek", {"input": 70, "output": 9}, None, 0.0001)
        ledger.add("openai", {"input": 3, "output": 1}, None, None)
        self.assertEqual((ledger.today()["deepseek"]["cost_cny"], ledger.today()["openai"]["cost_cny"]), (0.0313, 0.0))
        month = ledger.month()
        self.assertEqual((month["deepseek"]["turns"], month["deepseek"]["input"], month["deepseek"]["cost_cny"], month["openai"]["turns"]), (4, 147, 0.0313, 1))
        ledger.set_balance("deepseek", {"amount": 12.3, "currency": "CNY", "at": 1.0})
        ledger.tell_low("kimi", 1.5)
        again = usage.Ledger(self.path, now=lambda: self.clock[0])
        self.assertEqual((again.balances(), again.told_low("kimi"), again.told_low("deepseek")), ({"deepseek": {"amount": 12.3, "currency": "CNY", "at": 1.0}}, 1.5, None))
        again.tell_low("kimi", None)
        self.assertIsNone(again.told_low("kimi"))

    def test_session_baselines(self):
        self.assertIsNone(self.ledger.baseline("S1"))
        self.ledger.set_baseline("S1", {"models": {"m": {"cost": 2.0}}, "cost": 2.0})
        again = usage.Ledger(self.path, now=lambda: self.clock[0])
        self.assertEqual(again.baseline("S1")["cost"], 2.0)  # kept on disk with the day totals
        for i in range(usage.KEEP_BASELINES + 5):
            self.clock[0] += 1
            again.set_baseline(f"X{i}", {"models": {}, "cost": 0})
        self.assertIsNone(again.baseline("S1"))  # the oldest go first
        self.assertEqual(len(json.loads(self.path.read_text("utf-8"))["baselines"]), usage.KEEP_BASELINES)

    def test_limits_are_kept_and_written_whole(self):
        snap = usage.snapshot(INFO, self.clock[0])
        self.assertEqual(snap["windows"], {"five_hour": {"used": 0.08, "resets_at": 1792760400.0},
                                           "seven_day": {"used": 0.75, "resets_at": 1793200000.0}})
        self.assertEqual(snap["overage"], {"status": "rejected", "disabled_reason": "org_level_disabled", "in_use": False})
        self.assertEqual((snap["status"], snap["provider"]), ("allowed", "claude"))
        errors = []

        def hammer():
            try:
                for _ in range(50):
                    self.ledger.add("claude", {"input": 1}, 0.0)
                    self.ledger.set_limits("claude", snap)
            except Exception as e:
                errors.append(e)
        threads = [threading.Thread(target=hammer) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        data = json.loads(self.path.read_text("utf-8"))  # never half a file
        self.assertEqual((errors, data["limits"]["claude"]["status"]), ([], "allowed"))
        self.assertEqual(self.ledger.today()["claude"]["turns"], 200)
        self.assertFalse(list(self.tmp.glob("*.tmp")))


class WordsTests(unittest.TestCase):
    def test_numbers_resets_and_notices(self):
        self.assertEqual((usage.fmt_tokens(1200), usage.fmt_tokens(32000), usage.fmt_tokens(30000)), ("1200", "3.2 万", "3 万"))
        now = time.mktime((2026, 10, 23, 15, 0, 0, 0, 0, -1))
        at = time.mktime((2026, 10, 23, 18, 30, 0, 0, 0, -1))
        self.assertEqual(usage.fmt_reset(at, now), "18:30")
        self.assertEqual(usage.fmt_reset(at + 86400, now), "10月24日 18:30")
        self.assertEqual(usage.seconds(at * 1000), at)  # milliseconds folded
        warn = usage.snapshot({**INFO, "status": "allowed_warning", "unifiedWindows": {"five_hour": {"utilization": 0.9, "resetsAt": at}}}, now)
        self.assertEqual(usage.limit_notice(warn, now), "Claude 的 5 小时额度快用完了（已用 90%，18:30 重置）。")
        gone = usage.snapshot({**INFO, "status": "rejected", "unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": at}}}, now)
        self.assertEqual(usage.limit_notice(gone, now), "Claude 的额度用完了，18:30 重置。")

    def test_what_was_spent_in_words(self):
        names = {"claude": "Claude", "deepseek": "DeepSeek", "kimi": "Kimi"}
        self.assertEqual([usage.in_yuan(x) for x in (0, 0.004, 0.35, 8.2, 12, 130.456)], ["0 元", "不到 1 分钱", "0.35 元", "8.2 元", "12 元", "130.46 元"])
        d = lambda cny, usd=0.0: {"turns": 3, "input": 5, "output": 1, "cost_cny": cny, "cost_usd": usd}
        left = {"deepseek": {"amount": 12.3, "currency": "CNY"}, "kimi": {"problem": "连不上"}}
        self.assertEqual(usage.spent_words({"deepseek": d(0.352)}, {"deepseek": d(8.2)}, 0.12, left, names),
                         "今天花了 0.35 元，这个月 8.2 元，这个对话 0.12 元。DeepSeek 余额 12.3 元。Kimi 的余额没查到，连不上。")
        self.assertEqual(usage.spent_words({"deepseek": d(0.352)}, {"deepseek": d(0.352)}, 0.352, {}, names), "今天花了 0.35 元。")
        self.assertEqual(usage.spent_words({}, {"deepseek": d(8.2)}, 0.0, {}, names), "今天花了 0 元，这个月 8.2 元。")
        self.assertEqual(usage.spent_words({"claude": d(0, 1.204)}, {"claude": d(0, 3)}, 0.0, {}, names), "Claude 今天按标价算 1.20 美元。")
        self.assertEqual(usage.spent_words({"openai": d(0)}, {"openai": d(0)}, 0.0, {}, names), "花了多少在服务商的官网上看。")
        self.assertEqual(usage.spent_words({}, {}, 0.0, {"kimi": {"amount": 3, "currency": "USD"}}, names), "还没有花费记录。Kimi 余额 3.00 美元。")
        self.assertEqual(usage.summary({"deepseek": {**d(0.352), "cache_read": 0, "cache_write": 0}}, {}, names, time.time()),
                         "今天用了 3 轮，输入 5、输出 1 token，约 0.35 元。")
        self.assertEqual(usage.summary({"deepseek": {**d(1.2), "read_aloud": 1200}}, {}, names, time.time()),
                         "今天用了 3 轮，输入 5、输出 1 token，朗读 1200 字，约 1.2 元。")

    def test_the_spoken_summary(self):
        now = time.time()
        names = {"claude": "Claude", "deepseek": "DeepSeek"}
        today = {"claude": {"turns": 4, "input": 32000, "output": 1200, "cache_read": 0, "cache_write": 0, "cost_usd": 0.1}}
        limits = {"claude": usage.snapshot(INFO, now)}
        self.assertEqual(usage.summary(today, limits, names, now),
                         "Claude 这周额度用了 75%，5 小时窗口用了 8%。今天用了 4 轮，输入 3.2 万、输出 1200 token。")
        both = {**today, "deepseek": {"turns": 1, "input": 500, "output": 80, "cache_read": 0, "cache_write": 0, "cost_usd": 0}}
        self.assertEqual(usage.summary(both, {}, names, now),
                         "Claude今天用了 4 轮，输入 3.2 万、输出 1200 token。DeepSeek今天用了 1 轮，输入 500、输出 80 token。")
        self.assertEqual(usage.summary({}, {}, names, now), "今天还没有用量记录。")
        cached = {"claude": {"turns": 2, "input": 20, "output": 131, "cache_read": 90000, "cache_write": 12000, "cost_usd": 0}}
        self.assertEqual(usage.summary(cached, {}, names, now), "今天用了 2 轮，输入 10.2 万（多是缓存）、输出 131 token。")
