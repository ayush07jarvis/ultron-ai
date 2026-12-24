"""Resilient Multi-Provider Zero-Key Metasearch Engine (Milestone 20).

Cascade priority (`web_search_provider` in user_prefs.py):
- `auto`: Tavily (if key in keyring/env) -> Brave (if key) -> SearXNG (if URL set) -> ddgs -> Wikipedia/DDG Instant Answer
- Or force any specific provider (`ddgs`, `tavily`, `brave`, `searxng`) with automatic fallback.
Includes thread-safe 10-minute TTL caching and exponential backoff on rate limits.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional
from urllib.parse import quote, urlparse

from core import secrets
from core.user_prefs import UserPrefs
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

_CACHE_TTL_SEC = 600.0
_CACHE_LOCK = threading.Lock()
_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}

VALID_TIMELIMITS = {"d", "w", "m", "y"}
VALID_KINDS = {"text", "news", "videos"}


def clear_search_cache() -> None:
    with _CACHE_LOCK:
        _SEARCH_CACHE.clear()


def _domain_of(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _normalize_items(raw_items: list[dict[str, Any]], provider: str, limit: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw_items[:limit]:
        url = str(item.get("url") or item.get("href") or item.get("link") or "").strip()
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or item.get("body") or item.get("content") or item.get("description") or "").strip()
        if not (url or title or snippet):
            continue
        out.append({
            "index": len(out) + 1,
            "title": title or url,
            "url": url,
            "snippet": snippet,
            "source": str(item.get("source") or _domain_of(url) or provider),
            "published_at": str(item.get("published_at") or item.get("date") or item.get("published") or ""),
            "provider": provider,
        })
    return out


def _search_tavily(query: str, max_results: int, kind: str, api_key: str) -> list[dict[str, Any]]:
    import httpx
    payload = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "topic": "news" if kind == "news" else "general",
    }
    with httpx.Client(timeout=10.0) as client:
        r = client.post("https://api.tavily.com/search", json=payload)
        r.raise_for_status()
        data = r.json()
    return _normalize_items(data.get("results") or [], "tavily", max_results)


def _search_brave(query: str, max_results: int, timelimit: Optional[str], api_key: str) -> list[dict[str, Any]]:
    import httpx
    params: dict[str, Any] = {"q": query, "count": max_results}
    if timelimit in VALID_TIMELIMITS:
        params["freshness"] = {"d": "pd", "w": "pw", "m": "pm", "y": "py"}[timelimit]
    with httpx.Client(timeout=10.0) as client:
        r = client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params=params,
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        )
        r.raise_for_status()
        data = r.json()
    raw = ((data.get("web") or {}).get("results") or [])
    return _normalize_items(raw, "brave", max_results)


def _search_searxng(query: str, max_results: int, timelimit: Optional[str], kind: str, searx_url: str) -> list[dict[str, Any]]:
    import httpx
    base = searx_url.rstrip("/")
    params: dict[str, Any] = {"q": query, "format": "json"}
    if kind == "news":
        params["categories"] = "news"
    elif kind == "videos":
        params["categories"] = "videos"
    if timelimit in VALID_TIMELIMITS:
        params["time_range"] = {"d": "day", "w": "week", "m": "month", "y": "year"}[timelimit]
    with httpx.Client(timeout=10.0) as client:
        r = client.get(base, params=params)
        r.raise_for_status()
        data = r.json()
    return _normalize_items(data.get("results") or [], "searxng", max_results)


def _search_ddgs(query: str, max_results: int, timelimit: Optional[str], kind: str, region: str) -> list[dict[str, Any]]:
    from ddgs import DDGS  # type: ignore

    kwargs: dict[str, Any] = {"region": region, "max_results": max_results}
    if timelimit in VALID_TIMELIMITS:
        kwargs["timelimit"] = timelimit

    for attempt in range(3):
        try:
            with DDGS() as ddgs:
                if kind == "news":
                    raw = list(ddgs.news(query, **kwargs))
                elif kind == "videos":
                    raw = list(ddgs.videos(query, **kwargs))
                else:
                    try:
                        raw = list(ddgs.text(query, backend="auto", **kwargs))
                    except TypeError:
                        raw = list(ddgs.text(query, **kwargs))
            return _normalize_items(raw, "ddgs", max_results)
        except Exception as exc:
            name = type(exc).__name__.lower()
            if ("ratelimit" in name or "429" in str(exc)) and attempt < 2:
                time.sleep(0.4 * (2 ** attempt))
                continue
            raise
    return []


def _search_instant_fallback(query: str, max_results: int) -> list[dict[str, Any]]:
    """Last-resort fallback: DuckDuckGo Instant Answer API + Wikipedia REST summary."""
    import httpx
    items: list[dict[str, Any]] = []
    with httpx.Client(timeout=6.0, follow_redirects=True) as client:
        try:
            r_ddg = client.get("https://api.duckduckgo.com/", params={"q": query, "format": "json", "no_html": 1})
            if r_ddg.status_code == 200:
                d = r_ddg.json()
                abs_txt = str(d.get("AbstractText") or "").strip()
                abs_url = str(d.get("AbstractURL") or "").strip()
                if abs_txt and abs_url:
                    items.append({"title": d.get("Heading") or query, "url": abs_url, "snippet": abs_txt, "source": d.get("AbstractSource") or "duckduckgo_ia"})
                for rel in (d.get("RelatedTopics") or [])[:max_results]:
                    if isinstance(rel, dict) and rel.get("FirstURL") and rel.get("Text"):
                        items.append({"title": rel["Text"][:80], "url": rel["FirstURL"], "snippet": rel["Text"], "source": "duckduckgo_ia"})
        except Exception:
            pass

        if not items:
            try:
                slug = quote(query.strip().replace(" ", "_"))
                r_wiki = client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")
                if r_wiki.status_code == 200:
                    w = r_wiki.json()
                    extract = str(w.get("extract") or "").strip()
                    page_url = str(((w.get("content_urls") or {}).get("desktop") or {}).get("page") or "").strip()
                    if extract and page_url:
                        items.append({"title": w.get("title") or query, "url": page_url, "snippet": extract, "source": "wikipedia"})
            except Exception:
                pass
    return _normalize_items(items, "instant_fallback", max_results)


def web_search(
    query: str,
    max_results: int = 5,
    timelimit: Optional[str] = None,
    kind: str = "text",
    region: str = "wt-wt",
    prefs: Optional[UserPrefs] = None,
) -> dict[str, Any]:
    """Search the web using configured provider cascade with 10-minute TTL cache."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query is required", "results": []}

    limit = max(1, min(int(max_results or 5), 20))
    tl = timelimit.lower().strip() if isinstance(timelimit, str) and timelimit.strip().lower() in VALID_TIMELIMITS else None
    k = kind.lower().strip() if kind and kind.lower().strip() in VALID_KINDS else "text"
    reg = (region or "wt-wt").strip() or "wt-wt"

    if prefs is None:
        prefs = UserPrefs("data/user_prefs.json")
        prefs.load()
    pref_data = getattr(prefs, "data", {}) or {}
    default_prov = str(pref_data.get("web_search_provider") or "auto").strip().lower()

    cache_key = (q.lower(), limit, tl, k, reg, default_prov)
    now = time.time()
    with _CACHE_LOCK:
        hit = _SEARCH_CACHE.get(cache_key)
        if hit and (now - hit[0]) < _CACHE_TTL_SEC:
            return {**hit[1], "cached": True}

    tavily_key = secrets.get_secret("tavily_api_key", env_fallback="TAVILY_API_KEY") or ""
    brave_key = secrets.get_secret("brave_api_key", env_fallback="BRAVE_API_KEY") or ""
    searx_url = str(pref_data.get("searxng_url") or "").strip()

    order: list[str] = []
    if default_prov in {"tavily", "brave", "searxng", "ddgs"}:
        order.append(default_prov)
    for p in ("tavily", "brave", "searxng", "ddgs"):
        if p not in order:
            order.append(p)

    errors: list[str] = []
    for prov in order:
        try:
            results: list[dict[str, Any]] = []
            if prov == "tavily":
                if not tavily_key:
                    continue
                results = _search_tavily(q, limit, k, tavily_key)
            elif prov == "brave":
                if not brave_key:
                    continue
                results = _search_brave(q, limit, tl, brave_key)
            elif prov == "searxng":
                if not searx_url:
                    continue
                results = _search_searxng(q, limit, tl, k, searx_url)
            elif prov == "ddgs":
                results = _search_ddgs(q, limit, tl, k, reg)

            if results:
                out = {"ok": True, "query": q, "provider": prov, "count": len(results), "results": results, "cached": False}
                with _CACHE_LOCK:
                    _SEARCH_CACHE[cache_key] = (now, out)
                return out
        except Exception as exc:
            errors.append(f"{prov}: {type(exc).__name__}")
            logger.debug("Search provider %s failed: %s", prov, exc)

    try:
        fb = _search_instant_fallback(q, limit)
        if fb:
            out = {"ok": True, "query": q, "provider": "instant_fallback", "count": len(fb), "results": fb, "cached": False}
            with _CACHE_LOCK:
                _SEARCH_CACHE[cache_key] = (now, out)
            return out
    except Exception as exc:
        errors.append(f"fallback: {type(exc).__name__}")

    return {"ok": False, "query": q, "provider": "none", "count": 0, "results": [], "error": "; ".join(errors) or "No search results"}


def register_web_search_tools(registry: ToolRegistry, prefs: Optional[UserPrefs] = None) -> None:
    registry.register(Tool(
        name="web_search",
        description="Quick web search for current facts, news, or videos (zero-key ddgs cascade + TTL cache). Use for short factual lookups; use deep_research for multi-source synthesis.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
                "timelimit": {"type": "string", "enum": ["d", "w", "m", "y"]},
                "kind": {"type": "string", "enum": ["text", "news", "videos"], "default": "text"},
                "region": {"type": "string", "default": "wt-wt"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=lambda query, max_results=5, timelimit=None, kind="text", region="wt-wt": web_search(
            query=query, max_results=max_results, timelimit=timelimit, kind=kind, region=region, prefs=prefs
        ),
        tier=1,
    ))
