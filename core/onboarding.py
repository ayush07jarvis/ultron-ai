"""Permission-based zero-config onboarding & auto-setup engine (Milestone 16).

Rules:
- No auto-installer, browser launch, or profile creation runs unless the user
  has explicitly granted permission for that module.
- Secrets are persisted only via core/secrets.py (Windows Credential Manager).
- Non-secret metadata and permission states live in data/user_prefs.json.
"""
from __future__ import annotations

import imaplib
import logging
import os
import re
import smtplib
import subprocess
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

from core import secrets
from core.user_prefs import ONBOARDING_MODULES, UserPrefs

logger = logging.getLogger(__name__)

ALLOWLISTED_LINKS: dict[str, str] = {
    "google_app_passwords": "https://myaccount.google.com/apppasswords",
    "composio_connect": "https://connect.composio.dev",
    "ollama": "https://ollama.com/download",
}

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
DEFAULT_COMPOSIO_MCP_URL = "https://connect.composio.dev/mcp"


def whatsapp_profile_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ULTRON" / "profiles" / "whatsapp"


def open_allowlisted_link(link_id: str) -> dict[str, Any]:
    url = ALLOWLISTED_LINKS.get((link_id or "").strip().lower())
    if not url:
        return {"ok": False, "error": f"Link '{link_id}' is not allowlisted"}
    try:
        webbrowser.open(url)
        return {"ok": True, "link_id": link_id, "url": url}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120]}


def _load_prefs(prefs: Optional[UserPrefs] = None) -> UserPrefs:
    if prefs is not None:
        return prefs
    p = UserPrefs("data/user_prefs.json")
    p.load()
    return p


def get_permission(module: str, prefs: Optional[UserPrefs] = None) -> str:
    p = _load_prefs(prefs)
    return str((p.data.get("onboarding_permissions") or {}).get(module, "not_asked"))


def set_permission(module: str, action: str, prefs: Optional[UserPrefs] = None) -> dict[str, Any]:
    if module not in ONBOARDING_MODULES:
        return {"ok": False, "error": f"Unknown module: {module}"}
    act = (action or "").strip().lower()
    mapping = {"allow": "granted", "deny": "denied", "reset": "not_asked"}
    if act not in mapping:
        return {"ok": False, "error": f"Invalid action: {action}"}
    p = _load_prefs(prefs)
    perms = dict(p.data.get("onboarding_permissions") or {})
    perms[module] = mapping[act]
    p.update({"onboarding_permissions": perms})
    return {"ok": True, "module": module, "permission": perms[module]}


def _require_permission(module: str, prefs: Optional[UserPrefs] = None) -> Optional[dict[str, Any]]:
    state = get_permission(module, prefs=prefs)
    if state != "granted":
        return {
            "ok": False,
            "error": f"Permission not granted for '{module}' (current: {state}). Enable it in Settings.",
            "permission": state,
        }
    return None


# --- a) Local AI (Ollama) ---------------------------------------------------

def probe_ollama(base_url: str = DEFAULT_OLLAMA_URL, timeout: float = 2.0) -> dict[str, Any]:
    base = base_url.rstrip("/")
    urls = [base + "/api/tags", base + "/v1/models", base + "/models"]
    last_status = None
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                if resp.status == 200:
                    return {"ok": True, "running": True, "url": base_url}
                last_status = resp.status
        except Exception:
            continue
    if last_status is not None:
        return {"ok": False, "running": False, "status": last_status}
    return {"ok": False, "running": False}


def setup_local_ai(
    model: str = DEFAULT_OLLAMA_MODEL,
    base_url: str = DEFAULT_OLLAMA_URL,
    prefs: Optional[UserPrefs] = None,
) -> dict[str, Any]:
    blocked = _require_permission("local_ai", prefs=prefs)
    if blocked:
        return blocked
    probe = probe_ollama(base_url)
    if probe.get("running"):
        return {"ok": True, "installed": True, "running": True, "model": model}
    try:
        res = subprocess.run(
            [
                "winget", "install", "-e", "--id", "Ollama.Ollama",
                "--accept-package-agreements", "--accept-source-agreements",
            ],
            capture_output=True,
            text=True,
            timeout=600,
        )
        if res.returncode != 0:
            return {"ok": False, "error": f"winget failed (exit {res.returncode})"}
        subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["ollama", "pull", model], capture_output=True, text=True, timeout=600)
        return {"ok": True, "installed": True, "running": True, "model": model}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


# --- b) Zero-Auth Media SMTC -----------------------------------------------

def setup_media_smtc(prefs: Optional[UserPrefs] = None) -> dict[str, Any]:
    blocked = _require_permission("media_smtc", prefs=prefs)
    if blocked:
        return blocked
    from integrations import media_smtc
    avail = media_smtc.is_available()
    return {
        "ok": avail,
        "available": avail,
        "message": "Ready (zero-auth SMTC)" if avail else "Install winrt-Windows.Media.Control for media control",
    }


