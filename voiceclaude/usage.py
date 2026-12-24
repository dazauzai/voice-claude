"""Token use, what it cost and the latest quota snapshot, kept in ~/.voice-claude/usage.json.

Per day and per provider: turns, input / output / cache-read / cache-write tokens; for Claude the cost Claude Code
reports in dollars (list prices; with a subscription it is what the tokens would cost, not a bill), for DeepSeek and Kimi
the cost in yuan (money.py). About 90 days are kept, plus the latest rate-limit snapshot and account balance per
provider. Written whole or not at all, under a lock (two threads saving at once once left lines.json unreadable)."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable

from . import files

log = logging.getLogger(__name__)

KEEP_DAYS = 90
KEPT = ("days", "limits", "baselines", "balances", "told_low")
FIELDS = ("input", "output", "cache_read", "cache_write", "web_search", "read_aloud")
IN_YUAN = ("deepseek", "kimi")  # their price is known (money.py), or nothing is said about it
KEEP_BASELINES = 300  # sessions whose last running totals are kept (a resumed one must not count its old spend again)


def empty() -> dict:
    return {"turns": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "web_search": 0, "read_aloud": 0, "cost_usd": 0.0, "cost_cny": 0.0}


def _add(bucket: dict, more: dict) -> None:
    bucket["turns"] = int(bucket.get("turns") or 0) + int(more.get("turns") or 0)
    for k in FIELDS:
        bucket[k] = int(bucket.get(k) or 0) + int(more.get(k) or 0)
    for k in ("cost_usd", "cost_cny"):
        if k in bucket and k in more:
            bucket[k] = round(float(bucket[k] or 0) + float(more[k] or 0), 6)
        else:  # of a part of it nobody knows what it cost (an older version did not count): nor of the whole
            bucket.pop(k, None)


class Ledger:
    def __init__(self, path: Path, now: Callable[[], float] = time.time):
        self.path, self.now = path, now
        self.lock = threading.Lock()
        self.data = self._load()
        self.session: dict[str, dict] = {}  # since this service started

    def _load(self) -> dict:
        try:
            d = json.loads(files.read_text(self.path))
            if isinstance(d, dict):
                return {k: dict(d.get(k) or {}) for k in KEPT}
        except (OSError, ValueError):
            pass
        return {k: {} for k in KEPT}

    def _day(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.now()))

    def _save(self) -> None:
        try:
            files.write_json(self.path, self.data)
        except OSError:
            log.exception("could not save usage.json")

    def add(self, provider: str, tokens: dict, cost_usd: float | None, cost_cny: float | None = None) -> None:
        more = {**tokens, "turns": 1, "cost_usd": cost_usd, "cost_cny": cost_cny}
        if cost_cny is None and provider in IN_YUAN:  # at another address, or a model whose price is not known
            del more["cost_cny"]
        self._put(provider, more)

    def add_reading(self, provider: str, chars: int, cost_cny: float) -> None:
        """So many characters were read aloud by this vendor's voice."""
        self._put(provider, {"read_aloud": chars, "cost_usd": 0.0, "cost_cny": cost_cny})

    def _put(self, provider: str, more: dict) -> None:
        with self.lock:
            day = self.data["days"].setdefault(self._day(), {})
            for bucket in (day.setdefault(provider, empty()), self.session.setdefault(provider, empty())):
                _add(bucket, more)
            cutoff = time.strftime("%Y-%m-%d", time.localtime(self.now() - KEEP_DAYS * 86400))
            for old in [d for d in self.data["days"] if d < cutoff]:
                del self.data["days"][old]
            self._save()

    def set_baseline(self, session_id: str, baseline: dict) -> None:
        """A session's last running totals (Claude Code's modelUsage / total_cost_usd), for when it is resumed."""
        if not session_id or not isinstance(baseline, dict):
            return
        with self.lock:
            b = self.data.setdefault("baselines", {})
            b[session_id] = {**baseline, "time": self.now()}
            for old in sorted(b, key=lambda s: b[s].get("time", 0))[:-KEEP_BASELINES]:
                del b[old]
            self._save()

    def baseline(self, session_id: str) -> dict | None:
        with self.lock:
            b = self.data.get("baselines", {}).get(session_id)
            return json.loads(json.dumps(b)) if b else None

    def set_limits(self, provider: str, snapshot: dict) -> None:
        with self.lock:
            self.data["limits"][provider] = snapshot
            self._save()

    def today(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.data["days"].get(self._day(), {})))

    def month(self) -> dict:
        """The calendar month so far."""
        with self.lock:
            out: dict[str, dict] = {}
            for day, per in self.data["days"].items():
                if day[:7] == self._day()[:7]:
                    for provider, bucket in per.items():
                        _add(out.setdefault(provider, empty()), bucket)
            return out

    def balances(self) -> dict[str, dict]:
        with self.lock:
            return json.loads(json.dumps(self.data["balances"]))

    def set_balance(self, provider: str, known: dict) -> None:
        with self.lock:
            self.data["balances"][provider] = known
            self._save()

    def told_low(self, provider: str) -> float | None:
        """The balance at which the user was last told that it runs out."""
        with self.lock:
            return self.data["told_low"].get(provider)

    def tell_low(self, provider: str, amount: float | None) -> None:
        with self.lock:
            self.data["told_low"].pop(provider, None)
            if amount is not None:
                self.data["told_low"][provider] = amount
            self._save()

    def since_start(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.session))

    def limits(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.data["limits"]))


