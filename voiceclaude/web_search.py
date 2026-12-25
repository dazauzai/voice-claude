"""Web search and page reading, with the standard library only.

Used directly by NativeSession (DeepSeek / Kimi / OpenAI API key) and via mcp_server.py, so that no engine depends on the search of its
vendor. [search] provider in config.toml picks one of these; "auto" asks them one after the other until one has an answer:
1. Bocha (https://open.bochaai.com), when it has a key.
2. Bing China (https://cn.bing.com/search) and Baidu (https://www.baidu.com/s): the pages people get. Both may turn a program away, Baidu
   with a check that a person has to pass, Bing without a word: with nothing, or with ten results of something else. That is
   respected, and noticed: what has nothing to do with the question is not taken for an answer.
3. Parallel (https://docs.parallel.ai/integrations/mcp/quickstart), which is open to agents without a key or an account, a few questions at a time.
Nothing found is never told as "there is nothing": the model hears who was asked, what came of it, and what is left to do.
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import logging
import queue
import re
import socket
import string
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Callable

from . import access, mcp_links, pdf, testing
from .mcp_client import GONE, SILENT, Lost, McpError, Stopped

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 10.0
MAX_PAGE_BYTES = 3 * 1024 * 1024  # of a page; the rest is not read
MAX_PDF_BYTES = 40 * 1024 * 1024
PAGE_S, PDF_S = 20.0, 100.0  # for one page, for one PDF, from its first word on
FETCH_S, ENGINE_S = 120.0, 12.0  # for the whole of it, whatever comes in between; for what one engine has to say
PROVIDER_NAMES = {"auto": "自动", "bing_cn": "Bing 中国", "baidu": "百度", "parallel": "Parallel（国外）", "bocha": "博查"}
AUTO = ("bocha", "bing_cn", "baidu", "parallel")  # who is asked, in this order
PARALLEL = "https://mcp.parallel.ai/mcp"
REST_S = 1800.0  # who had nothing of use is asked after the others for so long
REFUSED_S = 300.0  # who has said no is not asked at all for so long
SNIPPET_CHARS = 600  # of Parallel's excerpts: often the answer is in them
A_CHECK = "要先做人工验证，程序做不了"
NOTHING = "没有找到相关的网页"
CUT_OFF = "（这个网站太慢，后面的没有收到）"
LOCAL_ADDRESS = "本机和局域网的地址不从这里读，用命令行"
FAKE_IPS = ipaddress.ip_network("198.18.0.0/15")  # what a proxy program's DNS answers for every site (Clash and the like)


class LocalAddress(OSError):
    """The page would come from this computer or its network: nothing a web page's text may lead the model to."""

    def __init__(self):
        super().__init__(LOCAL_ADDRESS)


def is_local(address: str) -> bool:
    name = urllib.parse.unquote(address).split("%")[0].strip("[]").rstrip(".").lower()
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        try:
            ip = ipaddress.ip_address(socket.inet_aton(name))  # 127.1 and 0x7f.0.0.1 are addresses too
        except (OSError, ValueError):
            return name == "localhost" or name.endswith((".localhost", ".local", ".internal")) or "." not in name
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return not ip.is_global and not (ip.version == 4 and ip in FAKE_IPS)


class _HTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _refuse_local(self)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _refuse_local(self)


