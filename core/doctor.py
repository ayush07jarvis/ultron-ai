from __future__ import annotations

import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from config import load_settings


def _mask_name(name: str, keep: int = 4) -> str:
    name = (name or "").strip()
    if not name:
        return "(missing)"
    if len(name) <= keep * 2:
        return name[0] + "***" + name[-1]
    return name[:keep] + "..." + name[-keep:]


def _status(ok: bool | None, warn: bool = False) -> str:
    if ok is True:
        return "PASS"
    if warn:
        return "WARN"
    return "FAIL"


def check_env_and_llm() -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        s = load_settings()
        provider = (s.llm_provider or "").strip() or "(missing)"
        base = (s.llm_base_url or "").strip()
        model = (s.llm_model or "").strip()
        key = (s.llm_api_key or "").strip()
        base_host = ""
        try:
            from urllib.parse import urlparse
            base_host = urlparse(base).hostname or ""
        except Exception:
            base_host = ""
        if not key:
            return {"name": "Env & Live LLM Ping", "status": "FAIL", "detail": f"provider={provider} model={_mask_name(model)} base={base_host or '(missing)'} key=MISSING"}
        if not base:
            return {"name": "Env & Live LLM Ping", "status": "FAIL", "detail": f"provider={provider} model={_mask_name(model)} base=MISSING key=SET"}
        if not model:
            return {"name": "Env & Live LLM Ping", "status": "FAIL", "detail": f"provider={provider} model=MISSING base={base_host} key=SET"}
        try:
            from openai import OpenAI
            client = OpenAI(api_key=key, base_url=base, timeout=10.0, max_retries=0)

            def _ping(max_tokens: int):
                resp = client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Reply with the word OK only."}],
                    max_tokens=max_tokens,
                    temperature=0,
                )
                content = ""
                finish_reason = None
                try:
                    content = (resp.choices[0].message.content or "").strip()
                    finish_reason = getattr(resp.choices[0], "finish_reason", None)
                except Exception:
                    content = ""
                return content, finish_reason

            # Some Gemini-compatible endpoints emit empty content when max_tokens is too small
            # (reasoning/token budgeting). Retry once with a slightly larger budget.
            content, finish_reason = _ping(max_tokens=8)
            if not content:
                content, finish_reason = _ping(max_tokens=32)
            ms = (time.perf_counter() - t0) * 1000
            if not content:
                reason = f", finish_reason={finish_reason}" if finish_reason else ""
                return {"name": "Env & Live LLM Ping", "status": "FAIL", "detail": f"HTTP 200 but empty reply{reason} ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"}
            return {"name": "Env & Live LLM Ping", "status": "PASS", "detail": f"HTTP 200 ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"}

        except Exception as e:
            ms = (time.perf_counter() - t0) * 1000
            msg = str(e)
            low = msg.lower()
            status = "FAIL"
            if "401" in low or "403" in low or "unauthorized" in low or "forbidden" in low:
                detail = f"auth error (HTTP 401/403) ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"
            elif "404" in low or "not found" in low:
                detail = f"model/base not found (HTTP 404) ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"
            elif "timeout" in low or "timed out" in low:
                detail = f"timeout/offline ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"
            elif "connection" in low or "name or service not known" in low or "unreachable" in low:
                detail = f"offline/connection error ({ms:.0f}ms) model={_mask_name(model)} base={base_host}"
            else:
                # redact anything that looks like a key by not including full message if long
                safe = msg[:120].replace(key, "***REDACTED***") if key else msg[:120]
                detail = f"error ({ms:.0f}ms) model={_mask_name(model)} base={base_host}: {safe}"
            return {"name": "Env & Live LLM Ping", "status": status, "detail": detail}
    except Exception as e:
        return {"name": "Env & Live LLM Ping", "status": "FAIL", "detail": f"config/load error: {str(e)[:120]}"}


