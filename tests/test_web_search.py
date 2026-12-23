"""web_search.py: the free engines' pages, Bocha, and reading a web page."""
from __future__ import annotations

import socket
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from voiceclaude import web_search


class WebSearchTests(unittest.TestCase):
    BING_HTML = """
    <html><body><ol id="b_results">
      <li class="b_algo">
        <h2><a href="https://example.com/a">DeepSeek 官方文档</a></h2>
        <div class="b_caption"><p>国内直连 API 指南与模型列表。</p></div>
      </li>
      <li class="b_algo">
        <h2><a href="https://example.com/b">ok-use GitHub</a></h2>
        <p class="b_lineclamp2">Windows background computer use MCP server.</p>
      </li>
    </ol></body></html>
    """

    BAIDU_HTML = """
    <html><body>
      <h3 class="t"><a href="https://baidu.example/1">百度结果标题</a></h3>
      <span class="content-right_8Zs40">这是一段百度摘要。</span>
    </body></html>
    """

    def test_parse_bing_and_baidu(self):
        bing = web_search.parse_bing_html(self.BING_HTML, limit=5)
        self.assertEqual(len(bing), 2)
        self.assertEqual(bing[0].title, "DeepSeek 官方文档")
        self.assertEqual(bing[0].url, "https://example.com/a")
        self.assertIn("国内直连", bing[0].snippet)

        baidu = web_search.parse_baidu_html(self.BAIDU_HTML, limit=5)
        self.assertEqual(len(baidu), 1)
        self.assertEqual(baidu[0].title, "百度结果标题")
        self.assertIn("百度摘要", baidu[0].snippet)

    def test_auto_fallback_from_bing_to_baidu(self):
        calls = []

        def fake_get(url: str) -> str:
            calls.append(url)
            if "cn.bing.com" in url:
                raise OSError("bing timeout")
            return self.BAIDU_HTML

        res = web_search.search("测试查询", limit=3, getter=fake_get)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "baidu")
        self.assertEqual(len(calls), 2)
        self.assertIn("百度结果标题", res["message"])

    def test_bocha_provider(self):
        def fake_post(url, payload, headers=None):
            self.assertIn("bochaai", url)
            return {"data": {"webPages": {"value": [{"name": "Bocha Hit", "url": "https://bocha.test/1", "summary": "摘要内容"}]}}}

        res = web_search.search("DeepSeek", provider="bocha", api_key="sk-bocha-123456789012", poster=fake_post)
        self.assertTrue(res["ok"])
        self.assertEqual(res["source"], "bocha")
        self.assertEqual(res["results"][0]["title"], "Bocha Hit")

    def test_a_long_page_comes_in_parts(self):
        asked = []
        page = "<html><body>" + "".join(f"<p>{i:05d}</p>" for i in range(5000)) + "</body></html>"

        def getter(u):
            asked.append(u)
            return page
        one = web_search.fetch_url("https://example.com/long", getter=getter)
        two = web_search.fetch_url("https://example.com/long", part=2, getter=getter)
        self.assertEqual(len(asked), 1)  # the second part is of the same page
        self.assertIn("接着读用 part=2", one["message"])
        whole = "".join(web_search.fetch_url("https://example.com/long", part=n, getter=getter)["text"] for n in range(1, 4))
        self.assertTrue(whole.startswith(one["text"] + two["text"]))
        self.assertEqual([w for w in whole.split()], [f"{i:05d}" for i in range(5000)])
        self.assertFalse(web_search.fetch_url("https://example.com/long", part=9, getter=getter)["ok"])

    def test_a_pdf_on_the_web_is_read_too(self):
        from tests.test_pdf import lines, made

        def getter(url):
            raise web_search._Pdf(made(lines("Annual report"), lines("Income went up")))
        r = web_search.fetch_url("https://example.com/report.pdf", getter=getter)
        self.assertTrue(r["ok"])
        self.assertIn("## 第 2 页\nIncome went up", r["text"])

        def broken(url):
            raise web_search._Pdf(b"%PDF-1.7 nothing")
        self.assertIn("这是个 PDF 文件，坏了", web_search.fetch_url("https://example.com/broken.pdf", getter=broken)["message"])

    def test_fetch_url_strips_scripts_and_tags(self):
        html_doc = "<html><head><script>alert(1)</script><style>body{}</style></head><body><h1>标题</h1><p>正文内容。</p></body></html>"
        res = web_search.fetch_url("https://example.com/page", getter=lambda u: html_doc)
        self.assertTrue(res["ok"])
        self.assertIn("标题", res["text"])
        self.assertIn("正文内容。", res["text"])
        self.assertNotIn("alert", res["text"])
        self.assertFalse(web_search.fetch_url("ftp://bad")["ok"])

    def test_bocha_without_a_key_says_so(self):
        res = web_search.search("DeepSeek", provider="bocha", getter=lambda u: self.fail("asked another engine"))
        self.assertFalse(res["ok"])
        self.assertIn("key", res["message"])

    def test_pages_in_gbk(self):
        body = "<html><head><meta charset=gb2312></head><body>中文</body></html>".encode("gbk")
        self.assertIn("中文", web_search._decode(body, None))
        self.assertIn("中文", web_search._decode("中文".encode("gbk"), "GBK"))
        self.assertIn("中文", web_search._decode("中文".encode("utf-8"), "no-such-charset"))

    def test_local_addresses(self):
        for a in ("127.0.0.1", "10.0.0.3", "192.168.1.1", "169.254.169.254", "::1", "fe80::1%3", "[::1]", "::ffff:127.0.0.1", "0.0.0.0",
                  "localhost", "router", "printer.local", "LOCALHOST."):
            self.assertTrue(web_search.is_local(a), a)
        for a in ("1.1.1.1", "198.18.0.7", "2606:4700:4700::1111", "cn.bing.com", "xn--fiqs8s"[:4] + ".cn"):
            self.assertFalse(web_search.is_local(a), a)


class LocalPageTests(unittest.TestCase):
    """Against a real server on this machine: neither its address, nor a name for it, nor a redirect to it is read."""

    def setUp(self):
        self.asked = asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<p>secret</p>")

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        for p in (mock.patch.object(web_search.testing, "under_test_runner", return_value=False),
                  mock.patch.object(urllib.request, "getproxies", return_value={})):
            p.start()
            self.addCleanup(p.stop)

    def test_refused_before_anything_is_asked(self):
        port = self.srv.server_address[1]
        self.assertIn("本机", web_search.fetch_url(f"http://127.0.0.1:{port}/")["message"])
        real = socket.create_connection
        with mock.patch.object(socket, "create_connection", lambda addr, *a, **kw: real(("127.0.0.1", port), *a, **kw)):
            r = web_search.fetch_url("http://innocent.example/")  # a public name that points home
        self.assertFalse(r["ok"])
        self.assertIn("本机", r["message"])
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