def _refuse_local(conn) -> None:
    """The address really connected to, so a name that points home is caught too. Through a proxy it is the proxy's."""
    if not conn._tunnel_host and is_local(conn.sock.getpeername()[0]):
        conn.close()
        raise LocalAddress


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        if is_local(urllib.parse.urlsplit(req.full_url).hostname or ""):
            raise LocalAddress
        return self.do_open(http.client.HTTPConnection if req.has_proxy() else _HTTP, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        if is_local(urllib.parse.urlsplit(req.full_url).hostname or ""):
            raise LocalAddress
        return self.do_open(_HTTPS, req, context=self._context)


class _NoFTP(urllib.request.FTPHandler):
    """A page may send us on to ftp://, past all of the above."""

    def ftp_open(self, req):
        raise ValueError("不是网页（ftp）")


def _decode(raw: bytes, charset: str | None) -> str:
    """By the header, else by the page's own <meta charset>, else UTF-8 (many Chinese pages are still GBK)."""
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?\s*([\w-]+)", raw[:4096], re.I)
        charset = m.group(1).decode("ascii") if m else "utf-8"
    if charset.lower() in ("gb2312", "gbk"):
        charset = "gb18030"  # their superset
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    source: str = ""

    def __post_init__(self):
        self.url = re.sub(r"\s+", "%20", self.url.strip())  # (stays in its own line of the list)

    def as_dict(self) -> dict:
        return asdict(self)


class _Pdf(Exception):
    """The address leads to a PDF: here are its bytes."""


def _heard(do: Callable, stop: threading.Event | None, seconds: float):
    """What do() comes to. A site that says nothing holds up neither the user's stop nor the end of the time."""
    came: queue.SimpleQueue = queue.SimpleQueue()

    def run():
        try:
            came.put((do(), None))
        except Exception as e:
            came.put((None, e))
    threading.Thread(target=run, daemon=True, name="web").start()
    until = time.monotonic() + seconds
    while True:
        try:
            got, wrong = came.get(timeout=0.1)
            break
        except queue.Empty:
            if stop is not None and stop.is_set():
                raise Stopped("已停止") from None
            if time.monotonic() > until:
                raise TimeoutError from None
    if wrong is not None:
        raise wrong
    return got


def _in_time(resp, limit: int, seconds: float) -> tuple[bytes, bool]:
    """(what has come in time, is it all): on a slow line the first part of a page is better than none."""
    got, until = bytearray(), time.monotonic() + seconds
    try:
        while len(got) < limit:
            if time.monotonic() > until:
                return bytes(got), False
            if not (piece := resp.read1(65_536)):
                break
            got += piece
    except (OSError, http.client.HTTPException):
        if not got:
            raise
        return bytes(got), False
    return bytes(got[:limit]), True


def _on_the_wire(url: str) -> str:
    """https://zh.wikipedia.org/wiki/韶山, as people write it, in the letters a request may be made of."""
    parts = urllib.parse.urlsplit(url)
    if not parts.netloc.isascii():
        user, at, place = parts.netloc.rpartition("@")
        name, colon, port = place.partition(":")
        parts = parts._replace(netloc=user + at + name.encode("idna").decode("ascii") + colon + port)
    return urllib.parse.quote(urllib.parse.urlunsplit(parts), safe=string.punctuation)


def _http_get(url: str, timeout: float = DEFAULT_TIMEOUT, headers: dict[str, str] | None = None) -> str:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(_on_the_wire(url), headers=hdrs, method="GET")
    with urllib.request.build_opener(_HTTPHandler, _HTTPSHandler, _NoFTP).open(req, timeout=timeout) as resp:
        kind = resp.headers.get_content_type()
        if kind in ("application/pdf", "application/octet-stream", "application/x-pdf", "binary/octet-stream"):
            raw, whole = _in_time(resp, MAX_PDF_BYTES, PDF_S)
            if raw[:5] == b"%PDF-":
                raise _Pdf(raw) if whole else TimeoutError
        if not kind.startswith("text/") and not kind.endswith(("json", "xml")):
            raise ValueError(f"不是网页（{kind}）")
        raw, whole = _in_time(resp, MAX_PAGE_BYTES, PAGE_S)
        return _decode(raw, resp.headers.get_content_charset()) + ("" if whole else CUT_OFF)


def _http_post_json(url: str, payload: dict, headers: dict[str, str] | None = None,
                    timeout: float = DEFAULT_TIMEOUT) -> dict:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    hdrs = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=hdrs, method="POST")
    with access.opener().open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