def check_audio() -> dict[str, Any]:
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        inputs = [d for d in devices if int(d.get("max_input_channels", 0) or 0) > 0]
        outputs = [d for d in devices if int(d.get("max_output_channels", 0) or 0) > 0]
        try:
            di, do = sd.default.device
        except Exception:
            di, do = None, None
        in_ok = len(inputs) > 0
        out_ok = len(outputs) > 0
        if in_ok and out_ok:
            return {"name": "Audio Hardware", "status": "PASS", "detail": f"inputs={len(inputs)} outputs={len(outputs)} default_in={di} default_out={do}"}
        if in_ok or out_ok:
            return {"name": "Audio Hardware", "status": "WARN", "detail": f"inputs={len(inputs)} outputs={len(outputs)} default_in={di} default_out={do}"}
        return {"name": "Audio Hardware", "status": "WARN", "detail": "no input/output audio devices detected (headless?)"}
    except Exception as e:
        return {"name": "Audio Hardware", "status": "WARN", "detail": f"audio check unavailable: {str(e)[:120]}"}


def check_tts() -> dict[str, Any]:
    local_ok = False
    local_detail = []
    try:
        import pyttsx3  # noqa: F401
        local_ok = True
        local_detail.append("pyttsx3")
    except Exception:
        pass
    try:
        import shutil as _sh
        if _sh.which("powershell") or _sh.which("pwsh"):
            local_detail.append("windows-sapi-available")
            local_ok = True
    except Exception:
        pass

    edge_ok = None
    edge_note = "not tested"
    try:
        # lightweight reachability: import + DNS/TLS handshake via short request is overkill; do a tiny synthesis timeout
        import asyncio
        import edge_tts

        async def _ping():
            comm = edge_tts.Communicate("ok", "en-US-ChristopherNeural")
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    return True
            return False
        edge_ok = asyncio.run(asyncio.wait_for(_ping(), timeout=8.0))
        edge_note = "reachable"
    except Exception as e:
        edge_ok = False
        msg = str(e).lower()
        if "timeout" in msg:
            edge_note = "timeout/offline"
        else:
            edge_note = "unreachable"

    if edge_ok and local_ok:
        return {"name": "Voice & TTS", "status": "PASS", "detail": f"edge-tts={edge_note}; local fallback={'+'.join(local_detail) or 'yes'}"}
    if edge_ok or local_ok:
        return {"name": "Voice & TTS", "status": "WARN", "detail": f"edge-tts={edge_note}; local fallback={'+'.join(local_detail) or 'missing'}"}
    return {"name": "Voice & TTS", "status": "WARN", "detail": f"edge-tts={edge_note}; local fallback=missing"}


def check_voiceprint() -> dict[str, Any]:
    try:
        s = load_settings()
        path = Path(s.voiceprint_path)
        enrolled = path.exists() and path.stat().st_size > 0
        mode = getattr(s, "voiceprint_mode", "auto")
        if enrolled:
            return {"name": "Voiceprint Lock", "status": "PASS", "detail": f"enrolled=yes mode={mode} path={path}"}
        return {"name": "Voiceprint Lock", "status": "WARN", "detail": f"enrolled=no mode={mode} path={path}"}
    except Exception as e:
        return {"name": "Voiceprint Lock", "status": "WARN", "detail": f"check failed: {str(e)[:120]}"}


