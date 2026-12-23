"""What DeepSeek and Kimi take for an answer, and what is left on the account.

The prices are the published ones, read on 2026-12-24. They hold at the vendor's own address; at another one
([providers.<id>] base_url) nothing is said about money, unless [providers.<id>] price = [read, read from the cache,
written] gives yuan per million tokens. Balances are asked of the vendor with the key the user gave, now and then."""
from __future__ import annotations

import datetime
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlsplit

from . import access, native_api, testing, usage
from .config import Config

log = logging.getLogger(__name__)

# yuan per million tokens: read, read from the vendor's cache, written
# api-docs.deepseek.com/zh-cn/quick_start/pricing, platform.kimi.com/docs/pricing/chat
PRICES: dict[str, dict[str, tuple[float, float, float]]] = {
    "deepseek": {"deepseek-flash": (1, 0.02, 4), "deepseek-v4-flash": (1, 0.02, 4), "deepseek-v4-pro": (4.5, 0.15, 13.5)},
    "kimi": {"kimi-k3": (20, 2, 100), "kimi-k3.1-pro": (13, 1.3, 68), "kimi-k3.1-pro-highspeed": (26, 1.3, 136), "kimi-k3.2-flash": (2, 0.04, 8)},
}
# Reading aloud, yuan per 10 000 characters, a Chinese one counted twice (api-docs.deepseek.com/zh-cn/guides/tts; half the
# list price of 3 at the moment).
READING = {"deepseek": 1.5}
BEIJING = datetime.timezone(datetime.timedelta(hours=8))
# DeepSeek takes double from 9 to 12 and from 14 to 18 in Beijing, Monday to Friday, not on the days the country has off:
# the weekdays among them (国办发明电〔2026〕10号), and for a year that is not here the ones that never move.
DAYS_OFF = {2027: "0101 0205 0208 0209 0210 0211 0212 0405 0503 0504 0505 0609 0915 1001 1004 1005 1006 1007"}
DAYS_OFF_ALWAYS = "0101 0501 0502 1001 1002 1003"
BALANCES = {"api.deepseek.com": "/user/balance", "api.moonshot.cn": "/v1/users/me/balance", "api.moonshot.ai": "/v1/users/me/balance"}
TOP_UP = {"api.deepseek.com": "https://platform.deepseek.com/top_up", "api.moonshot.cn": "https://platform.kimi.com/console/account"}
ASK_S = 8.0
LOW = 2.0  # yuan: from here on the user is told


def dear_until(at: float) -> int:
    """The hour at which DeepSeek's dear hours end, when it is in them; else 0."""
    t = datetime.datetime.fromtimestamp(at, BEIJING)
    if t.weekday() > 4 or t.strftime("%m%d") in DAYS_OFF.get(t.year, DAYS_OFF_ALWAYS).split():
        return 0
    return 12 if 9 <= t.hour < 12 else 18 if 14 <= t.hour < 18 else 0


def reading(provider: str, text: str) -> float:
    """Yuan for having this read aloud; 0 where that is not known."""
    return (len(text) + len(re.findall("[\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]", text))) * READING.get(provider, 0) / 1e4


def reading_words(provider: str) -> str:
    """"每千字约 0.3 元"."""
    return f"每千字约 {usage.in_yuan(READING[provider] / 5)}" if provider in READING else ""


def site(provider: str, cfg: Config | None) -> str:
    """Where the requests go, "" when not by https."""
    u = urlsplit(native_api.chat_url(provider, cfg))
    return (u.hostname or "") if u.scheme == "https" else ""


def price(provider: str, model: str, cfg: Config | None = None, at: float | None = None) -> tuple[float, float, float] | None:
    """Yuan per million tokens (read, read from the cache, written) at this moment; None: not known."""
    own = ((getattr(cfg, "providers", None) or {}).get(provider) or {}).get("price")
    if isinstance(own, (list, tuple)) and len(own) == 3 and all(isinstance(x, (int, float)) and x >= 0 for x in own):
        return float(own[0]), float(own[1]), float(own[2])
    m, table = native_api.chat_model(model).lower(), PRICES.get(provider, {})
    name = max((k for k in table if m == k or m.startswith(k + "-")), key=len, default="")
    if not name or site(provider, cfg) not in ("api.deepseek.com", "api.moonshot.cn"):
        return None
    times = 2 if provider == "deepseek" and dear_until(time.time() if at is None else at) else 1
    read, cached, written = table[name]
    return read * times, cached * times, written * times


