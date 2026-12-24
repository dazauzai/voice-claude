"""Web search and page reading that work in mainland China, with the standard library only.

Used both directly by NativeSession (DeepSeek / Kimi / OpenAI API key) and via mcp_server.py so every
engine can search the web reliably from mainland China without relying on Anthropic's server-side WebSearch.

Provider order:
1. Bocha (https://open.bochaai.com), when it has a key.
2. Bing China (https://cn.bing.com/search).
3. Baidu (https://www.baidu.com/s).
[search] provider in config.toml picks one of them; "auto" tries them in that order.
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Callable

from . import access, pdf, testing

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 10.0
MAX_PAGE_BYTES = 3 * 1024 * 1024  # of a page; the rest is not read
MAX_PDF_BYTES = 40 * 1024 * 1024
PROVIDER_NAMES = {"auto": "自动", "bing_cn": "Bing 中国", "baidu": "百度", "bocha": "博查"}
LOCAL_ADDRESS = "本机和局域网的地址不从这里读，用命令行"
FAKE_IPS = ipaddress.ip_network("198.18.0.0/15")  # what a proxy program's DNS answers for every site (Clash and the like)


class LocalAddress(OSError):
    """The page would come from this computer or its network: nothing a web page's text may lead the model to."""

    def __init__(self):
        super().__init__(LOCAL_ADDRESS)


def is_local(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%")[0].strip("[]"))
    except ValueError:
        name = address.rstrip(".").lower()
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

    def as_dict(self) -> dict:
        return asdict(self)


class _Pdf(Exception):
    """The address leads to a PDF: here are its bytes."""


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
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.build_opener(_HTTPHandler, _HTTPSHandler).open(req, timeout=timeout) as resp:
        kind = resp.headers.get_content_type()
        if kind in ("application/pdf", "application/octet-stream", "application/x-pdf", "binary/octet-stream") and (raw := resp.read(MAX_PDF_BYTES))[:5] == b"%PDF-":
            raise _Pdf(raw)
        if not kind.startswith("text/") and not kind.endswith(("json", "xml")):
            raise ValueError(f"不是网页（{kind}）")
        return _decode(resp.read(MAX_PAGE_BYTES), resp.headers.get_content_charset())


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


def search_bing_cn(query: str, limit: int = 5, *, getter: Callable[[str], str] = _http_get) -> list[SearchResult]:
    url = "https://cn.bing.com/search?" + urllib.parse.urlencode({"q": query, "count": str(max(limit, 5))})
    body = getter(url)
    return parse_bing_html(body, limit=limit)


def search_baidu(query: str, limit: int = 5, *, getter: Callable[[str], str] = _http_get) -> list[SearchResult]:
    url = "https://www.baidu.com/s?" + urllib.parse.urlencode({"wd": query, "rn": str(max(limit, 5))})
    body = getter(url)
    return parse_baidu_html(body, limit=limit)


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
        if isinstance(it, dict) and it.get("url"):
            out.append(SearchResult(
                title=_clean_text(str(it.get("name") or "")),
                url=str(it.get("url") or ""),
                snippet=_clean_text(str(it.get("summary") or it.get("snippet") or ""))[:300],
                source="bocha",
            ))
    return out


def search(query: str, limit: int = 5, *, provider: str = "auto", api_key: str = "",
           getter: Callable[[str], str] = _http_get, poster: Callable = _http_post_json) -> dict:
    """{'ok': bool, 'results': [...], 'source': str, 'message': str}."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "results": [], "source": "", "message": "搜索关键词不能为空。"}
    limit = max(1, min(10, int(limit or 5)))
    if provider == "bocha" and not api_key:
        return {"ok": False, "results": [], "source": "", "message": "博查搜索还没有 key：在设置的「搜索」里填，或者换成 Bing、百度。"}
    errors: list[str] = []

    order = []
    if provider == "bocha" or (provider == "auto" and api_key):
        order.append("bocha")
    if provider in ("auto", "bing", "bing_cn"):
        order.append("bing_cn")
    if provider in ("auto", "baidu"):
        order.append("baidu")
    if not order:
        order = ["bing_cn", "baidu"]

    for src in order:
        try:
            if src == "bocha" and api_key:
                res = search_bocha(q, api_key, limit=limit, poster=poster)
            elif src == "bing_cn":
                res = search_bing_cn(q, limit=limit, getter=getter)
            elif src == "baidu":
                res = search_baidu(q, limit=limit, getter=getter)
            else:
                continue
            if res:
                return {
                    "ok": True,
                    "source": src,
                    "results": [r.as_dict() for r in res],
                    "message": format_results(res),
                }
            errors.append(f"{PROVIDER_NAMES[src]}没有结果")
        except Exception as e:
            log.debug("web search %s failed: %s", src, e)
            errors.append(f"{PROVIDER_NAMES[src]}：{e}")

    return {"ok": False, "results": [], "source": "", "message": "没搜到：" + "；".join(errors)}


def format_results(results: list[SearchResult]) -> str:
    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.title}\n   URL: {r.url}")
        if r.snippet:
            lines.append(f"   摘要: {r.snippet}")
    return "\n".join(lines)


PART_CHARS = 12_000
_pages: dict[str, tuple[float, str]] = {}  # address -> (when, its text), so the next part is of the same page


def fetch_url(url: str, max_chars: int = PART_CHARS, *, part: int = 1, getter: Callable[[str], str] = _http_get) -> dict:
    """Fetch a web page and return clean readable text: its part-th piece of max_chars."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return {"ok": False, "text": "", "message": "URL 必须以 http:// 或 https:// 开头。"}
    try:
        at, text = _pages.get(u, (0.0, ""))
        if part <= 1 or time.time() - at > 600:
            try:
                text = extract_page_text(getter(u), max_chars=2_000_000)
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
    except Exception as e:
        return {"ok": False, "text": "", "message": f"抓取网页失败：{e}"}