def check_ollama() -> dict[str, Any]:
    try:
        s = load_settings()
        base = (getattr(s, "ollama_base_url", "") or "http://127.0.0.1:11434").rstrip("/")
        model = (getattr(s, "ollama_model", "") or "").strip()
        import httpx

        def _ollama_models(data: dict[str, Any]) -> list[str]:
            out: list[str] = []
            for m in (data.get("models") or []):
                name = m.get("name") or m.get("model") or m.get("id")
                if name:
                    out.append(str(name))
            return out

        def _openai_models(data: dict[str, Any]) -> list[str]:
            out: list[str] = []
            for m in (data.get("data") or []):
                name = m.get("id") or m.get("name")
                if name:
                    out.append(str(name))
            return out

        with httpx.Client(timeout=3.0) as client:
            # 1) Ollama native endpoint
            try:
                r = client.get(base + "/api/tags")
            except Exception:
                r = None
            if r is not None and r.status_code == 200:
                data = r.json() if r.content else {}
                models = _ollama_models(data)
                source = "ollama"
            else:
                # 2) OpenAI-compatible endpoint (Magnitude/local servers)
                models = []
                source = "openai-compatible"
                openai_urls = [base + "/v1/models", base + "/models"]
                rr = None
                for url in openai_urls:
                    try:
                        cand = client.get(url)
                    except Exception:
                        continue
                    if cand.status_code == 200:
                        rr = cand
                        break
                    if rr is None:
                        rr = cand
                if rr is None or rr.status_code != 200:
                    status = rr.status_code if rr is not None else "unreachable"
                    return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": f"not ready (HTTP {status}) base={base}"}
                data = rr.json() if rr.content else {}
                models = _openai_models(data)

            if not model:
                return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": f"running but OLLAMA_MODEL missing; models={len(models)} ({source})"}
            found = any(model == m or m.startswith(model + ":") or model.startswith(m + ":") for m in models)
            if found:
                return {"name": "Offline Core (Ollama)", "status": "PASS", "detail": f"running; model available: {model} ({source})"}
            return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": f"running but model not found: {model} (installed={len(models)}, {source})"}
    except Exception as e:
        msg = str(e).lower()
        if "connect" in msg or "timeout" in msg or "refused" in msg:
            return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": "not running/unreachable (optional)"}
        return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": f"check failed: {str(e)[:120]}"}


def check_telegram() -> dict[str, Any]:
    try:
        s = load_settings()
        token = (getattr(s, "ultron_telegram_token", "") or "").strip()
        allowed = (getattr(s, "ultron_allowed_telegram_ids", "") or "").strip()
        if not token or not allowed:
            return {"name": "Telegram Bridge", "status": "WARN", "detail": "NOT CONFIGURED (token/allowed IDs missing)"}
        # optional getMe (no token printed)
        try:
            import httpx
            with httpx.Client(timeout=5.0) as client:
                r = client.get(f"https://api.telegram.org/bot{token}/getMe")
            if r.status_code == 200:
                data = r.json() if r.content else {}
                ok = bool(data.get("ok"))
                username = ((data.get("result") or {}).get("username") or "")
                if ok:
                    return {"name": "Telegram Bridge", "status": "PASS", "detail": f"CONFIGURED (getMe ok, bot=@{username})" if username else "CONFIGURED (getMe ok)"}
                return {"name": "Telegram Bridge", "status": "WARN", "detail": "CONFIGURED but getMe returned not-ok"}
            return {"name": "Telegram Bridge", "status": "WARN", "detail": f"CONFIGURED but getMe HTTP {r.status_code}"}
        except Exception as e:
            return {"name": "Telegram Bridge", "status": "WARN", "detail": f"CONFIGURED (getMe check failed: {str(e)[:80]})"}
    except Exception as e:
        return {"name": "Telegram Bridge", "status": "WARN", "detail": f"check failed: {str(e)[:120]}"}


def check_mcp() -> dict[str, Any]:
    try:
        p = Path("mcp_servers.json")
        if not p.exists():
            return {"name": "MCP Servers", "status": "WARN", "detail": "mcp_servers.json not found"}
        raw = json.loads(p.read_text(encoding="utf-8"))
        servers = raw.get("servers", []) if isinstance(raw, dict) else []
        if not servers:
            return {"name": "MCP Servers", "status": "WARN", "detail": "no MCP servers configured"}
        parts = []
        any_fail = False
        for s in servers:
            name = s.get("name", "?")
            enabled = bool(s.get("enabled", True))
            cmd = str(s.get("command", "") or "").strip()
            cmd_ok = True
            if enabled and cmd:
                # on windows npx may be npx.cmd
                resolved = shutil.which(cmd) or (shutil.which(cmd + ".cmd") if os.name == "nt" else None)
                cmd_ok = resolved is not None
            state = "enabled" if enabled else "disabled"
            if enabled and not cmd_ok:
                state += "/missing-cmd"
                any_fail = True
            parts.append(f"{name}:{state}")
        status = "WARN" if any_fail else "PASS"
        return {"name": "MCP Servers", "status": status, "detail": "; ".join(parts)}
    except Exception as e:
        return {"name": "MCP Servers", "status": "WARN", "detail": f"check failed: {str(e)[:120]}"}


