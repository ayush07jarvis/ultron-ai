from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_PREFS: dict[str, Any] = {
    "tts_voice": "en-US-ChristopherNeural",
    "tts_speech_rate": -6,         # percent, -30..30 (slightly deliberate Ultron cadence)
    "fx_enabled": True,
    "fx_depth": 0.65,              # 0.0..1.0
    "barge_in_enabled": False,     # prevents speaker echo from cutting off ULTRON mid-word
    "listen_window_seconds": 60,   # 15..120
    "voiceprint_mode": "auto",     # off|confirm_only|strict|auto
    "privacy_mode": False,
    "focus_shield_enabled": True,
    "daily_briefing_enabled": True,
    "default_visual_mode": "wake",  # wake|orb|eyes
    "auto_tuck_on_standby": False,
    # Milestone 18 comms/call settings
    "call_verify_enabled": False,
    "call_verify_delay_sec": 25,
    "call_answer_mode": "screen",   # screen|assistant|voicemail_only
    # Milestone 16 zero-config onboarding & demo mode (non-secret only)
    "demo_mode": False,
    "onboarding_permissions": {
        "local_ai": "not_asked",
        "media_smtc": "not_asked",
        "email_local": "not_asked",
        "web_whatsapp": "not_asked",
        "composio_mcp": "not_asked",
    },
    "onboarding_skipped": False,
    "ollama_default_model": "qwen2.5:3b",
    "email_user": "",
    "email_poll_interval_sec": 120,
    "email_dry_run": True,
    "composio_enabled": False,
    "composio_mcp_url": "https://connect.composio.dev/mcp",
    # Milestone 17 Discord VC aliases (e.g. {"squad": {"channel": "General", "server": "MyServer"}})
    "discord_vc_aliases": {},
    # Milestone 18 multi-step voice routines + abort hotkey
    "abort_hotkey": "<ctrl>+<alt>+x",
    "routines": None,
    # Milestone 20 zero-key web search provider cascade (non-secret)
    "web_search_provider": "auto",  # auto|ddgs|tavily|brave|searxng
    "searxng_url": "",
}

ONBOARDING_MODULES = ("local_ai", "media_smtc", "email_local", "web_whatsapp", "composio_mcp")
PERMISSION_STATES = ("not_asked", "granted", "denied")
WEB_SEARCH_PROVIDERS = ("auto", "ddgs", "tavily", "brave", "searxng")

