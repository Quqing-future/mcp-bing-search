"""Unit tests for mcp_bing_search (stdlib unittest, no extra dependencies).

Fixtures are inline HTML snippets mimicking the engines' current markup.
Run from the repo root:  python -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest
from unittest import mock

import httpx

import mcp_bing_search as m

# ---------------------------------------------------------------- fixtures

BING_HTML = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://example.com/a">Example A Page</a></h2>
  <div class="b_caption"><p>snippet alpha here</p></div>
</li>
<li class="b_algo">
  <h2><a href="https://example.com/b">Example B Page</a></h2>
  <div class="b_caption"><p>snippet beta here</p></div>
</li>
</ol></body></html>
"""

SO360_HTML = """
<html><body>
<h3 class="res-title"><a href="https://www.so.com/link?m=aaa">360 Result One</a></h3>
<p>360 snippet one</p>
<h3 class="res-title"><a href="https://www.so.com/link?m=bbb">360 Result Two</a></h3>
<p>360 snippet two</p>
</body></html>
"""

SOGOU_HTML = """
<html><body>
<h3><a href="https://www.sogou.com/link?url=ccc">Sogou Result One</a></h3>
<div class="str_info">sogou snippet one</div>
<h3><a href="https://www.sogou.com/link?url=ddd">Sogou Result Two</a></h3>
<div class="str_info">sogou snippet two</div>
</body></html>
"""

# irrelevant to any of the test queries on purpose
BING_IRRELEVANT_HTML = """
<html><body><ol id="b_results">
<li class="b_algo">
  <h2><a href="https://example.com/other">Hello World</a></h2>
  <div class="b_caption"><p>unrelated text</p></div>
</li>
</ol></body></html>
"""

# 360 results that ARE relevant to the Chinese fallback test query
SO360_RELEVANT_HTML = """
<html><body>
<h3 class="res-title"><a href="https://www.so.com/link?m=aaa">本地大模型 部署 教程 合集</a></h3>
<p>从零开始部署本地大模型</p>
<h3 class="res-title"><a href="https://www.so.com/link?m=bbb">本地大模型 交流群</a></h3>
<p>社区讨论</p>
</body></html>
"""


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        headers: dict | None = None,
        text: str = "",
        url: str = "https://example.com/",
    ) -> None:
        self.status_code = status
        self.headers = headers or {}
        self.text = text
        self.url = httpx.URL(url)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=None, response=self
            )


class FakeClient:
    """httpx.Client stand-in: exact-URL responses win, then URL-prefix match."""

    def __init__(self, exact: dict | None = None, prefixes: dict | None = None) -> None:
        self.exact = exact or {}
        self.prefixes = prefixes or {}
        self.calls: list[tuple[str, dict | None]] = []

    def __enter__(self) -> "FakeClient":
        return self

    def __exit__(self, *args) -> None:
        return None

    def get(self, url: str, params: dict | None = None, **kwargs) -> FakeResponse:
        self.calls.append((url, params))
        if url in self.exact:
            return self.exact[url]
        for prefix, resp in self.prefixes.items():
            if url.startswith(prefix):
                return resp
        return FakeResponse()

    def called_urls(self) -> list[str]:
        return [url for url, _ in self.calls]


def _patch(fake: FakeClient):
    return mock.patch("mcp_bing_search.httpx.Client", return_value=fake)


# ---------------------------------------------------------------- bing parse

class TestSearchBing(unittest.TestCase):
    def test_parses_b_algo_results(self) -> None:
        fake = FakeClient(prefixes={"https://cn.bing.com": FakeResponse(text=BING_HTML)})
        with _patch(fake):
            results = m.search_bing("example query", max_results=8)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["title"], "Example A Page")
        self.assertEqual(results[0]["url"], "https://example.com/a")
        self.assertEqual(results[0]["snippet"], "snippet alpha here")

    def test_respects_max_results(self) -> None:
        fake = FakeClient(prefixes={"https://cn.bing.com": FakeResponse(text=BING_HTML)})
        with _patch(fake):
            results = m.search_bing("example query", max_results=1)
        self.assertEqual(len(results), 1)

    def test_sends_bing_params(self) -> None:
        fake = FakeClient(prefixes={"https://cn.bing.com": FakeResponse(text=BING_HTML)})
        with _patch(fake):
            m.search_bing("some query")
        url, params = fake.calls[0]
        self.assertTrue(url.startswith("https://cn.bing.com"))
        self.assertEqual(params["q"], "some query")
        self.assertEqual(params["count"], "8")


# ---------------------------------------------------------------- 360 / sogou

class TestSearchEngines(unittest.TestCase):
    def test_360_parses_and_resolves_redirect(self) -> None:
        fake = FakeClient(
            exact={
                "https://www.so.com/link?m=aaa": FakeResponse(
                    301, {"location": "https://target.example.com/x"}, "", url="https://www.so.com/link?m=aaa"
                )
            },
            prefixes={"https://www.so.com/s": FakeResponse(text=SO360_HTML)},
        )
        with _patch(fake):
            results = m.search_360("360 query")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["url"], "https://target.example.com/x")
        self.assertEqual(results[0]["title"], "360 Result One")

    def test_sogou_parses(self) -> None:
        fake = FakeClient(
            exact={
                "https://www.sogou.com/link?url=ccc": FakeResponse(
                    302, {"location": "https://target.example.com/y"}, "", url="https://www.sogou.com/link?url=ccc"
                )
            },
            prefixes={"https://www.sogou.com/web": FakeResponse(text=SOGOU_HTML)},
        )
        with _patch(fake):
            results = m.search_sogou("sogou query")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["url"], "https://target.example.com/y")
        self.assertEqual(results[0]["snippet"], "sogou snippet one")