def check_email() -> dict[str, Any]:
    try:
        s = load_settings()
        imap_host = (getattr(s, 'imap_host', '') or '').strip()
        imap_user = (getattr(s, 'imap_user', '') or '').strip()
        imap_pass = (getattr(s, 'imap_password', '') or '').strip()
        smtp_host = (getattr(s, 'smtp_host', '') or '').strip()
        smtp_user = (getattr(s, 'smtp_user', '') or '').strip()
        smtp_pass = (getattr(s, 'smtp_password', '') or '').strip()
        if not (imap_host and imap_user and imap_pass) and not (smtp_host and smtp_user and smtp_pass):
            return {"name": "Email (IMAP/SMTP)", "status": "WARN", "detail": "NOT CONFIGURED (IMAP/SMTP missing)"}
        parts = []
        # IMAP reachability
        if imap_host and imap_user and imap_pass:
            try:
                import imaplib, socket
                port = int(getattr(s, 'imap_port', 993) or 993)
                use_ssl = bool(getattr(s, 'imap_use_ssl', True))
                timeout = 5.0
                if use_ssl:
                    m = imaplib.IMAP4_SSL(imap_host, port, timeout=timeout)
                else:
                    m = imaplib.IMAP4(imap_host, port)
                    m.sock.settimeout(timeout)
                m.login(imap_user, imap_pass)
                try:
                    m.logout()
                except Exception:
                    pass
                parts.append("imap=ok")
            except Exception as e:
                msg = str(e).lower()
                if 'auth' in msg or 'login' in msg or 'invalid' in msg:
                    parts.append("imap=auth-fail")
                elif 'timeout' in msg or 'timed out' in msg:
                    parts.append("imap=timeout")
                else:
                    parts.append("imap=unreachable")
        else:
            parts.append("imap=not-configured")
        # SMTP reachability (no email sent)
        if smtp_host and smtp_user and smtp_pass:
            try:
                import smtplib
                with smtplib.SMTP(smtp_host, int(getattr(s, 'smtp_port', 587) or 587), timeout=5) as smtp:
                    smtp.ehlo()
                    smtp.starttls()
                    smtp.ehlo()
                    smtp.login(smtp_user, smtp_pass)
                parts.append("smtp=ok")
            except Exception as e:
                msg = str(e).lower()
                if 'auth' in msg or 'login' in msg or 'invalid' in msg:
                    parts.append("smtp=auth-fail")
                elif 'timeout' in msg or 'timed out' in msg:
                    parts.append("smtp=timeout")
                else:
                    parts.append("smtp=unreachable")
        else:
            parts.append("smtp=not-configured")
        bad = any(x.endswith(('auth-fail','timeout','unreachable')) for x in parts)
        return {"name": "Email (IMAP/SMTP)", "status": "WARN" if bad else "PASS", "detail": ", ".join(parts) + (" (dry_run=" + str(bool(getattr(s,'comms_dry_run',False))).lower() + ")")}
    except Exception as e:
        return {"name": "Email (IMAP/SMTP)", "status": "WARN", "detail": f"check failed: {str(e)[:120]}"}



