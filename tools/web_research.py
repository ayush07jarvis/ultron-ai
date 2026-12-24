"""Multi-Source Deep Research Tool (Milestone 20).

Searches via web_search(), picks unique non-binary domains, fetches and extracts
clean Markdown concurrently via read_webpage(), and emits live HUD progress events.
"""
from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Optional
from urllib.parse import urlparse

from core.event_bus import EventBus
from core.user_prefs import UserPrefs
from tools.registry import Tool, ToolRegistry
from tools.web_reader import read_webpage, validate_safe_url
from tools.web_search import web_search

logger = logging.getLogger(__name__)

_SKIP_EXTENSIONS = (
    ".pdf", ".zip", ".tar", ".gz", ".rar", ".7z", ".exe", ".msi", ".dmg",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".mp3", ".wav",
)


def _emit_progress(bus: Optional[EventBus], detail: str, step: int, total: int = 3) -> None:
    if not bus:
        return
    payload = {
        "run_id": "research",
        "routine_name": "Deep Research",
        "status": "completed" if step >= total else "running",
        "current_index": max(0, step - 1),
        "total_steps": total,
        "abort_hotkey": "Ctrl+Alt+X",
        "steps": [
            {"id": "search", "label": "Searching...", "status": "done" if step > 1 else "running", "detail": detail if step == 1 else ""},
            {"id": "read", "label": detail if step == 2 else "Reading sources...", "status": "done" if step > 2 else ("running" if step == 2 else "pending"), "detail": ""},
            {"id": "synth", "label": "Synthesizing...", "status": "done" if step >= 3 else "pending", "detail": ""},
        ],
    }
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(bus.publish("routine_status", payload))
    except RuntimeError:
        try:
            asyncio.run(bus.publish("routine_status", payload))
        except Exception:
            pass


def _is_candidate_url(url: str) -> bool:
    low = (url or "").strip().lower().split("?")[0]
    if any(low.endswith(ext) for ext in _SKIP_EXTENSIONS):
        return False
    ok, _ = validate_safe_url(url)
    return ok


def deep_research(
    topic: str,
    max_sources: int = 4,
    timelimit: Optional[str] = None,
    bus: Optional[EventBus] = None,
    prefs: Optional[UserPrefs] = None,
) -> dict[str, Any]:
    """Search a topic, read top unique domains concurrently, and build a cited dossier."""
    q = (topic or "").strip()
    if not q:
        return {"ok": False, "error": "topic is required"}

    target_n = max(1, min(int(max_sources or 4), 8))
    _emit_progress(bus, f"Searching: {q}", step=1)

    search_res = web_search(q, max_results=max(8, target_n * 3), timelimit=timelimit, prefs=prefs)
    if not search_res.get("ok") or not search_res.get("results"):
        return {"ok": False, "topic": q, "error": search_res.get("error", "No search results found"), "sources": []}

    picked: list[dict[str, Any]] = []
    seen_domains: set[str] = set()
    for item in search_res["results"]:
        url = str(item.get("url") or "").strip()
        if not url or not _is_candidate_url(url):
            continue
        dom = (urlparse(url).hostname or "").lower().removeprefix("www.")
        if not dom or dom in seen_domains:
            continue
        seen_domains.add(dom)
        picked.append(item)
        if len(picked) >= target_n:
            break

    if not picked:
        return {"ok": False, "topic": q, "error": "No readable non-binary URLs found.", "sources": []}

    _emit_progress(bus, f"Reading {len(picked)} sources...", step=2)

    per_page_chars = max(1200, min(3000, 10000 // max(1, len(picked))))
    pages: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(4, len(picked))) as pool:
        futs = {
            pool.submit(read_webpage, item["url"], per_page_chars, False): idx
            for idx, item in enumerate(picked)
        }
        for fut in as_completed(futs):
            idx = futs[fut]
            try:
                pages[idx] = fut.result(timeout=14.0)
            except Exception as exc:
                pages[idx] = {"ok": False, "error": str(exc)}

    _emit_progress(bus, "Synthesizing...", step=3)

    dossier_parts: list[str] = []
    sources: list[dict[str, Any]] = []
    for idx, item in enumerate(picked):
        p = pages.get(idx) or {}
        cite_num = len(sources) + 1
        title = p.get("title") or item.get("title") or item["url"]
        url = p.get("url") or item["url"]
        if p.get("ok") and p.get("text"):
            excerpt = str(p["text"])
        else:
            excerpt = f'<web_content source="{url}">\n{item.get("snippet") or "(content unavailable)"}\n</web_content>'
        dossier_parts.append(f"[{cite_num}] {title} ({url})\n{excerpt}")
        sources.append({
            "index": cite_num,
            "title": title,
            "url": url,
            "ok": bool(p.get("ok")),
            "method": p.get("method", "snippet_fallback"),
        })

    return {
        "ok": True,
        "topic": q,
        "provider": search_res.get("provider"),
        "source_count": len(sources),
        "sources": sources,
        "dossier": "\n\n".join(dossier_parts),
    }


def register_web_research_tools(
    registry: ToolRegistry,
    bus: Optional[EventBus] = None,
    prefs: Optional[UserPrefs] = None,
) -> None:
    registry.register(Tool(
        name="deep_research",
        description=(
            "Perform comprehensive multi-source web research: searches, reads top unique domains concurrently, "
            "and returns a cited dossier. Use when a user asks for thorough research, comparison, or citations."
        ),
        parameters={
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "max_sources": {"type": "integer", "default": 4, "minimum": 1, "maximum": 8},
                "timelimit": {"type": "string", "enum": ["d", "w", "m", "y"]},
            },
            "required": ["topic"],
            "additionalProperties": False,
        },
        handler=lambda topic, max_sources=4, timelimit=None: deep_research(
            topic=topic, max_sources=max_sources, timelimit=timelimit, bus=bus, prefs=prefs
        ),
        tier=1,
    ))