def cost(provider: str, model: str, used: dict[str, int], cfg: Config | None = None, at: float | None = None) -> float | None:
    """Yuan for one request; None when its price is not known."""
    p = price(provider, model, cfg, at)
    if p is None:
        return None
    n = {k: int(used.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write")}
    return ((n["input"] + n["cache_write"]) * p[0] + n["cache_read"] * p[1] + n["output"] * p[2]) / 1e6


# ---------- what is left ----------

def can_ask(provider: str, cfg: Config | None = None) -> bool:
    """Is there a key, and somebody at its address who tells what is left?"""
    return provider in PRICES and site(provider, cfg) in BALANCES and bool(access.provider_key(provider))


def top_up(provider: str, cfg: Config | None = None) -> str:
    """The page where money goes onto the account."""
    return TOP_UP.get(site(provider, cfg), "")


def ask(provider: str, cfg: Config | None = None) -> dict[str, Any]:
    """{"amount", "currency"} from the vendor. Raises OSError or ValueError."""
    if testing.under_test_runner():
        raise OSError(testing.REFUSAL)
    host = site(provider, cfg)
    req = urllib.request.Request(f"https://{host}{BALANCES[host]}", headers={
        "Authorization": f"Bearer {access.provider_key(provider)}", "Accept": "application/json"})
    with urllib.request.build_opener().open(req, timeout=ASK_S) as resp:
        return left(json.loads(resp.read(65_536)), host)


def left(d: Any, host: str) -> dict[str, Any]:
    """The amount out of the vendor's answer."""
    try:
        if host == "api.deepseek.com":
            all_of_it = d["balance_infos"]
            one = next((b for b in all_of_it if b.get("currency") == "CNY"), None) or all_of_it[0]
            return {"amount": float(one["total_balance"]), "currency": str(one["currency"])}
        return {"amount": float(d["data"]["available_balance"]), "currency": "USD" if host.endswith(".ai") else "CNY"}
    except (KeyError, IndexError, TypeError) as e:
        raise ValueError(f"no balance in the answer: {str(d)[:200]}") from e


def _why(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return "key 无效" if e.code == 401 else f"对方回了 {e.code}"
    return "没看懂对方的回答" if isinstance(e, ValueError) else "连不上"


class Balances:
    """The latest answer per vendor: {"amount", "currency", "at"}, with a "problem" when the vendor did not answer since;
    kept in the ledger, so that the last one is there before a new one has come. changed(provider): it has come."""

    def __init__(self, cfg: Config, ledger: Any, changed: Callable[[str], None], now: Callable[[], float] = time.time,
                 asked: Callable[[str, Config], dict] | None = None):
        self.cfg, self.ledger, self.changed, self.now, self.ask = cfg, ledger, changed, now, asked or ask
        self.lock = threading.Lock()
        self.asking: dict[str, threading.Lock] = {p: threading.Lock() for p in PRICES}
        self.tried: dict[str, float] = {}

    def known(self) -> dict[str, dict]:
        """For the vendors that can be asked: the latest answer, {} while there is none."""
        kept = self.ledger.balances()
        return {p: kept.get(p) or {} for p in PRICES if can_ask(p, self.cfg)}

    def get(self, provider: str, older: float = 60.0) -> dict:
        """Asked again when the last time is longer ago than this. {} for a vendor that cannot be asked."""
        if provider not in PRICES or not can_ask(provider, self.cfg):
            return {}
        with self.asking[provider]:
            if self.now() - self.tried.get(provider, -1e12) < older:
                return self.ledger.balances().get(provider) or {}
            self.tried[provider] = self.now()
            try:
                got = {**self.ask(provider, self.cfg), "at": self.now()}
            except (OSError, ValueError) as e:
                log.warning("%s: no balance: %s", provider, e)
                got = {**(self.ledger.balances().get(provider) or {}), "problem": _why(e)}
            self.ledger.set_balance(provider, got)
        self.changed(provider)
        return got

    def all(self, older: float = 60.0) -> dict[str, dict]:
        """Every vendor's, asked at the same time."""
        known = self.known()
        for p in known:
            self.soon(p, older)
        return {p: self.get(p, older) for p in known}

    def soon(self, provider: str, older: float = 60.0) -> None:
        """The same, without waiting for it."""
        if self.ask is ask and testing.under_test_runner():
            return
        if provider in PRICES and self.now() - self.tried.get(provider, -1e12) >= older:
            threading.Thread(target=self.get, args=(provider, older), daemon=True, name=f"balance-{provider}").start()

    def forget(self, provider: str) -> None:
        """The key was changed or taken out: what is known is another account's."""
        if provider in PRICES:
            self.tried.pop(provider, None)
            self.ledger.set_balance(provider, {})
            self.ledger.tell_low(provider, None)

    def low(self, provider: str) -> str:
        """Said once when the money runs out, and again when it is down to half of that; "" otherwise."""
        b = self.ledger.balances().get(provider) or {}
        if b.get("currency") != "CNY" or "amount" not in b:
            return ""
        with self.lock:
            told = self.ledger.told_low(provider)
            if b["amount"] >= LOW:
                if told is not None:
                    self.ledger.tell_low(provider, None)
                return ""
            if told is not None and (told <= 0 or b["amount"] > told / 2):
                return ""
            self.ledger.tell_low(provider, b["amount"])
        name = access.vendor(provider, self.cfg)
        return f"{name} 的余额用完了。" if b["amount"] <= 0 else f"{name} 的余额只剩 {usage.in_yuan(b['amount'])}。"