def check_telephony() -> dict[str, Any]:
    try:
        s = load_settings()
        sid = (getattr(s,'twilio_account_sid','') or '').strip()
        token = (getattr(s,'twilio_auth_token','') or '').strip()
        num = (getattr(s,'twilio_phone_number','') or '').strip()
        base = (getattr(s,'public_webhook_base_url','') or '').strip()
        if not (sid and token and num):
            return {"name":"Telephony (Twilio)","status":"WARN","detail":"NOT CONFIGURED (Twilio SID/token/number missing)"}
        # light credential check (no call placed)
        try:
            import requests
            r = requests.get(f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json", auth=(sid, token), timeout=5)
            if r.status_code == 200:
                return {"name":"Telephony (Twilio)","status":"PASS","detail":f"credentials ok; webhook_base={'set' if base else 'missing'}; dry_run={str(bool(getattr(s,'comms_dry_run',False))).lower()}"}
            if r.status_code in (401,403):
                return {"name":"Telephony (Twilio)","status":"WARN","detail":"auth failed (401/403)"}
            return {"name":"Telephony (Twilio)","status":"WARN","detail":f"unexpected status HTTP {r.status_code}"}
        except Exception as e:
            msg=str(e).lower()
            return {"name":"Telephony (Twilio)","status":"WARN","detail":"timeout/offline" if 'timeout' in msg else "check failed (network)"}
    except Exception as e:
        return {"name":"Telephony (Twilio)","status":"WARN","detail":f"check failed: {str(e)[:120]}"}


def check_instagram() -> dict[str, Any]:
    try:
        s = load_settings()
        token = (getattr(s,'ig_access_token','') or '').strip()
        uid = (getattr(s,'ig_user_id','') or '').strip()
        ver = (getattr(s,'ig_graph_version','v21.0') or 'v21.0').strip()
        if not (token and uid):
            return {"name":"Instagram (Graph API)","status":"WARN","detail":"NOT CONFIGURED (IG_ACCESS_TOKEN/IG_USER_ID missing)"}
        try:
            import requests
            r = requests.get(f"https://graph.facebook.com/{ver}/{uid}", params={"fields":"id,username","access_token":token}, timeout=5)
            if r.status_code == 200:
                data=r.json() if r.content else {}
                uname=data.get('username','')
                return {"name":"Instagram (Graph API)","status":"PASS","detail":f"token ok{', @'+uname if uname else ''}"}
            return {"name":"Instagram (Graph API)","status":"WARN","detail":f"token check failed HTTP {r.status_code}"}
        except Exception:
            return {"name":"Instagram (Graph API)","status":"WARN","detail":"timeout/offline"}
    except Exception as e:
        return {"name":"Instagram (Graph API)","status":"WARN","detail":f"check failed: {str(e)[:120]}"}


def check_whatsapp() -> dict[str, Any]:
    try:
        s = load_settings()
        token = (getattr(s,'whatsapp_access_token','') or '').strip()
        pnid = (getattr(s,'whatsapp_phone_number_id','') or '').strip()
        vtok = (getattr(s,'whatsapp_verify_token','') or '').strip()
        if not (token and pnid):
            return {"name":"WhatsApp (Cloud API)","status":"WARN","detail":"NOT CONFIGURED (WHATSAPP token/phone_number_id missing)"}
        detail = f"configured; verify_token={'set' if vtok else 'missing'}"
        return {"name":"WhatsApp (Cloud API)","status":"PASS","detail":detail}
    except Exception as e:
        return {"name":"WhatsApp (Cloud API)","status":"WARN","detail":f"check failed: {str(e)[:120]}"}
def check_keyring() -> dict[str, Any]:
    try:
        from core import secrets
        avail = secrets.keyring_available()
        if avail:
            return {"name": "Keyring (Secrets)", "status": "PASS", "detail": "Windows Credential Manager / keyring available"}
        return {"name": "Keyring (Secrets)", "status": "WARN", "detail": "keyring not installed (env fallback active)"}
    except Exception as e:
        return {"name": "Keyring (Secrets)", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_media_smtc() -> dict[str, Any]:
    try:
        from integrations import media_smtc
        if media_smtc.is_available():
            return {"name": "Media SMTC (Zero-Auth)", "status": "PASS", "detail": "winrt-Windows.Media.Control available"}
        return {"name": "Media SMTC (Zero-Auth)", "status": "WARN", "detail": "NOT INSTALLED (optional: winrt-Windows.Media.Control)"}
    except Exception as e:
        return {"name": "Media SMTC (Zero-Auth)", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_web_whatsapp() -> dict[str, Any]:
    try:
        from core.onboarding import whatsapp_profile_dir
        p = whatsapp_profile_dir()
        if p.exists():
            return {"name": "Web WhatsApp Profile", "status": "PASS", "detail": f"isolated profile exists at {p}"}
        return {"name": "Web WhatsApp Profile", "status": "WARN", "detail": "NOT CONFIGURED (optional isolated profile)"}
    except Exception as e:
        return {"name": "Web WhatsApp Profile", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_composio_mcp() -> dict[str, Any]:
    try:
        from core.onboarding import get_onboarding_status
        from core import secrets
        st = get_onboarding_status()["modules"]["composio_mcp"]
        if not st.get("enabled"):
            return {"name": "Composio MCP", "status": "WARN", "detail": "disabled (optional)"}
        key_state = "set" if secrets.has_secret("composio_api_key", "COMPOSIO_API_KEY") else "missing"
        return {"name": "Composio MCP", "status": "PASS", "detail": f"enabled; api_key={key_state}"}
    except Exception as e:
        return {"name": "Composio MCP", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_desktop_automation() -> dict[str, Any]:
    try:
        from tools import windows_launcher, desktop_control, uia_inspector
        idx = windows_launcher.get_app_index()
        dpi = desktop_control.set_dpi_awareness()
        uia_ok = uia_inspector.is_uia_available()
        pag_ok = desktop_control._get_pyautogui() is not None
        try:
            import mss  # noqa: F401
            mss_ok = True
        except Exception:
            mss_ok = False
        s = load_settings()
        model = (getattr(s, "llm_model", "") or "").lower()
        vision_ok = any(k in model for k in ("gemini", "gpt-4o", "gpt-4-turbo", "claude-3", "llava", "qwen2-vl", "vision"))
        missing = [k for k, v in (("pywinauto", uia_ok), ("pyautogui", pag_ok), ("mss", mss_ok)) if not v]
        detail = f"apps={len(idx)} dpi={'on' if dpi else 'off'} vision_model={'yes' if vision_ok else 'unknown'}"
        if missing:
            detail += f" missing={','.join(missing)}"
            return {"name": "Desktop & App Launcher", "status": "WARN", "detail": detail}
        return {"name": "Desktop & App Launcher", "status": "PASS", "detail": detail}
    except Exception as e:
        return {"name": "Desktop & App Launcher", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_routines() -> dict[str, Any]:
    try:
        from core.routines import BUILTIN_ROUTINE_TOOLS, RoutineStore
        from core.user_prefs import UserPrefs
        from core.abort_hotkey import GlobalAbortHotkey
        from tools.registry import ToolRegistry
        from tools.windows_launcher import register_windows_launcher_tools
        from tools.discord_desktop import register_discord_desktop_tools
        from tools.vision_fallback import register_desktop_ui_tools
        from tools.email_tools import register_email_tools

        prefs = UserPrefs("data/user_prefs.json")
        prefs.load()
        store = RoutineStore(prefs)
        routines = store.list_routines()
        reg = ToolRegistry()
        s = load_settings()
        register_windows_launcher_tools(reg)
        register_discord_desktop_tools(reg)
        register_desktop_ui_tools(reg)
        register_email_tools(reg, s)

        invalid = []
        for slug, r in routines.items():
            for st in r.get("steps", []):
                tname = st.get("tool", "")
                if tname not in BUILTIN_ROUTINE_TOOLS and reg.get(tname) is None:
                    invalid.append(f"{slug}:{tname}")

        hk = GlobalAbortHotkey(routine_runner=None, hotkey=str(prefs.data.get("abort_hotkey") or "<ctrl>+<alt>+x"))
        hk_ok = hk.start()
        hk.stop()

        status = "WARN" if invalid else "PASS"
        detail = f"routines={len(routines)} invalid_tools={len(invalid)} abort_hotkey={'ok' if hk_ok else 'unavailable'}"
        return {"name": "Routines & Abort Hotkey", "status": status, "detail": detail}
    except Exception as e:
        return {"name": "Routines & Abort Hotkey", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def check_web_search() -> dict[str, Any]:
    try:
        from core import secrets
        from core.user_prefs import UserPrefs
        prefs = UserPrefs("data/user_prefs.json")
        prefs.load()
        prov = str(prefs.data.get("web_search_provider") or "auto")
        try:
            import ddgs  # noqa: F401
            ddgs_ok = True
        except Exception:
            ddgs_ok = False
        try:
            import trafilatura  # noqa: F401
            traf_ok = True
        except Exception:
            traf_ok = False
        try:
            import httpx  # noqa: F401
            httpx_ok = True
        except Exception:
            httpx_ok = False
        tav = "set" if secrets.has_secret("tavily_api_key", "TAVILY_API_KEY") else "unset"
        brv = "set" if secrets.has_secret("brave_api_key", "BRAVE_API_KEY") else "unset"
        sx = "set" if prefs.data.get("searxng_url") else "unset"
        detail = f"provider={prov} ddgs={'ok' if ddgs_ok else 'missing'} trafilatura={'ok' if traf_ok else 'missing'} httpx={'ok' if httpx_ok else 'missing'} tavily={tav} brave={brv} searxng={sx}"
        return {"name": "Web Search & Reader", "status": "PASS" if (ddgs_ok and traf_ok and httpx_ok) else "WARN", "detail": detail}
    except Exception as e:
        return {"name": "Web Search & Reader", "status": "WARN", "detail": f"check failed: {type(e).__name__}"}


def run_doctor(as_dict: bool = False) -> tuple[list[dict[str, Any]], int]:
    checks: list[Callable[[], dict[str, Any]]] = [
        check_env_and_llm,
        check_keyring,
        check_audio,
        check_tts,
        check_voiceprint,
        check_ollama,
        check_media_smtc,
        check_desktop_automation,
        check_routines,
        check_web_search,
        check_telegram,
        check_email,
        check_web_whatsapp,
        check_telephony,
        check_instagram,
        check_whatsapp,
        check_composio_mcp,
        check_mcp,
    ]
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, len(checks))) as ex:
        futs = {ex.submit(fn): fn for fn in checks}
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                results.append({"name": getattr(futs[fut], "__name__", "check"), "status": "FAIL", "detail": f"exception: {str(e)[:120]}"})

    order = {"Env & Live LLM Ping": 0, "Audio Hardware": 1, "Voice & TTS": 2, "Voiceprint Lock": 3, "Offline Core (Ollama)": 4, "Telegram Bridge": 5, "Email (IMAP/SMTP)": 6, "Telephony (Twilio)": 7, "Instagram (Graph API)": 8, "WhatsApp (Cloud API)": 9, "MCP Servers": 10}
    results.sort(key=lambda r: order.get(r.get("name", ""), 99))

    fails = sum(1 for r in results if r.get("status") == "FAIL")
    warns = sum(1 for r in results if r.get("status") == "WARN")
    passes = sum(1 for r in results if r.get("status") == "PASS")
    exit_code = 1 if fails else 0

    if not as_dict:
        print("\nULTRON SYSTEM DOCTOR")
        print("=" * 78)
        for r in results:
            name = (r.get("name") or "")[:28].ljust(28)
            status = (r.get("status") or "").ljust(5)
            detail = r.get("detail") or ""
            print(f"{status}  {name}  {detail}")
        print("-" * 78)
        print(f"Summary: {passes} PASS, {warns} WARN, {fails} FAIL")
        print("Note: secrets are never printed. Ollama/Telegram/Email/Telephony/Instagram/WhatsApp/MCP warnings are non-fatal when unconfigured.")
    return results, exit_code


if __name__ == "__main__":
    _, code = run_doctor(as_dict=False)
    raise SystemExit(code)