class _BingParser(HTMLParser):
    """Parse organic search cards (<li class="b_algo">) from cn.bing.com/search HTML."""

    def __init__(self):
        super().__init__()
        self.results: list[SearchResult] = []
        self._in_algo = False
        self._algo_depth = 0
        self._in_h2 = False
        self._in_a = False
        self._in_snippet = False
        self._cur_title: list[str] = []
        self._cur_url = ""
        self._cur_snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr = dict(attrs)
        cls = (attr.get("class") or "").split()
        if tag == "li" and "b_algo" in cls:
            self._in_algo = True
            self._algo_depth = 1
            self._cur_title, self._cur_url, self._cur_snippet = [], "", []
            return
        if not self._in_algo:
            return
        if tag == "li":
            self._algo_depth += 1
        elif tag == "h2":
            self._in_h2 = True
        elif tag == "a" and self._in_h2 and not self._cur_url:
            self._in_a = True
            self._cur_url = attr.get("href") or ""
        elif tag in ("p", "div") and (
            "b_caption" in cls or "b_lineclamp2" in cls or "b_lineclamp3" in cls or "b_lineclamp4" in cls
        ):
            self._in_snippet = True
        elif tag == "p" and self._cur_url and not self._cur_snippet:
            self._in_snippet = True

    def handle_endtag(self, tag: str):
        if not self._in_algo:
            return
        if tag == "a" and self._in_a:
            self._in_a = False
        elif tag == "h2" and self._in_h2:
            self._in_h2 = False
        elif tag == "p" and self._in_snippet:
            self._in_snippet = False
        elif tag == "li":
            self._algo_depth -= 1
            if self._algo_depth <= 0:
                title = _clean_text("".join(self._cur_title))
                snippet = _clean_text("".join(self._cur_snippet))
                if title and self._cur_url.startswith("http"):
                    self.results.append(SearchResult(title=title, url=self._cur_url, snippet=snippet, source="bing_cn"))
                self._in_algo = False
                self._in_snippet = False

    def handle_data(self, data: str):
        if self._in_a:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)


def parse_bing_html(body: str, limit: int = 5) -> list[SearchResult]:
    parser = _BingParser()
    parser.feed(body)
    return parser.results[:limit]


def parse_baidu_html(body: str, limit: int = 5) -> list[SearchResult]:
    """Regex-based lightweight parser for Baidu result blocks (<h3 class="..."><a href="...">title</a></h3>)."""
    results: list[SearchResult] = []
    for m in re.finditer(r"<h3[^>]*>\s*<a[^>]+href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>\s*</h3>", body, re.S | re.I):
        url = html.unescape(m.group(1)).strip()
        title = _clean_text(re.sub(r"<[^>]+>", "", m.group(2)))
        if not title or not url.startswith("http"):
            continue
        # Grab a short snippet right after the </h3> block
        tail = body[m.end():m.end() + 1200]
        snip_m = re.search(r"<span[^>]*class=[\"'][^\"']*(?:content-right|c-font-normal)[^\"']*[\"'][^>]*>(.*?)</span>", tail, re.S | re.I)
        snippet = _clean_text(re.sub(r"<[^>]+>", "", snip_m.group(1))) if snip_m else ""
        results.append(SearchResult(title=title, url=url, snippet=snippet[:240], source="baidu"))
        if len(results) >= limit:
            break
    return results