# ---------------------------------------------------------------- real url

class TestRealUrl(unittest.TestCase):
    def test_plain_url_passthrough(self) -> None:
        fake = FakeClient()
        self.assertEqual(
            m._real_url(fake, "https://example.com/direct"), "https://example.com/direct"
        )

    def test_http_redirect_resolved(self) -> None:
        fake = FakeClient(
            exact={
                "https://www.so.com/link?m=xyz": FakeResponse(
                    301, {"location": "https://real.example.com/page"}, "", url="https://www.so.com/link?m=xyz"
                )
            }
        )
        self.assertEqual(m._real_url(fake, "https://www.so.com/link?m=xyz"), "https://real.example.com/page")

    def test_js_redirect_resolved(self) -> None:
        fake = FakeClient(
            exact={
                "https://www.so.com/link?m=js": FakeResponse(
                    200, text='<html><script>window.location.replace("https://js.example.com/t");</script></html>', url="https://www.so.com/link?m=js"
                )
            }
        )
        self.assertEqual(m._real_url(fake, "https://www.so.com/link?m=js"), "https://js.example.com/t")


# ---------------------------------------------------------------- relevance

class TestRelevant(unittest.TestCase):
    def test_case_insensitive(self) -> None:
        results = [{"title": "DeepSeek R1 release notes", "url": "https://x.com/1", "snippet": ""}]
        self.assertTrue(m._relevant(results, "deepseek r1"))

    def test_snippet_matches(self) -> None:
        results = [{"title": "Top 10", "url": "https://x.com/2", "snippet": "naples pizza guide 2026"}]
        self.assertTrue(m._relevant(results, "pizza naples"))

    def test_irrelevant(self) -> None:
        results = [{"title": "Hello", "url": "https://x.com/3", "snippet": "world"}]
        self.assertFalse(m._relevant(results, "本地大模型 部署教程"))

    def test_no_tokens_means_relevant(self) -> None:
        self.assertTrue(m._relevant([], "a"))  # token shorter than 2 chars is dropped

    def test_has_cjk(self) -> None:
        self.assertTrue(m._has_cjk("本地大模型 2026"))
        self.assertFalse(m._has_cjk("best pizza in naples"))


# ---------------------------------------------------------------- clamp

class TestClamp(unittest.TestCase):
    def test_clamps(self) -> None:
        self.assertEqual(m._clamp_max_results(500), 20)
        self.assertEqual(m._clamp_max_results(0), 1)
        self.assertEqual(m._clamp_max_results(3), 3)
        self.assertEqual(m._clamp_max_results("8"), 8)
        self.assertEqual(m._clamp_max_results("bad"), 8)
        self.assertEqual(m._clamp_max_results(None), 8)


# ---------------------------------------------------------------- tools

class TestWebSearch(unittest.TestCase):
    def test_english_no_auto_fallback(self) -> None:
        """Pure-English query never falls back, even when results look irrelevant."""
        fake = FakeClient(
            prefixes={
                "https://cn.bing.com": FakeResponse(text=BING_IRRELEVANT_HTML),
                "https://www.so.com/s": FakeResponse(text=SO360_HTML),
            }
        )
        with _patch(fake):
            out = m.web_search("best pizza in naples")
        self.assertIn("[bing]", out)
        self.assertNotIn("[360]", out)
        urls = fake.called_urls()
        self.assertFalse(any("so.com" in u for u in urls), f"360 should not be called, got {urls}")

    def test_chinese_falls_back_to_360(self) -> None:
        fake = FakeClient(
            prefixes={
                "https://cn.bing.com": FakeResponse(text=BING_IRRELEVANT_HTML),
                "https://www.so.com/s": FakeResponse(text=SO360_RELEVANT_HTML),
            }
        )
        with _patch(fake):
            out = m.web_search("本地大模型 部署教程")
        self.assertIn("[360]", out)
        self.assertIn("本地大模型 部署 教程 合集", out)

    def test_fallback_flag_disables_retry(self) -> None:
        fake = FakeClient(
            prefixes={
                "https://cn.bing.com": FakeResponse(text=BING_IRRELEVANT_HTML),
                "https://www.so.com/s": FakeResponse(text=SO360_HTML),
            }
        )
        with _patch(fake):
            out = m.web_search("本地大模型 部署教程", fallback=False)
        self.assertIn("[bing]", out)
        urls = fake.called_urls()
        self.assertFalse(any("so.com" in u for u in urls))

    def test_engine_error_returns_message(self) -> None:
        fake = FakeClient(prefixes={"https://cn.bing.com": FakeResponse(status=500)})
        with _patch(fake):
            out = m.web_search("anything")
        self.assertTrue(out.startswith("search failed:"), out)


class TestCnSearch(unittest.TestCase):
    def test_360_first(self) -> None:
        fake = FakeClient(prefixes={"https://www.so.com/s": FakeResponse(text=SO360_HTML)})
        with _patch(fake):
            out = m.cn_search("中文话题")
        self.assertIn("[360]", out)
        urls = fake.called_urls()
        self.assertFalse(any("sogou" in u for u in urls), f"sogou should not be called, got {urls}")

    def test_sogou_fallback(self) -> None:
        fake = FakeClient(
            prefixes={
                "https://www.so.com/s": FakeResponse(status=503),
                "https://www.sogou.com/web": FakeResponse(text=SOGOU_HTML),
            }
        )
        with _patch(fake):
            out = m.cn_search("中文话题")
        self.assertIn("[sogou]", out)


if __name__ == "__main__":
    unittest.main()