VOICE_CHOICES = [
    "en-US-ChristopherNeural",
    "en-US-EricNeural",
    "en-US-RogerNeural",
    "en-GB-RyanNeural",
    "en-US-GuyNeural",
    "en-US-AndrewNeural",
    "en-US-AriaNeural",
]
VOICEPRINT_CHOICES = ["off", "confirm_only", "strict"]
VISUAL_CHOICES = ["wake", "orb", "eyes"]
CALL_ANSWER_CHOICES = ["screen", "assistant", "voicemail_only"]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def normalize_prefs(raw: dict[str, Any] | None) -> dict[str, Any]:
    raw = raw or {}
    out = dict(DEFAULT_PREFS)

    voice = str(raw.get("tts_voice", out["tts_voice"]) or out["tts_voice"]).strip()
    out["tts_voice"] = voice if voice in VOICE_CHOICES else out["tts_voice"]

    try:
        out["tts_speech_rate"] = int(_clamp(int(raw.get("tts_speech_rate", out["tts_speech_rate"])), -30, 30))
    except Exception:
        pass

    out["fx_enabled"] = bool(raw.get("fx_enabled", out["fx_enabled"]))
    out["barge_in_enabled"] = bool(raw.get("barge_in_enabled", out["barge_in_enabled"]))

    try:
        out["fx_depth"] = round(_clamp(float(raw.get("fx_depth", out["fx_depth"])), 0.0, 1.0), 2)
    except Exception:
        pass

    try:
        out["listen_window_seconds"] = int(_clamp(int(raw.get("listen_window_seconds", out["listen_window_seconds"])), 15, 120))
    except Exception:
        pass

    vpm = str(raw.get("voiceprint_mode", out["voiceprint_mode"]) or out["voiceprint_mode"]).strip().lower()
    out["voiceprint_mode"] = vpm if vpm in (VOICEPRINT_CHOICES + ["auto"]) else out["voiceprint_mode"]

    out["privacy_mode"] = bool(raw.get("privacy_mode", out["privacy_mode"]))
    out["focus_shield_enabled"] = bool(raw.get("focus_shield_enabled", out["focus_shield_enabled"]))
    out["daily_briefing_enabled"] = bool(raw.get("daily_briefing_enabled", out["daily_briefing_enabled"]))

    vm = str(raw.get("default_visual_mode", out["default_visual_mode"]) or out["default_visual_mode"]).strip().lower()
    out["default_visual_mode"] = vm if vm in VISUAL_CHOICES else out["default_visual_mode"]

    out["auto_tuck_on_standby"] = bool(raw.get("auto_tuck_on_standby", out["auto_tuck_on_standby"]))
    out["call_verify_enabled"] = bool(raw.get("call_verify_enabled", out["call_verify_enabled"]))
    try:
        out["call_verify_delay_sec"] = int(_clamp(int(raw.get("call_verify_delay_sec", out["call_verify_delay_sec"])), 10, 90))
    except Exception:
        pass
    cam = str(raw.get("call_answer_mode", out["call_answer_mode"]) or out["call_answer_mode"]).strip().lower()
    out["call_answer_mode"] = cam if cam in CALL_ANSWER_CHOICES else out["call_answer_mode"]

    out["demo_mode"] = bool(raw.get("demo_mode", out["demo_mode"]))
    out["onboarding_skipped"] = bool(raw.get("onboarding_skipped", out["onboarding_skipped"]))
    raw_perms = raw.get("onboarding_permissions")
    perms = dict(DEFAULT_PREFS["onboarding_permissions"])
    if isinstance(raw_perms, dict):
        for mod in ONBOARDING_MODULES:
            val = str(raw_perms.get(mod, perms[mod]) or perms[mod]).strip().lower()
            perms[mod] = val if val in PERMISSION_STATES else "not_asked"
    out["onboarding_permissions"] = perms

    model = str(raw.get("ollama_default_model", out["ollama_default_model"]) or out["ollama_default_model"]).strip()
    out["ollama_default_model"] = model or "qwen2.5:3b"
    out["email_user"] = str(raw.get("email_user", out["email_user"]) or "").strip()
    try:
        out["email_poll_interval_sec"] = int(_clamp(int(raw.get("email_poll_interval_sec", out["email_poll_interval_sec"])), 0, 3600))
    except Exception:
        pass
    out["email_dry_run"] = bool(raw.get("email_dry_run", out["email_dry_run"]))
    out["composio_enabled"] = bool(raw.get("composio_enabled", out["composio_enabled"]))
    curl = str(raw.get("composio_mcp_url", out["composio_mcp_url"]) or out["composio_mcp_url"]).strip()
    out["composio_mcp_url"] = curl or "https://connect.composio.dev/mcp"
    raw_aliases = raw.get("discord_vc_aliases")
    clean_aliases: dict[str, dict[str, str]] = {}
    if isinstance(raw_aliases, dict):
        for k, v in raw_aliases.items():
            if isinstance(k, str) and isinstance(v, dict) and v.get("channel"):
                entry = {"channel": str(v["channel"]).strip()}
                if v.get("server"):
                    entry["server"] = str(v["server"]).strip()
                clean_aliases[k.strip().lower()] = entry
    out["discord_vc_aliases"] = clean_aliases
    ahk = str(raw.get("abort_hotkey", out["abort_hotkey"]) or out["abort_hotkey"]).strip()
    out["abort_hotkey"] = ahk or "<ctrl>+<alt>+x"
    try:
        from core.routines import normalize_routines_map
        out["routines"] = normalize_routines_map(raw.get("routines"))
    except Exception:
        out["routines"] = {}
    wsp = str(raw.get("web_search_provider", out["web_search_provider"]) or "auto").strip().lower()
    out["web_search_provider"] = wsp if wsp in WEB_SEARCH_PROVIDERS else "auto"
    out["searxng_url"] = str(raw.get("searxng_url", out["searxng_url"]) or "").strip()
    return out