class _PageTextParser(HTMLParser):
    """Strip scripts/styles and extract clean readable text from an HTML page."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "nav", "footer"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
            self._chunks.append("\n")

    def handle_endtag(self, tag: str):
        if tag.lower() in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str):
        if self._skip_depth == 0:
            s = data.strip()
            if s:
                self._chunks.append(s + " ")

    def text(self) -> str:
        raw = html.unescape("".join(self._chunks))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


def extract_page_text(html_body: str, max_chars: int = 6000) -> str:
    parser = _PageTextParser()
    parser.feed(html_body)
    text = parser.text()
    if len(text) > max_chars:
        return text[:max_chars] + "\n…（内容已截断）"
    return text


class NoUse(Exception):
    """It has answered, and not the question. In words that can follow its name; `found` is what it gave instead."""

    def __init__(self, why: str, found: list[SearchResult] | None = None):
        super().__init__(why)
        self.found = found or []


_CHECK = re.compile(r"<title>[^<]{0,40}(?:安全验证|验证码|人机验证|滑动验证|captcha|just a moment)[^<]{0,40}</title>", re.I)


def for_a_person(body: str) -> bool:
    """A page that a person has to click through before the real one comes. It is left alone."""
    return bool(_CHECK.search(body[:20_000])) and len(extract_page_text(body, max_chars=500)) < 500


# What says nothing of what a question is about. Dates belong to it: Bing puts one before every text.
_SMALL = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)\s*年?|(?<!\d)\d{1,2}月(?:\d{1,2}[日号])?|"
                    "怎么办|怎么样|怎么|怎样|如何|为什么|为何|什么|意思|多少|多久|多大|多高|多长|多远|多重|哪里|哪儿|哪个|哪些|哪家|请问|可以|能不能|是不是|有没有|"
                    "一下|一个|一点|一些|需要|大概|最新|最近|今天|现在|目前|官方网站|官网|[的了吗呢吧啊在是有和与及或到把被给让用我你他她它这那要会能做去想谁哪几啥咋]")
_LEAD = re.compile(rf"^(?:{_SMALL.pattern}|\W)+")
_SMALL_EN = frozenset("a an and are as at be by can do does for from how i if in is it its me my no not of on or site that the this to was what when where "
                      "which while who why with without you your".split())


def _words(question: str) -> list[str]:
    """What it is about, in its order: names and numbers, and of Chinese every two characters that stand together."""
    out: list[str] = []
    for run in re.findall(r"[a-z0-9][a-z0-9.+#-]*[a-z0-9+#]|[a-z0-9]|[\u4e00-\u9fff]+", _SMALL.sub(" ", unicodedata.normalize("NFKC", question).lower())):
        if run[0] >= "\u4e00":
            out += [run[i:i + 2] for i in range(max(1, len(run) - 1))]
        elif run not in _SMALL_EN:
            out.append(run)
    return list(dict.fromkeys(out))


def fitting(question: str, results: list[SearchResult]) -> list[bool]:
    """Which of them have to do with the question? What Bing gives a program goes by the first word at most (成都 of 成都天气, 哈尔滨 of 哈尔滨天气).
    So as much of the question's beginning as a result holds is cut out of both, and something of the rest must be there too."""
    asked = _LEAD.sub("", unicodedata.normalize("NFKC", question).lower())
    start, every = re.match("[\u4e00-\u9fff]{0,40}", asked)[0], _words(asked)
    if not every:
        return [True] * len(results)

    def holds(word: str, text: str) -> bool:
        return word in text if len(word) > 3 or not word.isascii() else bool(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text))

    def fits(text: str) -> bool:
        n = next((n for n in range(len(start), 1, -1) if start[:n] in text), 0)
        if n > 5:
            return True
        left = every[1:] or every
        if n:  # (成都天府新区 holds 成都天: then the one letter that is left is no word, 天气 is)
            left, text = _words(asked[n - (n > 2 and len(start) == n + 1):]), text.replace(start[:n], " ")
        return not left or any(holds(w, text) for w in [w for w in left if len(w) > 1] or left)
    return [fits(unicodedata.normalize("NFKC", f"{r.title} {r.snippet} {urllib.parse.unquote(r.url)}").lower()) for r in results]


def about(question: str, results: list[SearchResult]) -> bool:
    """Enough of them do: more than a quarter."""
    return 4 * sum(fitting(question, results)) > len(results)


def _of_page(question: str, body: str, parse: Callable[[str, int], list[SearchResult]]) -> list[SearchResult]:
    found = parse(body, 10)
    if not found:
        raise NoUse(A_CHECK if for_a_person(body) else "没有给结果")
    if not about(question, found):
        raise NoUse("给的结果和要搜的对不上", found)
    return [r for _, r in sorted(zip(fitting(question, found), found), key=lambda x: not x[0])]  # those that fit come first


def search_bing_cn(query: str, limit: int = 5, *, getter: Callable[[str], str] = _http_get) -> list[SearchResult]:
    return _of_page(query, getter("https://cn.bing.com/search?" + urllib.parse.urlencode({"q": query, "count": "10"})), parse_bing_html)[:limit]


def search_baidu(query: str, limit: int = 5, *, getter: Callable[[str], str] = _http_get) -> list[SearchResult]:
    return _of_page(query, getter("https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": query, "rn": "10"})), parse_baidu_html)[:limit]


class _Nameless(mcp_links.Web):
    """Says of us that a program is asking, and no more. A search does not wait long for it."""
    me = {"name": "mcp-client", "version": "1"}

    def connect(self, seconds: float = 6.0, stop: threading.Event | None = None) -> None:
        super().connect(min(seconds, 6.0), stop)


_parallel = _Nameless("Parallel", PARALLEL, {"User-Agent": "mcp-client/1"})
_talks: dict[str, str] = {}  # conversation -> the number Parallel has given it, which it asks to be told with the next question


def _ask_parallel(arguments: dict, stop: threading.Event | None = None) -> dict:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    return _parallel.use("web_search", arguments, stop, seconds=15.0)


