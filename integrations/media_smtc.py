"""Zero-auth Windows Media Control via GlobalSystemMediaTransportControlsSessionManager.

Gracefully degrades if `winrt-Windows.Media.Control` is not installed or unavailable.
Works across Spotify, YouTube (browser), VLC, and any SMTC-enabled Windows media app
without API keys.
"""
from __future__ import annotations

import asyncio
import logging
import os
import urllib.parse
import webbrowser
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _import_smtc():
    try:
        from winrt.windows.media.control import (  # type: ignore
            GlobalSystemMediaTransportControlsSessionManager as MediaManager,
        )
        return MediaManager
    except Exception:
        return None


def is_available() -> bool:
    """Return True if winrt-Windows.Media.Control is importable."""
    return _import_smtc() is not None


async def _get_current_session():
    MediaManager = _import_smtc()
    if MediaManager is None:
        return None
    mgr = await MediaManager.request_async()
    return mgr.get_current_session()


def _run_coro(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=5.0)


def get_media_state() -> dict[str, Any]:
    """Return current track title, artist, source app, and playback status."""
    MediaManager = _import_smtc()
    if MediaManager is None:
        return {
            "ok": False,
            "available": False,
            "error": "winrt-Windows.Media.Control is not installed",
        }

    async def _fetch():
        session = await _get_current_session()
        if session is None:
            return {"ok": True, "available": True, "playing": False, "title": "", "artist": "", "app": ""}
        props = await session.try_get_media_properties_async()
        info = session.get_playback_info()
        status = getattr(info, "playback_status", None)
        status_name = getattr(status, "name", str(status)) if status is not None else "UNKNOWN"
        return {
            "ok": True,
            "available": True,
            "playing": "PLAYING" in status_name.upper(),
            "status": status_name,
            "title": getattr(props, "title", "") or "",
            "artist": getattr(props, "artist", "") or "",
            "app": getattr(session, "source_app_user_model_id", "") or "",
        }

    try:
        return _run_coro(_fetch())
    except Exception as exc:
        logger.debug("SMTC get_media_state failed: %s", exc)
        return {"ok": False, "available": True, "error": str(exc)[:120]}


def media_action(action: str) -> dict[str, Any]:
    """Execute a media transport action: play | pause | toggle | next | previous."""
    act = (action or "").strip().lower()
    if act not in {"play", "pause", "toggle", "next", "previous"}:
        return {"ok": False, "error": f"Unsupported media action: {act}"}

    MediaManager = _import_smtc()
    if MediaManager is None:
        return {
            "ok": False,
            "available": False,
            "error": "winrt-Windows.Media.Control is not installed",
        }

    async def _exec():
        session = await _get_current_session()
        if session is None:
            return {"ok": False, "available": True, "error": "No active media session"}
        if act == "play":
            res = await session.try_play_async()
        elif act == "pause":
            res = await session.try_pause_async()
        elif act == "toggle":
            res = await session.try_toggle_play_pause_async()
        elif act == "next":
            res = await session.try_skip_next_async()
        else:
            res = await session.try_skip_previous_async()
        return {"ok": bool(res), "available": True, "action": act}

    try:
        return _run_coro(_exec())
    except Exception as exc:
        logger.debug("SMTC media_action(%s) failed: %s", act, exc)
        return {"ok": False, "available": True, "error": str(exc)[:120]}


def open_spotify_uri(query_or_uri: str) -> dict[str, Any]:
    """Launch a Spotify search or spotify: URI via the OS protocol handler."""
    raw = (query_or_uri or "").strip()
    if not raw:
        return {"ok": False, "error": "Query or URI is required"}
    if raw.lower().startswith("spotify:"):
        uri = raw
    else:
        uri = "spotify:search:" + urllib.parse.quote(raw)
    try:
        if os.name == "nt":
            os.startfile(uri)  # type: ignore[attr-defined]
        else:
            webbrowser.open(uri)
        return {"ok": True, "uri": uri}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120], "uri": uri}
