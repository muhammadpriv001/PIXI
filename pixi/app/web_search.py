"""100% free, zero-API-key live web search for PIXI (works with any LLM).

Primary: DuckDuckGo HTML search (real web titles, URLs, and snippets).
Fallbacks: DuckDuckGo Lite, then Wikipedia OpenSearch API.
"""
from __future__ import annotations

import html
import logging
import re
import urllib.parse
from typing import Any

import httpx

log = logging.getLogger("pixi.web_search")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _decode_ddg_href(href: str) -> str:
    h = html.unescape((href or "").strip())
    if "uddg=" in h:
        h = urllib.parse.unquote(h.split("uddg=", 1)[1].split("&", 1)[0])
    if h.startswith("//"):
        h = "https:" + h
    return h


def _parse_ddg_html(body: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    # Split by result blocks so titles and snippets stay paired
    blocks = re.split(r'<div[^>]+class="[^"]*results_links[^"]*"', body or "")
    for blk in blocks[1:]:
        m_a = re.search(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            blk,
            re.S | re.I,
        )
        if not m_a:
            continue
        url = _decode_ddg_href(m_a.group(1))
        title = _strip_tags(m_a.group(2))
        if not url or not title or "duckduckgo.com/y.js" in url:
            continue
        m_s = re.search(
            r'class="result__snippet"[^>]*>(.*?)</(?:a|div|span)>',
            blk,
            re.S | re.I,
        )
        snippet = _strip_tags(m_s.group(1)) if m_s else ""
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= max_results:
            break
    if results:
        return results
    # Fallback regex if DDG HTML layout varies
    for href, raw_title in re.findall(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        body or "",
        re.S | re.I,
    ):
        url = _decode_ddg_href(href)
        title = _strip_tags(raw_title)
        if not url or not title or "duckduckgo.com/y.js" in url:
            continue
        results.append({"title": title, "url": url, "snippet": ""})
        if len(results) >= max_results:
            break
    return results


def _parse_ddg_lite(body: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    links = re.findall(
        r'<a[^>]+class=[\'"]result-link[\'"][^>]*href=[\'"]([^\'"]+)[\'"][^>]*>(.*?)</a>',
        body or "",
        re.S | re.I,
    )
    snippets = re.findall(
        r'<td[^>]+class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>',
        body or "",
        re.S | re.I,
    )
    for idx, (href, raw_title) in enumerate(links):
        url = _decode_ddg_href(href)
        title = _strip_tags(raw_title)
        if not url or not title:
            continue
        snip = _strip_tags(snippets[idx]) if idx < len(snippets) else ""
        results.append({"title": title, "url": url, "snippet": snip})
        if len(results) >= max_results:
            break
    return results


async def search(query: str, max_results: int = 6, timeout: float = 12.0) -> dict[str, Any]:
    """Run a live, free web search and return structured results.

    Returns ``{"ok": bool, "query": str, "provider": str, "results": [...], "error": str}``.
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "query": "", "provider": "", "results": [], "error": "Empty search query."}

    limit = max(1, min(int(max_results or 6), 12))
    headers = {"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"}

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        # 1. DuckDuckGo HTML
        try:
            r = await client.post("https://html.duckduckgo.com/html/", data={"q": q}, headers=headers)
            if r.status_code == 200:
                items = _parse_ddg_html(r.text, limit)
                if items:
                    return {"ok": True, "query": q, "provider": "duckduckgo", "results": items, "error": ""}
        except Exception as exc:
            log.debug("DDG HTML search error: %s", exc)

        # 2. DuckDuckGo Lite fallback
        try:
            r = await client.post("https://lite.duckduckgo.com/lite/", data={"q": q}, headers=headers)
            if r.status_code == 200:
                items = _parse_ddg_lite(r.text, limit)
                if items:
                    return {"ok": True, "query": q, "provider": "duckduckgo_lite", "results": items, "error": ""}
        except Exception as exc:
            log.debug("DDG Lite search error: %s", exc)

        # 3. Wikipedia OpenSearch fallback
        try:
            r = await client.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": q, "limit": limit, "namespace": 0, "format": "json"},
                headers=headers,
            )
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, list) and len(data) >= 4:
                    titles, descs, urls = data[1], data[2], data[3]
                    items = [
                        {"title": str(t), "url": str(u), "snippet": str(d or "")}
                        for t, d, u in zip(titles, descs, urls)
                        if t and u
                    ][:limit]
                    if items:
                        return {"ok": True, "query": q, "provider": "wikipedia", "results": items, "error": ""}
        except Exception as exc:
            log.debug("Wikipedia search error: %s", exc)

    return {
        "ok": False,
        "query": q,
        "provider": "",
        "results": [],
        "error": "Live web search returned no results.",
    }


def format_results(search_res: dict[str, Any]) -> str:
    """Format search results into a compact, readable block for LLM grounding or direct display."""
    items = search_res.get("results") if isinstance(search_res, dict) else None
    if not isinstance(items, list) or not items:
        return ""
    lines: list[str] = []
    for i, item in enumerate(items, 1):
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        snip = str(item.get("snippet") or "").strip()
        line = f"{i}. {title} — {url}"
        if snip:
            line += f"\n   {snip}"
        lines.append(line)
    return "\n".join(lines)