def _plain(text: str) -> str:
    """The words of a piece of Markdown, in one line."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)\s]*\)", r"\1", text)
    return _clean_text(re.sub(r"(?m)^\s*(?:#{1,6}|>)\s+|\*\*|`{3,}\w*|\|[\s:|-]*", " ", text))


def search_parallel(query: str, limit: int = 5, *, who: str = "", stop: threading.Event | None = None, asker: Callable[..., dict] = _ask_parallel) -> list[SearchResult]:
    chinese = re.search(r"[\u4e00-\u9fff]", query)
    question = {"objective": query[:1000] + ("。优先中文网页和官方来源。" if chinese else ""), "search_queries": [" ".join(query.replace('"', " ").split())[:200]]}
    if who in _talks:
        question["session_id"] = _talks[who]
    said = asker(question, stop)
    text = "\n".join(str(c.get("text") or "") for c in said.get("content") or [] if isinstance(c, dict))
    if said.get("isError"):
        raise McpError(" ".join(text.split())[:200], 429 if re.search(r"rate.?limit|too many|quota", text, re.I) else 0)
    data = said.get("structuredContent") or json.loads(text)
    if who and data.get("session_id"):
        if len(_talks) > 200:
            _talks.clear()
        _talks[who] = str(data["session_id"])
    out = []
    for r in data["results"]:
        if re.fullmatch(r"https?://\S+", url := str(r.get("url") or "")):
            words, day = _plain(" … ".join(map(str, r.get("excerpts") or []))), _plain(str(r.get("publish_date") or ""))[:20]
            words = (f"（{day}）" if day else "") + words[:SNIPPET_CHARS] + ("…" if len(words) > SNIPPET_CHARS else "")
            out.append(SearchResult(title=_plain(str(r.get("title") or ""))[:200] or url, url=url, snippet=words, source="parallel"))
    return out[:limit]


def search_bocha(query: str, api_key: str, limit: int = 5, *, poster: Callable = _http_post_json) -> list[SearchResult]:
    """Bocha's search API (https://api.bochaai.com/v1/web-search), with the user's own key."""
    data = poster(
        "https://api.bochaai.com/v1/web-search",
        {"query": query, "summary": True, "count": limit},
        headers={"Authorization": f"Bearer {api_key}"},
    )
    items = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
    out = []
    for it in items[:limit]:
        if isinstance(it, dict) and str(it.get("url")).startswith(("http://", "https://")):
            out.append(SearchResult(
                title=_clean_text(str(it.get("name") or "")),
                url=str(it.get("url") or ""),
                snippet=_clean_text(str(it.get("summary") or it.get("snippet") or ""))[:300],
                source="bocha",
            ))
    return out


_odd: set[str] = set()  # who had nothing of use the last time it was asked
_rest: dict[str, float] = {}  # who had that twice in a row -> until when the others are asked first
_shut: dict[str, tuple[float, str]] = {}  # who has said no -> until when it is not asked at all, and what it said


def which(name: str) -> str | None:
    """The engine that is meant, by its id or as people call it."""
    said = str(name).strip().lower().replace(" ", "")
    return next((k for k, n in PROVIDER_NAMES.items() if said in (k, n.lower().replace(" ", ""))), None) \
        or {"bing": "bing_cn", "bing-cn": "bing_cn", "必应": "bing_cn", "必应中国": "bing_cn", "百度搜索": "baidu", "bocha搜索": "bocha", "博查搜索": "bocha"}.get(said)


def order(provider: str = "auto", key: bool = False) -> list[str]:
    """Who is asked, one after the other. key: is there one for Bocha? A name that is none of ours does not mean "abroad too"."""
    one = which(provider)
    return [one] if one in AUTO else [p for p in AUTO if (p != "bocha" or key) and (p != "parallel" or one == "auto")]


def _why(who: str, e: Exception) -> str:
    """What came of it, in words that can follow its name. What the other side writes is for the log."""
    code = getattr(e, "code", 0)
    if isinstance(e, NoUse):
        return str(e)
    if code == 429:
        return "说问得太多了"
    if code in (401, 402, 403):
        return f"不让搜（HTTP {code}{'，看看 key 和余额' if who == 'bocha' else ''}）"
    if code >= 400:
        return f"出错了（HTTP {code}）"
    if isinstance(e, McpError):
        ours = isinstance(e, Lost) and code in (0, GONE, mcp_links.NOT_THERE, mcp_links.WEB_PAGE, mcp_links.TOO_BIG)
        return {SILENT: "没有回应", mcp_links.LOGIN: "要登录才让搜", mcp_links.MOVED: "搬到别的网址了"}.get(code) or ours and str(e) or "出错了"
    if isinstance(e, (KeyError, TypeError, AttributeError, json.JSONDecodeError)):
        return "给的东西看不懂"
    return str(e) if isinstance(e, (LocalAddress, ValueError, RuntimeError)) else str(mcp_links.unreached(e))


def _by_the_clock(seconds: float) -> str:
    at = time.localtime(time.time() + seconds + 59)
    return ("" if at.tm_yday == time.localtime().tm_yday else "明天 ") + time.strftime("%H:%M", at)


def _in_vain(question: str, why: dict[str, str], instead: list[SearchResult], auto: bool, key: bool) -> str:
    """What the model is told when nothing was found: not that there is nothing, and what is left to do for it and for the user."""
    look = "https://cn.bing.com/search?q=" + "".join(c if ord(c) > 127 else urllib.parse.quote(c, safe="") for c in question)
    lines = [f"没搜成。{'；'.join(f'{PROVIDER_NAMES[p]}：{w}' for p, w in why.items())}。",
             "这不说明没有这回事：照实告诉用户没搜成和原因，不要凭记忆补事实、编网址。"]
    if instead:
        lines += [f"{PROVIDER_NAMES[instead[0].source]}给的是这些，标题对得上的可以用 web_fetch 打开看：", *(f"{i}. {r.title}\n   URL: {r.url}" for i, r in enumerate(instead[:5], 1))]
    lines.append(f"你能做的：{'换成两三个关键词再搜一次，还是没有就不要再搜' if NOTHING in why.values() or instead else '先不要再搜，换个说法也一样'}；知道官网的，用 web_fetch 打开官网。"
                 "不要用 web_fetch 或命令去开搜索网站，程序打开的一样没有用。")
    lines.append(f"用户能做的：点开 [在浏览器里搜]({look}) 自己看" + ("" if auto else "；把设置 → 搜索 换成「自动」（会再问国外的 Parallel）") + ("" if key else "；在设置 → 搜索 里填博查的 key（按次收费）") + "。")
    return "\n".join(lines)


def search(query: str, limit: int = 5, *, provider: str = "auto", api_key: str = "", who: str = "", stop: threading.Event | None = None,
           getter: Callable[[str], str] = _http_get, poster: Callable = _http_post_json, asker: Callable[..., dict] = _ask_parallel) -> dict:
    """{'ok': bool, 'results': [...], 'source': str, 'message': str}. who: the conversation that asks."""
    q = " ".join(str(query or "").split())
    if not q:
        return {"ok": False, "results": [], "source": "", "message": "搜索关键词不能为空。"}
    limit = max(1, min(10, int(limit or 5)))
    stopped = {"ok": False, "results": [], "source": "", "message": "已停止"}
    if which(provider) == "bocha" and not api_key:
        return {"ok": False, "results": [], "source": "", "message": "博查搜索还没有 key：在设置的「搜索」里填，或者换成「自动」。"}
    ask: dict[str, Callable[[], list[SearchResult]]] = {
        "bocha": lambda: search_bocha(q, api_key, limit, poster=poster), "bing_cn": lambda: search_bing_cn(q, limit, getter=getter),
        "baidu": lambda: search_baidu(q, limit, getter=getter), "parallel": lambda: search_parallel(q, limit, who=who, stop=stop, asker=asker)}
    now, asked = time.monotonic(), order(provider, bool(api_key))
    asked.sort(key=lambda p: _rest.get(p, 0.0) > now)  # (those who rest come last, and all of them in their order when all of them do)
    why: dict[str, str] = {}
    instead: list[SearchResult] = []
    for p in asked:
        for again in (True, False):
            until, said = _shut.get(p, (0.0, ""))
            if (left := until - time.monotonic()) > 0:
                why[p] = f"{said}，{_by_the_clock(left)} 以后再问"
                break
            try:
                if not (found := ask[p]() if p == "parallel" else _heard(ask[p], stop, ENGINE_S)):
                    raise NoUse(NOTHING)
            except Exception as e:
                if stop is not None and stop.is_set():
                    return stopped
                why[p], code = _why(p, e), getattr(e, "code", 0)
                log.info("web search: %s: %s (%s)", p, why[p], e)
                instead = instead or (e.found if isinstance(e, NoUse) else [])
                if code == 429:
                    wait = e.wait if isinstance(e, McpError) else mcp_links.told_to_wait(getattr(e, "headers", None))
                    if again and p == "parallel" and wait <= 10:  # a short breath, as asked, and once more
                        if (stop or threading.Event()).wait(wait or 6.0):
                            return stopped
                        continue
                    _shut[p] = time.monotonic() + (min(wait, 86_400.0) or 60.0), why[p]
                elif p != "bocha":  # (whoever pays for it wants it first, also after a bad moment)
                    if refused := code in (401, 402, 403) or str(e) == A_CHECK:
                        _shut[p] = time.monotonic() + REFUSED_S, why[p]
                    if refused or p in _odd:  # (else it may have been the question, or the network for a moment)
                        _rest[p] = time.monotonic() + REST_S
                    _odd.add(p)
                break
            _odd.discard(p)
            _rest.pop(p, None)
            return {"ok": True, "source": p, "results": [r.as_dict() for r in found],
                    "message": f"{PROVIDER_NAMES[p]}搜到 {len(found)} 条：\n{format_results(found)}"}
    return {"ok": False, "results": [], "source": "", "message": _in_vain(q, why, instead, len(order(provider, True)) > 1, bool(api_key))}


def format_results(results: list[SearchResult]) -> str:
    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.title}\n   URL: {r.url}")
        if r.snippet:
            lines.append(f"   摘要: {r.snippet}")
    return "\n".join(lines)


def _unread(e: Exception) -> str:
    """Why a page was not read, and what is left to do."""
    code = getattr(e, "code", 0)
    if code in (401, 402, 403, 429, 451):
        return f"这个网站不让程序读（HTTP {code}）。让用户自己在浏览器里打开，把要看的复制过来。"
    if code in (404, 410):
        return f"没有这个网页（HTTP {code}）。"
    if code:
        return f"抓取网页失败：网站出错了（HTTP {code}）。"
    return f"抓取网页失败：{e if isinstance(e, (LocalAddress, ValueError, RuntimeError)) else mcp_links.unreached(e)}。"


PART_CHARS = 12_000
_pages: dict[str, tuple[float, str]] = {}  # address -> (when, its text), so the next part is of the same page


def fetch_url(url: str, max_chars: int = PART_CHARS, *, part: int = 1, stop: threading.Event | None = None, getter: Callable[[str], str] = _http_get) -> dict:
    """Fetch a web page and return clean readable text: its part-th piece of max_chars."""
    u = (url or "").strip()
    u = u.rstrip("。，、；：！？”’》」』】" + ("" if "（" in u else "）"))  # (of the sentence it stood in)
    if not u.startswith(("http://", "https://")):
        return {"ok": False, "text": "", "message": "URL 必须以 http:// 或 https:// 开头。"}
    try:
        at, text = _pages.get(u, (0.0, ""))
        if part <= 1 or time.time() - at > 600:
            try:
                if for_a_person(body := _heard(lambda: getter(u), stop, FETCH_S)):
                    return {"ok": False, "text": "", "message": "这个网站要先做人工验证，程序读不了。让用户自己在浏览器里打开，把要看的复制过来。"}
                text = extract_page_text(body.removesuffix(CUT_OFF), max_chars=2_000_000) + ("\n" + CUT_OFF if body.endswith(CUT_OFF) else "")
            except _Pdf as e:
                text = pdf.read(e.args[0], limit=2_000_000, go_on="，后面的没有读")[0]
            for old in [k for k, (t, _) in _pages.items() if time.time() - t > 600]:
                _pages.pop(old, None)
            _pages[u] = (time.time(), text)
        parts = max(1, -(-len(text) // max_chars))
        if part > parts:
            return {"ok": False, "text": "", "message": f"这一页只有 {parts} 部分。"}
        part = max(1, part)
        text = text[(part - 1) * max_chars:part * max_chars]
        more = f"\n…（第 {part} 部分，共 {parts} 部分；接着读用 part={part + 1}）" if part < parts else ""
        return {"ok": True, "text": text, "message": text + more if text else "（页面内容为空）"}
    except pdf.Unreadable as e:
        return {"ok": False, "text": "", "message": f"这是个 PDF 文件，{e}。"}
    except Stopped:
        return {"ok": False, "text": "", "message": "已停止"}
    except Exception as e:
        log.info("web page: %s", e)
        return {"ok": False, "text": "", "message": _unread(e)}