# --- c) Guided Milestone 15 Gmail App Password Wizard ----------------------

def clean_app_password(raw: str) -> str:
    return re.sub(r"\s+", "", raw or "")


def setup_gmail_app_password(
    email: str,
    app_password: str,
    poll_interval: int = 120,
    dry_run: bool = True,
    prefs: Optional[UserPrefs] = None,
    imap_host: str = "imap.gmail.com",
    imap_port: int = 993,
    smtp_host: str = "smtp.gmail.com",
    smtp_port: int = 587,
) -> dict[str, Any]:
    """Validate and store a Gmail App Password in keyring.

    Refuses to save if the cleaned password is not 16 chars or if live
    read-only IMAP login or SMTP STARTTLS login fails.
    """
    addr = (email or "").strip()
    if not addr or "@" not in addr:
        return {"ok": False, "error": "A valid email address is required."}

    cleaned = clean_app_password(app_password)
    if len(cleaned) != 16:
        return {
            "ok": False,
            "error": "App Password must be exactly 16 characters (spaces are stripped automatically).",
        }

    # Live read-only IMAP verification
    try:
        imap = imaplib.IMAP4_SSL(imap_host, imap_port, timeout=10)
        try:
            imap.login(addr, cleaned)
            imap.select("INBOX", readonly=True)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    except Exception as exc:
        return {"ok": False, "stage": "imap", "error": f"IMAP login failed: {type(exc).__name__}"}

    # Live SMTP STARTTLS verification (no email sent)
    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(addr, cleaned)
    except Exception as exc:
        return {"ok": False, "stage": "smtp", "error": f"SMTP login failed: {type(exc).__name__}"}

    # Persist secrets ONLY after both live checks pass
    saved_imap = secrets.set_secret("imap_password", cleaned)
    saved_smtp = secrets.set_secret("smtp_password", cleaned)
    if not (saved_imap and saved_smtp):
        return {"ok": False, "stage": "keyring", "error": "Failed to save credentials to OS keyring."}

    p = _load_prefs(prefs)
    perms = dict(p.data.get("onboarding_permissions") or {})
    perms["email_local"] = "granted"
    p.update({
        "onboarding_permissions": perms,
        "email_user": addr,
        "email_poll_interval_sec": max(0, int(poll_interval)),
        "email_dry_run": bool(dry_run),
    })
    return {
        "ok": True,
        "email": addr,
        "poll_interval": max(0, int(poll_interval)),
        "dry_run": bool(dry_run),
        "storage": "keyring",
    }


# --- d) On-Demand Isolated Web WhatsApp (Playwright) -----------------------

