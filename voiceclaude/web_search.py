"""China-friendly web search and page text fetcher (pure Python stdlib, zero external dependencies).

Used both directly by NativeSession (DeepSeek / Kimi / OpenAI API key) and via mcp_server.py so every
engine can search the web reliably from mainland China without relying on Anthropic's server-side WebSearch.

Provider order:
1. Optional custom/API provider configured in [search] (bocha / tavily / searxng) when configured.
2. Bing China (https://cn.bing.com/search) — directly reachable in mainland China.
3. Baidu (https://www.baidu.com/s) — automatic fallback.
"""
from __future__ import annotations

import html
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from typing import Callable

from . import testing

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 10.0


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    source: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def _http_post_json(url: str, payload: dict, headers: dict[str, str] | None = None,
                    timeout: float = DEFAULT_TIMEOUT) -> dict:
    if testing.under_test_runner():
        raise RuntimeError(testing.REFUSAL)
    hdrs = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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
    """Bocha AI Search API (https://api.bochaai.com/v1/web-search) — China-native AI search API."""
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
    """Run a China-friendly web search. Returns {'ok': bool, 'results': [...], 'source': str, 'message': str}."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "results": [], "source": "", "message": "搜索关键词不能为空。"}
    limit = max(1, min(10, int(limit or 5)))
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
            errors.append(f"{src}: 未解析到结果")
        except Exception as e:
            log.debug("web search %s failed: %s", src, e)
            errors.append(f"{src}: {e}")

    return {"ok": False, "results": [], "source": "", "message": "网页搜索未返回结果（" + "；".join(errors) + "）。"}


def format_results(results: list[SearchResult]) -> str:
    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.title}\n   URL: {r.url}")
        if r.snippet:
            lines.append(f"   摘要: {r.snippet}")
    return "\n".join(lines)


def fetch_url(url: str, max_chars: int = 6000, *, getter: Callable[[str], str] = _http_get) -> dict:
    """Fetch a web page and return clean readable text."""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return {"ok": False, "text": "", "message": "URL 必须以 http:// 或 https:// 开头。"}
    try:
        raw = getter(u)
        text = extract_page_text(raw, max_chars=max_chars)
        return {"ok": True, "text": text, "message": text or "（页面内容为空）"}
    except Exception as e:
        return {"ok": False, "text": "", "message": f"抓取网页失败：{e}"}
