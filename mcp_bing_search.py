"""MCP server: web search with Chinese-friendly fallback.

Primary: Bing (cn.bing.com, reachable from mainland China, no API key).
Fallback for Chinese long-tail / trending topics that Bing does not index:
Qihoo 360 (so.com) then Sogou (sogou.com). Baidu is intentionally NOT used:
it rate-limits / captchas automated requests aggressively (observed 2026-08).

Tools:
  web_search(query, max_results=8, fallback=true)  Bing, auto-fallback on weak results
  cn_search(query, max_results=8)                   China search engines (360 -> Sogou)

Usage:
  python mcp_bing_search.py        # run as stdio MCP server
"""

from __future__ import annotations

import re

import httpx
from lxml import html

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("bing-search")

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

BING_URL = "https://cn.bing.com/search"
SO360_URL = "https://www.so.com/s"
SOGOU_URL = "https://www.sogou.com/web"


# ---------------------------------------------------------------- helpers

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _has_cjk(text: str) -> bool:
    """True if the text contains any CJK (Chinese) character."""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _query_tokens(query: str) -> list[str]:
    """Split a query into meaningful tokens for relevance checking."""
    tokens = []
    for part in re.split(r"[\s,，、+]+", query):
        part = part.strip('"\'“”')
        if len(part) >= 2:
            tokens.append(part)
    return tokens


def _relevant(results: list[dict], query: str) -> bool:
    """True if at least one result mentions a query token (title, url or snippet).

    Matching is case-insensitive; tokens shorter than 2 chars are ignored.
    """
    tokens = [t.lower() for t in _query_tokens(query)]
    if not tokens:
        return True
    haystack = " ".join(
        f"{r.get('title') or ''} {r.get('url') or ''} {r.get('snippet') or ''}"
        for r in results
    ).lower()
    return any(t in haystack for t in tokens)


def _real_url(client: httpx.Client, url: str) -> str:
    """Resolve a search-engine redirect link to its final URL (best effort)."""
    if not url.startswith(("http://", "https://")):
        return url
    is_redirect = "baidu.com/link" in url or "so.com/link" in url or "/link?url=" in url
    if not is_redirect:
        return url
    try:
        resp = client.get(url, follow_redirects=False, timeout=10.0)
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            return str(resp.url.join(resp.headers["location"]))
        # JS redirect (e.g. Qihoo 360: window.location.replace("https://..."))
        m = re.search(r"window\.location(?:\.replace|\.href)?\s*[=(]\s*[\"']([^\"']+)[\"']", resp.text)
        if m:
            return m.group(1)
        # meta refresh fallback
        m = re.search(r"<meta[^>]*url=([^\"'>]+)[\"']", resp.text, re.I)
        if m:
            return m.group(1)
        return str(resp.url)
    except Exception:
        return url


def _clean_result(title: str, url: str, snippet: str) -> dict:
    return {"title": _norm(title), "url": url, "snippet": _norm(snippet)}


# ---------------------------------------------------------------- engines

def search_bing(query: str, max_results: int = 8) -> list[dict]:
    params = {
        "q": query,
        "count": str(min(max(1, int(max_results)), 20)),
        "setlang": "zh-hans",
    }
    with httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS) as client:
        resp = client.get(BING_URL, params=params)
        resp.raise_for_status()
        tree = html.fromstring(resp.text)
        results: list[dict] = []
        for li in tree.xpath("//li[contains(concat(' ', normalize-space(@class), ' '), ' b_algo ')]"):
            anchors = li.xpath(".//h2//a")
            if not anchors:
                continue
            href = anchors[0].get("href") or ""
            title = anchors[0].text_content()
            if not title or not href.startswith("http"):
                continue
            captions = li.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' b_caption ')]//p")
            snippet = captions[0].text_content() if captions else ""
            results.append(_clean_result(title, href, snippet))
            if len(results) >= max_results:
                break
        return results