# ---------- words ----------

WINDOW_NAMES = {"five_hour": "5 小时", "seven_day": "这周", "seven_day_opus": "这周 Opus", "seven_day_sonnet": "这周 Sonnet",
                "overage": "超额"}


def fmt_tokens(n: int) -> str:
    return f"{n / 10000:.1f} 万".replace(".0 万", " 万") if n >= 10000 else str(n)


def in_yuan(amount: float) -> str:
    """0.352 -> "0.35 元", 8.2 -> "8.2 元", 0.003 -> "不到 1 分钱"."""
    return "不到 1 分钱" if 0 < amount < 0.01 else f"{amount:.2f}".rstrip("0").rstrip(".") + " 元"


def worth(b: dict) -> float:
    """A balance in yuan, dollars at a rough 7: to compare two of them, and to see when little is left."""
    return float(b["amount"]) * (1 if b.get("currency") == "CNY" else 7)


def amount_words(b: dict) -> str:
    return in_yuan(b["amount"]) if b.get("currency") == "CNY" else f"{b['amount']:.2f} 美元"


OLD_S = 1500.0  # a balance is asked again after twenty minutes: one from before that is told with its time


def fmt_reset(epoch: float | None, now: float) -> str:
    if not epoch:
        return ""
    t, today = time.localtime(epoch), time.localtime(now)
    if (t.tm_year, t.tm_yday) == (today.tm_year, today.tm_yday):
        return time.strftime("%H:%M", t)
    return f"{t.tm_mon}月{t.tm_mday}日 {time.strftime('%H:%M', t)}"