class UserPrefs:
    def __init__(self, path: str | Path = "data/user_prefs.json"):
        self.path = Path(path)
        self.data: dict[str, Any] = dict(DEFAULT_PREFS)

    def load(self) -> dict[str, Any]:
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.data = normalize_prefs(raw)
                else:
                    self.data = dict(DEFAULT_PREFS)
            else:
                self.data = dict(DEFAULT_PREFS)
        except Exception:
            # corrupt prefs should never crash startup
            self.data = dict(DEFAULT_PREFS)
        return dict(self.data)

    def save(self) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
        return dict(self.data)

    def update(self, patch: dict[str, Any] | None) -> dict[str, Any]:
        patch = patch or {}
        merged = dict(self.data)
        for k in DEFAULT_PREFS.keys():
            if k in patch:
                merged[k] = patch[k]
        self.data = normalize_prefs(merged)
        return self.save()

    def apply_to_settings(self, settings: Any) -> dict[str, Any]:
        p = self.data
        if hasattr(settings, "voice_name"):
            settings.voice_name = p["tts_voice"]
        if hasattr(settings, "fx_enabled"):
            settings.fx_enabled = bool(p["fx_enabled"])
        if hasattr(settings, "listen_window_seconds"):
            settings.listen_window_seconds = int(p["listen_window_seconds"])
        if hasattr(settings, "voiceprint_mode"):
            settings.voiceprint_mode = str(p["voiceprint_mode"])
        if hasattr(settings, "daily_briefing_enabled"):
            settings.daily_briefing_enabled = bool(p["daily_briefing_enabled"])
        if hasattr(settings, "focus_shield_enabled"):
            settings.focus_shield_enabled = bool(p["focus_shield_enabled"])
        # store M14-only fields on settings object for runtime access
        settings.tts_speech_rate = int(p["tts_speech_rate"])
        settings.fx_depth = float(p["fx_depth"])
        settings.barge_in_enabled = bool(p.get("barge_in_enabled", False))
        settings.default_visual_mode = str(p["default_visual_mode"])
        settings.auto_tuck_on_standby = bool(p["auto_tuck_on_standby"])
        settings.privacy_mode_default = bool(p["privacy_mode"])
        if hasattr(settings, 'call_verify_enabled'):
            settings.call_verify_enabled = bool(p["call_verify_enabled"])
        if hasattr(settings, 'call_verify_delay_sec'):
            settings.call_verify_delay_sec = int(p["call_verify_delay_sec"])
        if hasattr(settings, 'call_answer_mode'):
            settings.call_answer_mode = str(p["call_answer_mode"])
        settings.demo_mode = bool(p.get("demo_mode", False))
        if settings.demo_mode and hasattr(settings, "comms_dry_run"):
            settings.comms_dry_run = True
        if p.get("email_user") and hasattr(settings, "imap_user") and not getattr(settings, "imap_user", ""):
            settings.imap_user = str(p["email_user"])
        if p.get("email_user") and hasattr(settings, "smtp_user") and not getattr(settings, "smtp_user", ""):
            settings.smtp_user = str(p["email_user"])
        if p.get("email_user") and hasattr(settings, "smtp_from") and not getattr(settings, "smtp_from", ""):
            settings.smtp_from = str(p["email_user"])
        return dict(p)