def launch_whatsapp_qr(prefs: Optional[UserPrefs] = None, idle_timeout_sec: int = 120) -> dict[str, Any]:
    blocked = _require_permission("web_whatsapp", prefs=prefs)
    if blocked:
        return blocked
    profile = whatsapp_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:
        return {"ok": False, "error": "Playwright is not installed. Run: pip install playwright"}

    try:
        with sync_playwright() as pw:
            try:
                ctx = pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile),
                    channel="msedge",
                    headless=False,
                )
            except Exception:
                ctx = pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile),
                    channel="chrome",
                    headless=False,
                )
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(min(idle_timeout_sec, 120) * 1000)
            finally:
                ctx.close()
        return {"ok": True, "profile_dir": str(profile)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


# --- e) Optional Composio MCP Connector ------------------------------------

def configure_composio(
    enabled: bool,
    mcp_url: str = DEFAULT_COMPOSIO_MCP_URL,
    api_key: Optional[str] = None,
    prefs: Optional[UserPrefs] = None,
) -> dict[str, Any]:
    p = _load_prefs(prefs)
    url = (mcp_url or DEFAULT_COMPOSIO_MCP_URL).strip() or DEFAULT_COMPOSIO_MCP_URL
    if api_key is not None and api_key.strip() != "":
        secrets.set_secret("composio_api_key", api_key.strip())
    perms = dict(p.data.get("onboarding_permissions") or {})
    if enabled:
        perms["composio_mcp"] = "granted"
    p.update({
        "composio_enabled": bool(enabled),
        "composio_mcp_url": url,
        "onboarding_permissions": perms,
    })
    return {
        "ok": True,
        "enabled": bool(enabled),
        "mcp_url": url,
        "api_key_set": secrets.has_secret("composio_api_key"),
    }


def test_composio_connection(mcp_url: Optional[str] = None, timeout: float = 4.0) -> dict[str, Any]:
    url = (mcp_url or DEFAULT_COMPOSIO_MCP_URL).strip()
    headers: dict[str, str] = {}
    api_key = secrets.get_secret("composio_api_key")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": 200 <= resp.status < 400, "status": resp.status, "url": url}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "url": url}


# --- Aggregated Status (NO SECRETS) ----------------------------------------

def configure_web_search(
    default_provider: str = "auto",
    searxng_url: Optional[str] = None,
    tavily_api_key: Optional[str] = None,
    brave_api_key: Optional[str] = None,
    prefs: Optional[UserPrefs] = None,
) -> dict[str, Any]:
    p = _load_prefs(prefs)
    prov = (default_provider or "auto").strip().lower()
    if prov not in ("auto", "ddgs", "tavily", "brave", "searxng"):
        return {"ok": False, "error": f"Unsupported provider '{default_provider}'."}
    patch: dict[str, Any] = {"web_search_provider": prov}
    if searxng_url is not None:
        patch["searxng_url"] = searxng_url.strip()
    if tavily_api_key is not None and tavily_api_key.strip() != "":
        secrets.set_secret("tavily_api_key", tavily_api_key.strip())
    if brave_api_key is not None and brave_api_key.strip() != "":
        secrets.set_secret("brave_api_key", brave_api_key.strip())
    p.update(patch)
    return {
        "ok": True,
        "default_provider": p.data.get("web_search_provider", "auto"),
        "searxng_url": p.data.get("searxng_url", ""),
        "tavily_key_set": secrets.has_secret("tavily_api_key", "TAVILY_API_KEY"),
        "brave_key_set": secrets.has_secret("brave_api_key", "BRAVE_API_KEY"),
    }


def get_onboarding_status(prefs: Optional[UserPrefs] = None) -> dict[str, Any]:
    p = _load_prefs(prefs)
    perms = dict(p.data.get("onboarding_permissions") or {})

    ollama_probe = probe_ollama(timeout=1.0)
    try:
        from integrations import media_smtc
        smtc_avail = media_smtc.is_available()
    except Exception:
        smtc_avail = False

    email_user = str(p.data.get("email_user") or "")
    email_has_secret = secrets.has_secret("imap_password", "IMAP_PASSWORD") or secrets.has_secret("smtp_password", "SMTP_PASSWORD")
    email_configured = bool(email_user or os.environ.get("IMAP_USER")) and email_has_secret

    wa_exists = whatsapp_profile_dir().exists()
    composio_enabled = bool(p.data.get("composio_enabled", False))
    composio_key_set = secrets.has_secret("composio_api_key", "COMPOSIO_API_KEY")

    return {
        "demo_mode": bool(p.data.get("demo_mode", False)),
        "onboarding_skipped": bool(p.data.get("onboarding_skipped", False)),
        "keyring_available": secrets.keyring_available(),
        "modules": {
            "local_ai": {
                "permission": perms.get("local_ai", "not_asked"),
                "status": "Connected" if ollama_probe.get("running") else "Not Configured",
                "running": bool(ollama_probe.get("running")),
                "default_model": str(p.data.get("ollama_default_model") or DEFAULT_OLLAMA_MODEL),
            },
            "media_smtc": {
                "permission": perms.get("media_smtc", "not_asked"),
                "status": "Ready" if smtc_avail else "Not Configured",
                "available": smtc_avail,
            },
            "email_local": {
                "permission": perms.get("email_local", "not_asked"),
                "status": ("Dry-Run" if p.data.get("email_dry_run", True) else "Connected") if email_configured else "Not Configured",
                "configured": email_configured,
                "email_user": email_user,
                "poll_interval_sec": int(p.data.get("email_poll_interval_sec", 120)),
                "dry_run": bool(p.data.get("email_dry_run", True)),
            },
            "web_whatsapp": {
                "permission": perms.get("web_whatsapp", "not_asked"),
                "status": "Ready" if wa_exists else "Not Configured",
                "profile_exists": wa_exists,
            },
            "composio_mcp": {
                "permission": perms.get("composio_mcp", "not_asked"),
                "status": "Connected" if (composio_enabled and composio_key_set) else ("Ready" if composio_enabled else "Not Configured"),
                "enabled": composio_enabled,
                "mcp_url": str(p.data.get("composio_mcp_url") or DEFAULT_COMPOSIO_MCP_URL),
                "api_key_set": composio_key_set,
            },
        },
        "web_search": {
            "default_provider": str(p.data.get("web_search_provider") or "auto"),
            "searxng_url": str(p.data.get("searxng_url") or ""),
            "tavily_key_set": secrets.has_secret("tavily_api_key", "TAVILY_API_KEY"),
            "brave_key_set": secrets.has_secret("brave_api_key", "BRAVE_API_KEY"),
        },
    }