def seconds(v) -> float | None:
    """resetsAt as Unix seconds (milliseconds are folded)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v / 1000 if v > 1e12 else v


def snapshot(info: dict, now: float) -> dict:
    """Claude Code's rate_limit_info as the "limits" event: status, every window it sends (used fraction, reset
    time) and the overage state."""
    windows = {}
    for name, w in (info.get("unifiedWindows") or {}).items():
        if isinstance(w, dict):
            windows[str(name)] = {"used": w.get("utilization"), "resets_at": seconds(w.get("resetsAt"))}
    kind = info.get("rateLimitType")
    if kind and kind not in windows and info.get("utilization") is not None:
        windows[kind] = {"used": info.get("utilization"), "resets_at": seconds(info.get("resetsAt"))}
    return {"provider": "claude", "status": info.get("status") or "", "type": kind or "",
            "resets_at": seconds(info.get("resetsAt")), "windows": windows,
            "overage": {"status": info.get("overageStatus"), "disabled_reason": info.get("overageDisabledReason"),
                        "in_use": bool(info.get("isUsingOverage"))},
            "time": now}


def limit_notice(snap: dict, now: float) -> str:
    """Said out loud when the status turns to allowed_warning or rejected."""
    w = snap["windows"].get(snap["type"]) or {}
    when = fmt_reset(w.get("resets_at") or snap.get("resets_at"), now)
    if snap["status"] == "rejected":
        return f"Claude 的额度用完了{'，' + when + ' 重置' if when else ''}。"
    name = WINDOW_NAMES.get(snap["type"], "")
    used = f"已用 {round(float(w['used']) * 100)}%" if w.get("used") is not None else ""
    detail = "，".join(x for x in (used, f"{when} 重置" if when else "") if x)
    return f"Claude 的{' ' + name if name else ''}额度快用完了{'（' + detail + '）' if detail else ''}。"


def summary(today: dict, limits: dict, names: dict[str, str], now: float) -> str:
    """The spoken answer to 用量怎么样: Claude's quota windows if known, then today's tokens per provider."""
    parts = []
    snap = limits.get("claude")
    if snap and snap.get("windows"):
        order = sorted(snap["windows"], key=lambda k: (k != "seven_day", k != "five_hour", k))
        said = [f"{WINDOW_NAMES.get(k, k)}{'额度' if k == 'seven_day' else '窗口' if k == 'five_hour' else '额度'}用了 "
                f"{round(float(w['used']) * 100)}%" for k in order for w in [snap["windows"][k]] if w.get("used") is not None]
        if said:
            parts.append("Claude " + "，".join(said) + "。")
    used = [(p, t) for p, t in today.items() if t.get("turns")]
    for p, t in used:
        who = "" if len(used) == 1 else names.get(p, p)
        cache = int(t.get("cache_read") or 0) + int(t.get("cache_write") or 0)
        inp = int(t["input"]) + cache  # what went in, as the window shows it (the cache is most of it on long chats)
        mostly = "（多是缓存）" if cache * 2 > inp else ""
        cost = f"，约 {in_yuan(t['cost_cny'])}".replace("约 不到", "不到") if t.get("cost_cny") else ""
        read = f"，朗读 {fmt_tokens(int(t['read_aloud']))} 字" if t.get("read_aloud") else ""
        parts.append(f"{who}今天用了 {t['turns']} 轮，输入 {fmt_tokens(inp)}{mostly}、输出 {fmt_tokens(int(t['output']))} token{read}{cost}。")
    return "".join(parts) or "今天还没有用量记录。"


def asked_words(b: dict, when: str) -> str:
    """"昨天 09:42 查的，现在连不上", for an amount that the vendor has not told just now."""
    why = str(b.get("problem") or "")
    return f"{when} 查的" + (f"，现在{' ' if why[0].isascii() else ''}{why}" if why else "")


def left_words(balances: dict[str, dict], names: dict[str, str], now: float) -> str:
    """"DeepSeek 余额 12.3 元。" for every account that was asked; with the time when that is a while ago."""
    out = []
    for p, b in balances.items():
        if "amount" in b:
            old = b.get("problem") or now - float(b.get("at") or now) > OLD_S
            out.append(f"{names.get(p, p)} 余额 {amount_words(b)}{'（' + asked_words(b, fmt_reset(b['at'], now)) + '）' if old and b.get('at') else ''}。")
        elif b.get("problem"):
            out.append(f"{names.get(p, p)} 的余额没查到，{b['problem']}。")
    return "".join(out)


def _yuan(per: dict) -> float | None:
    """What a day or a month has cost; None when a part of that is not known."""
    if any("cost_cny" not in t for p, t in per.items() if p in IN_YUAN):
        return None
    return sum(float(t.get("cost_cny") or 0) for t in per.values())


def spent_words(today: dict, month: dict, chat_cny: float, balances: dict[str, dict], names: dict[str, str], now: float, plan: bool = False) -> str:
    """The spoken answer to 花了多少钱: today, this month, this conversation, and what is left. plan: Claude is on a
    subscription, so its dollars are nothing that is paid."""
    said, day, whole = [], _yuan(today), _yuan(month)
    if day is not None and (day or whole or chat_cny):
        said.append(f"今天花了 {in_yuan(day)}")
    if whole is not None and whole - (day or 0) >= 0.01:
        said.append(f"这个月 {in_yuan(whole)}")
    if chat_cny and (day is None or abs(day - chat_cny) >= 0.01):
        said.append(f"这个对话{'' if said else '花了'} {in_yuan(chat_cny)}")
    if said:
        said[0] = "AI " + said[0]  # (it may have been meant as a question about something else)
    if dollars := sum(float(t.get("cost_usd") or 0) for t in today.values()):
        said.append("Claude 用的是订阅，不另外扣钱" if plan else f"Claude 今天按标价算 {dollars:.2f} 美元")
    if not said and any(t.get("turns") for t in month.values()):
        said.append("花了多少在服务商的官网上看")
    return ("，".join(said) + "。" if said else "还没有花费记录。") + left_words(balances, names, now)
