"""Fast Clean Web Reader with SSRF Guard, Trafilatura Extraction, and On-Demand JS Fallback.

- Blocks non-HTTP(S) schemes and loopback/private/link-local IPs.
- Fetches via httpx (10s timeout, 2 MB cap) and extracts Markdown via trafilatura.
- Falls back to isolated headless Playwright (msedge -> chrome) only when text < 250 chars.
- Trims cleanly at paragraph boundaries and wraps untrusted output in <web_content>.
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from typing import Any, Optional
from urllib.parse import urlparse

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

_MAX_BODY_BYTES = 2 * 1024 * 1024
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _is_blocked_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        return bool(
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except Exception:
        return True


def validate_safe_url(url: str) -> tuple[bool, Optional[str]]:
    """Allow only public http:// and https:// URLs; block private/loopback/link-local IPs."""
    raw = (url or "").strip()
    if not raw:
        return False, "URL is required."
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        return False, f"Blocked URL scheme '{parsed.scheme}'; only http/https allowed."
    host = (parsed.hostname or "").strip()
    if not host:
        return False, "Invalid URL hostname."
    if host.lower() in {"localhost", "localhost.localdomain"}:
        return False, f"Blocked loopback host '{host}'."

    try:
        ipaddress.ip_address(host)
        if _is_blocked_ip(host):
            return False, f"Blocked private/loopback IP '{host}'."
        return True, None
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
        for info in infos:
            addr = info[4][0]
            if _is_blocked_ip(addr):
                return False, f"Host '{host}' resolved to blocked IP '{addr}'."
    except Exception as exc:
        return False, f"DNS resolution failed for '{host}': {type(exc).__name__}"

    return True, None


def _extract_with_trafilatura(html: str, url: str) -> dict[str, str]:
    title = ""
    author = ""
    date = ""
    text = ""
    try:
        import trafilatura  # type: ignore

        text = trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            include_links=False,
            with_metadata=True,
        ) or ""
        try:
            meta = trafilatura.extract_metadata(html, default_url=url)
            if meta is not None:
                title = str(getattr(meta, "title", "") or "")
                author = str(getattr(meta, "author", "") or "")
                date = str(getattr(meta, "date", "") or "")
        except Exception:
            pass
    except Exception:
        pass

    if not text.strip():
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            if not title and soup.title and soup.title.string:
                title = soup.title.string.strip()
            text = "\n\n".join(
                p.get_text(" ", strip=True)
                for p in soup.find_all(["p", "h1", "h2", "h3", "li"])
                if p.get_text(strip=True)
            )
            if not text:
                text = " ".join(soup.get_text(" ").split())
        except Exception:
            pass
    return {"title": title, "author": author, "date": date, "text": text.strip()}


def _trim_at_paragraph(text: str, max_chars: int) -> str:
    txt = (text or "").strip()
    if len(txt) <= max_chars:
        return txt
    cut = txt[:max_chars]
    para = cut.rfind("\n\n")
    if para > int(max_chars * 0.5):
        return cut[:para].rstrip() + "\n\n...[truncated]"
    return cut.rstrip() + "\n...[truncated]"


def _fetch_js_rendered_html(url: str, timeout_ms: int = 12000) -> Optional[str]:
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:
        return None
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(channel="msedge", headless=True)
            except Exception:
                browser = pw.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page(user_agent=_USER_AGENT)
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                try:
                    page.wait_for_load_state("networkidle", timeout=3000)
                except Exception:
                    pass
                return page.content()
            finally:
                browser.close()
    except Exception as exc:
        logger.debug("Playwright JS fallback skipped for %s: %s", url, exc)
        return None


def read_webpage(
    url: str,
    max_chars: int = 8000,
    use_browser_fallback: bool = True,
    is_local_ollama: bool = False,
) -> dict[str, Any]:
    """Fetch and cleanly extract webpage Markdown with SSRF protection & injection wrapping."""
    ok, err = validate_safe_url(url)
    if not ok:
        return {"ok": False, "url": url, "error": err}

    budget = min(int(max_chars or 8000), 3500) if is_local_ollama else max(200, int(max_chars or 8000))

    try:
        import httpx
        with httpx.Client(timeout=10.0, follow_redirects=True, headers={"User-Agent": _USER_AGENT}) as client:
            resp = client.get(url)
            resp.raise_for_status()
            final_url = str(resp.url)
            ok2, err2 = validate_safe_url(final_url)
            if not ok2:
                return {"ok": False, "url": final_url, "error": f"Redirect blocked: {err2}"}
            raw_bytes = resp.content[:_MAX_BODY_BYTES]
            encoding = resp.encoding or "utf-8"
            html = raw_bytes.decode(encoding, errors="replace")
    except Exception as exc:
        return {"ok": False, "url": url, "error": f"Fetch failed: {type(exc).__name__}"}

    extracted = _extract_with_trafilatura(html, final_url)
    method = "httpx+trafilatura"

    if len(extracted["text"]) < 250 and use_browser_fallback:
        rendered = _fetch_js_rendered_html(final_url)
        if rendered:
            js_ex = _extract_with_trafilatura(rendered, final_url)
            if len(js_ex["text"]) > len(extracted["text"]):
                extracted = js_ex
                method = "playwright+trafilatura"

    trimmed = _trim_at_paragraph(extracted["text"], budget)
    wrapped = f'<web_content source="{final_url}">\n{trimmed}\n</web_content>'

    return {
        "ok": True,
        "url": final_url,
        "title": extracted["title"],
        "author": extracted["author"],
        "date": extracted["date"],
        "method": method,
        "text": wrapped,
        "raw_chars": len(extracted["text"]),
    }


def register_web_reader_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="read_webpage",
        description="Read and extract clean Markdown from a specific public http/https URL (with SSRF protection and JS fallback).",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "max_chars": {"type": "integer", "default": 8000, "minimum": 200, "maximum": 24000},
                "use_browser_fallback": {"type": "boolean", "default": True},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        handler=read_webpage,
        tier=1,
    ))
