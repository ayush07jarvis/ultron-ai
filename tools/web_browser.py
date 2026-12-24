"""Active Browser Tab Reader & Safe Browser URL Opener (`tools/web_browser.py`).

- `read_active_browser_tab()`: detects Chrome, Edge, Firefox, Brave, Arc, or Zen Browser,
  safely grabs the current URL (UIA address bar first, fallback Ctrl+L -> Ctrl+C while
  restoring the user's previous clipboard), then calls `read_webpage()`.
- `open_url_in_browser(url)`: validates http/https scheme and opens URL in default browser.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import time
import webbrowser
from typing import Any, Optional
from urllib.parse import urlparse

from tools import desktop_control, uia_inspector
from tools.registry import Tool, ToolRegistry
from tools.system_tools import read_clipboard, write_clipboard
from tools.web_reader import read_webpage

logger = logging.getLogger(__name__)

BROWSER_PROCESS_MAP: dict[str, str] = {
    "chrome.exe": "Chrome",
    "msedge.exe": "Edge",
    "firefox.exe": "Firefox",
    "brave.exe": "Brave",
    "arc.exe": "Arc",
    "zen.exe": "Zen Browser",
}

BROWSER_TITLE_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("google chrome", "Chrome"),
    ("chrome", "Chrome"),
    ("microsoft edge", "Edge"),
    ("edge", "Edge"),
    ("mozilla firefox", "Firefox"),
    ("firefox", "Firefox"),
    ("brave", "Brave"),
    ("arc", "Arc"),
    ("zen browser", "Zen Browser"),
)

_ADDRESS_BAR_HINTS = ("address", "search with", "search or enter", "url", "location")


def _foreground_process_name() -> str:
    if os.name != "nt":
        return ""
    try:
        import psutil
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        return (psutil.Process(int(pid.value)).name() or "").lower()
    except Exception:
        return ""


def get_foreground_browser_info() -> dict[str, Any]:
    """Identify whether the current foreground window is a supported browser."""
    title = desktop_control._foreground_title()
    proc = _foreground_process_name()

    if proc in BROWSER_PROCESS_MAP:
        return {"is_browser": True, "browser": BROWSER_PROCESS_MAP[proc], "title": title, "process": proc}

    low_title = (title or "").lower()
    for kw, label in BROWSER_TITLE_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", low_title):
            return {"is_browser": True, "browser": label, "title": title, "process": proc}

    return {"is_browser": False, "browser": "", "title": title, "process": proc}


def _normalize_url(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s or " " in s:
        return None
    if re.match(r"^https?://", s, flags=re.IGNORECASE):
        return s
    if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}(?:/.*)?$", s, flags=re.IGNORECASE):
        return "https://" + s
    return None


def _extract_url_via_uia() -> Optional[str]:
    """Read browser address bar URL via UIA without touching the clipboard."""
    try:
        snap = uia_inspector.inspect_active_window(max_depth=10, max_nodes=220, timeout_sec=1.5)
        if not snap.get("ok"):
            return None
        handles = snap.get("_handles") or {}
        for ctrl_meta in snap.get("controls") or []:
            ctype = str(ctrl_meta.get("control_type") or "")
            name = str(ctrl_meta.get("name") or "").lower()
            if ctype not in ("Edit", "ComboBox"):
                continue
            if not any(h in name for h in _ADDRESS_BAR_HINTS):
                continue
            handle = handles.get(ctrl_meta.get("id"))
            if handle is None:
                continue
            val = ""
            try:
                if hasattr(handle, "legacy_properties"):
                    val = str((handle.legacy_properties() or {}).get("Value") or "")
            except Exception:
                pass
            if not val:
                try:
                    val = str(handle.window_text() or "")
                except Exception:
                    pass
            norm = _normalize_url(val)
            if norm:
                return norm
    except Exception as exc:
        logger.debug("UIA URL extraction skipped: %s", exc)
    return None


def _extract_url_via_hotkey(expected_title: Optional[str]) -> Optional[str]:
    """Copy current URL via Ctrl+L -> Ctrl+C and restore the user's previous clipboard."""
    prev_clip_res = read_clipboard()
    had_prev = bool(prev_clip_res.get("ok"))
    prev_clip = str(prev_clip_res.get("text") or "")

    try:
        write_clipboard("")
        r1 = desktop_control.send_hotkey("ctrl", "l", expected_window=expected_title)
        if not r1.get("ok"):
            return None
        time.sleep(0.12)
        r2 = desktop_control.send_hotkey("ctrl", "c", expected_window=expected_title)
        if not r2.get("ok"):
            return None
        time.sleep(0.12)
        copied = str((read_clipboard() or {}).get("text") or "")
        return _normalize_url(copied)
    finally:
        if had_prev:
            try:
                write_clipboard(prev_clip)
            except Exception:
                pass


def read_active_browser_tab(max_chars: int = 8000) -> dict[str, Any]:
    """Read the webpage currently open in the active foreground browser tab."""
    info = get_foreground_browser_info()
    if not info.get("is_browser"):
        return {
            "ok": False,
            "error": (
                "Active foreground window is not a supported browser "
                "(Chrome, Edge, Firefox, Brave, Arc, or Zen Browser)."
            ),
            "foreground_title": info.get("title", ""),
        }

    url = _extract_url_via_uia()
    method = "uia"
    if not url:
        expected = info.get("title") or info.get("browser") or None
        url = _extract_url_via_hotkey(expected_title=expected)
        method = "hotkey_clipboard"

    if not url:
        return {
            "ok": False,
            "browser": info["browser"],
            "error": f"Could not extract an HTTP/HTTPS URL from {info['browser']}.",
        }

    page = read_webpage(url, max_chars=max_chars)
    if not page.get("ok"):
        return {"ok": False, "browser": info["browser"], "url": url, "method": method, **page}

    return {
        "ok": True,
        "browser": info["browser"],
        "method": method,
        "url": page.get("url", url),
        "title": page.get("title", info.get("title", "")),
        "text": page.get("text", ""),
    }


def open_url_in_browser(url: str) -> dict[str, Any]:
    """Validate HTTP/HTTPS URL scheme and open it in the user's default browser."""
    raw = (url or "").strip()
    if not raw:
        return {"ok": False, "error": "URL is required."}
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return {"ok": False, "error": f"Blocked URL '{raw}'; only http:// and https:// URLs are allowed."}
    try:
        webbrowser.open(raw)
        return {"ok": True, "opened": raw}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120], "url": raw}


def register_web_browser_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="read_active_browser_tab",
        description=(
            "Read the active tab in Chrome, Edge, Firefox, Brave, Arc, or Zen Browser. "
            "Use when the user says 'Summarize this page' or asks about the current article."
        ),
        parameters={
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer", "default": 8000, "minimum": 500, "maximum": 24000}
            },
            "additionalProperties": False,
        },
        handler=read_active_browser_tab,
        tier=1,
    ))
    registry.register(Tool(
        name="open_url_in_browser",
        description="Open a validated http:// or https:// URL in the user's default web browser.",
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
            "additionalProperties": False,
        },
        handler=open_url_in_browser,
        tier=1,
    ))
