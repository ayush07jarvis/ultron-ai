from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_PREFS: dict[str, Any] = {
    "tts_voice": "en-US-EricNeural",
    "tts_speech_rate": 0,          # percent, -30..30
    "fx_enabled": False,
    "fx_depth": 0.35,              # 0.0..1.0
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
}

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
        settings.default_visual_mode = str(p["default_visual_mode"])
        settings.auto_tuck_on_standby = bool(p["auto_tuck_on_standby"])
        settings.privacy_mode_default = bool(p["privacy_mode"])
        if hasattr(settings, 'call_verify_enabled'):
            settings.call_verify_enabled = bool(p["call_verify_enabled"])
        if hasattr(settings, 'call_verify_delay_sec'):
            settings.call_verify_delay_sec = int(p["call_verify_delay_sec"])
        if hasattr(settings, 'call_answer_mode'):
            settings.call_answer_mode = str(p["call_answer_mode"])
        return dict(p)