def search_360(query: str, max_results: int = 8) -> list[dict]:
    params = {"q": query}
    with httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS) as client:
        resp = client.get(SO360_URL, params=params)
        resp.raise_for_status()
        tree = html.fromstring(resp.text)
        results: list[dict] = []
        for h3 in tree.xpath("//h3"):
            a = h3.xpath(".//a")
            if not a:
                continue
            href = a[0].get("href") or ""
            title = a[0].text_content()
            if not title:
                continue
            # snippet: text of the result block's paragraph(s)
            block = h3.getparent()
            snippet = ""
            if block is not None:
                for p in block.xpath(".//p"):
                    t = _norm(p.text_content())
                    if len(t) > 10:
                        snippet = t
                        break
            url = _real_url(client, href)
            results.append(_clean_result(title, url, snippet))
            if len(results) >= max_results:
                break
        return results


def search_sogou(query: str, max_results: int = 8) -> list[dict]:
    params = {"query": query}
    with httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS) as client:
        resp = client.get(SOGOU_URL, params=params)
        resp.raise_for_status()
        tree = html.fromstring(resp.text)
        results: list[dict] = []
        for h3 in tree.xpath("//h3"):
            a = h3.xpath(".//a")
            if not a:
                continue
            href = a[0].get("href") or ""
            title = a[0].text_content()
            if not title:
                continue
            block = h3.getparent()
            snippet = ""
            if block is not None:
                for node in block.xpath(".//*[contains(@class,'str_info') or contains(@class,'text-layout') or contains(@class,'fz-mid')]"):
                    t = _norm(node.text_content())
                    if len(t) > 10:
                        snippet = t
                        break
            url = _real_url(client, href)
            results.append(_clean_result(title, url, snippet))
            if len(results) >= max_results:
                break
        return results


# ---------------------------------------------------------------- tools

def _clamp_max_results(value: int) -> int:
    """Coerce max_results to an int in [1, 20] (default 8 on invalid input)."""
    try:
        return min(max(1, int(value)), 20)
    except (TypeError, ValueError):
        return 8


def _format(results: list[dict], engine: str) -> str:
    if not results:
        return f"({engine}: no results found)"
    lines = [f"[{engine}]"]
    for i, r in enumerate(results, 1):
        snippet = r["snippet"] or "(no snippet)"
        lines.append(f"{i}. {r['title']}\n   {r['url']}\n   {snippet}")
    return "\n".join(lines)


@mcp.tool()
def web_search(query: str, max_results: int = 8, fallback: bool = True) -> str:
    """Search the web. Primary: Bing (reachable from mainland China).

    If `fallback` is true (default) and Bing returns no relevant results
    (common for very fresh Chinese trending topics), it automatically retries
    with Chinese engines (Qihoo 360, then Sogou).

    Args:
        query: The search keywords.
        max_results: How many results to return (1-20, default 8).
        fallback: Whether to retry with Chinese engines when Bing results are weak.
    """
    try:
        results = search_bing(query, _clamp_max_results(max_results))
        engine = "bing"
        # Auto-fallback only for queries containing Chinese: for pure-English
        # queries the token relevance check is unreliable (titles often
        # paraphrase the query), and 360/Sogou index English worse than Bing.
        if fallback and _has_cjk(query) and not _relevant(results, query):
            for name, fn in (("360", search_360), ("sogou", search_sogou)):
                try:
                    alt = fn(query, _clamp_max_results(max_results))
                except Exception:
                    continue
                if _relevant(alt, query):
                    results, engine = alt, name
                    break
    except Exception as exc:  # noqa: BLE001
        return f"search failed: {type(exc).__name__}: {exc}"
    if not results:
        return "no results found for the query"
    return _format(results, engine)


@mcp.tool()
def cn_search(query: str, max_results: int = 8) -> str:
    """Search Chinese web engines (Qihoo 360, then Sogou).

    Use for fresh Chinese trending topics, campus/weibo news, or anything
    Bing indexes poorly. Results come from whichever engine answers first.

    Args:
        query: The search keywords.
        max_results: How many results to return (default 8).
    """
    last_err = None
    for name, fn in (("360", search_360), ("sogou", search_sogou)):
        try:
            results = fn(query, _clamp_max_results(max_results))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
        if results:
            return _format(results, name)
    return f"cn_search failed: {last_err or 'no results'}"


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
