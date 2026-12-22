from __future__ import annotations

import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path

from fastapi.testclient import TestClient


def test_user_prefs_persistence_and_normalization(tmp_path):
    from core.user_prefs import UserPrefs, DEFAULT_PREFS

    p = tmp_path / "user_prefs.json"
    prefs = UserPrefs(p)
    data = prefs.load()
    assert data["default_visual_mode"] == "wake"
    assert data["listen_window_seconds"] == 60

    saved = prefs.update({
        "tts_voice": "en-US-AriaNeural",
        "tts_speech_rate": 12,
        "fx_enabled": True,
        "fx_depth": 0.7,
        "listen_window_seconds": 45,
        "voiceprint_mode": "strict",
        "privacy_mode": True,
        "focus_shield_enabled": False,
        "daily_briefing_enabled": False,
        "default_visual_mode": "eyes",
        "auto_tuck_on_standby": True,
    })
    assert p.exists()
    assert saved["tts_voice"] == "en-US-AriaNeural"
    assert saved["listen_window_seconds"] == 45
    assert saved["default_visual_mode"] == "eyes"

    # reload + invalid values normalize
    p.write_text(json.dumps({"tts_voice": "bad", "listen_window_seconds": 999, "default_visual_mode": "nope", "tts_speech_rate": 999}), encoding="utf-8")
    reloaded = UserPrefs(p).load()
    assert reloaded["tts_voice"] == DEFAULT_PREFS["tts_voice"]
    assert reloaded["listen_window_seconds"] == 120
    assert reloaded["default_visual_mode"] == "wake"
    assert reloaded["tts_speech_rate"] == 30


def test_api_settings_get_post_round_trip(tmp_path, monkeypatch):
    # isolate prefs and workspace/memory side effects
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "workspace").mkdir(exist_ok=True)
    monkeypatch.setenv("ULTRON_TELEGRAM_TOKEN", "")
    monkeypatch.setenv("ULTRON_ALLOWED_TELEGRAM_IDS", "")

    import ui.server as srv
    from core.user_prefs import UserPrefs

    # use isolated prefs file (module may already be imported by other tests)
    srv.runtime.user_prefs = UserPrefs(tmp_path / "data" / "user_prefs.json")
    srv.runtime.user_prefs.load()
    srv.runtime.user_prefs.apply_to_settings(srv.runtime.settings)

    client = TestClient(srv.app)

    r = client.get("/api/settings")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] is True
    assert "tts_voice" in d
    assert "default_visual_mode" in d
    assert "listen_window_seconds" in d

    r2 = client.post("/api/settings", json={
        "tts_voice": "en-US-GuyNeural",
        "tts_speech_rate": -10,
        "fx_enabled": True,
        "fx_depth": 0.6,
        "listen_window_seconds": 75,
        "voiceprint_mode": "confirm_only",
        "privacy_mode": True,
        "focus_shield_enabled": False,
        "daily_briefing_enabled": False,
        "default_visual_mode": "wake",
        "auto_tuck_on_standby": True,
    })
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["ok"] is True
    assert d2["tts_voice"] == "en-US-GuyNeural"
    assert d2["tts_speech_rate"] == -10
    assert d2["fx_depth"] == 0.6
    assert d2["listen_window_seconds"] == 75
    assert d2["voiceprint_mode"] == "confirm_only"
    assert d2["privacy_mode"] is True
    assert d2["focus_shield_enabled"] is False
    assert d2["daily_briefing_enabled"] is False
    assert d2["default_visual_mode"] == "wake"
    assert d2["auto_tuck_on_standby"] is True

    # persisted
    saved = json.loads((tmp_path / "data" / "user_prefs.json").read_text(encoding="utf-8"))
    assert saved["tts_voice"] == "en-US-GuyNeural"
    assert saved["default_visual_mode"] == "wake"
    assert saved["auto_tuck_on_standby"] is True

    r3 = client.get("/api/settings")
    assert r3.status_code == 200
    d3 = r3.json()
    assert d3["tts_voice"] == "en-US-GuyNeural"
    assert d3["listen_window_seconds"] == 75


def test_doctor_report_masks_secrets_and_formats(monkeypatch):
    from core import doctor

    secret = "sk-super-secret-123456789"
    monkeypatch.setenv("LLM_API_KEY", secret)
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")

    def fake_env():
        return {"name": "Env & Live LLM Ping", "status": "PASS", "detail": "HTTP 200 (123ms) model=gem...lite base=generativelanguage.googleapis.com"}

    def fake_audio():
        return {"name": "Audio Hardware", "status": "WARN", "detail": "no input/output audio devices detected (headless?)"}

    def fake_tts():
        return {"name": "Voice & TTS", "status": "FAIL", "detail": "edge-tts=timeout/offline; local fallback=missing"}

    def fake_voiceprint():
        return {"name": "Voiceprint Lock", "status": "WARN", "detail": "enrolled=no mode=auto path=./data/voiceprint.npy"}

    def fake_ollama():
        return {"name": "Offline Core (Ollama)", "status": "WARN", "detail": "not running/unreachable (optional)"}

    def fake_telegram():
        return {"name": "Telegram Bridge", "status": "PASS", "detail": "CONFIGURED (getMe ok, bot=@ultron_bot)"}

    def fake_mcp():
        return {"name": "MCP Servers", "status": "PASS", "detail": "filesystem:disabled; playwright:enabled"}

    monkeypatch.setattr(doctor, "check_env_and_llm", fake_env)
    monkeypatch.setattr(doctor, "check_audio", fake_audio)
    monkeypatch.setattr(doctor, "check_tts", fake_tts)
    monkeypatch.setattr(doctor, "check_voiceprint", fake_voiceprint)
    monkeypatch.setattr(doctor, "check_ollama", fake_ollama)
    monkeypatch.setattr(doctor, "check_telegram", fake_telegram)
    monkeypatch.setattr(doctor, "check_mcp", fake_mcp)

    buf = io.StringIO()
    with redirect_stdout(buf):
        results, code = doctor.run_doctor(as_dict=False)
    out = buf.getvalue()

    assert code == 1  # has FAIL
    assert "ULTRON SYSTEM DOCTOR" in out
    assert "PASS" in out and "WARN" in out and "FAIL" in out
    assert "Summary:" in out
    assert secret not in out
    names = [r["name"] for r in results]
    assert "Env & Live LLM Ping" in names
    assert "Audio Hardware" in names
    assert "MCP Servers" in names


def test_scripts_exist_and_have_valid_structure():
    root = Path(__file__).resolve().parents[1]
    vbs = root / "scripts" / "launch_ultron.vbs"
    install = root / "scripts" / "install_autostart.ps1"
    uninstall = root / "scripts" / "uninstall_autostart.ps1"
    assert vbs.exists()
    assert install.exists()
    assert uninstall.exists()

    vbs_text = vbs.read_text(encoding="utf-8", errors="ignore")
    assert "WScript.Shell" in vbs_text
    assert "pythonw.exe" in vbs_text.lower()
    assert "main.py" in vbs_text
    assert "--tray" in vbs_text

    inst = install.read_text(encoding="utf-8", errors="ignore")
    uninst = uninstall.read_text(encoding="utf-8", errors="ignore")
    assert "Startup" in inst
    assert "ULTRON HUD.lnk" in inst
    assert "CreateShortcut" in inst
    assert "launch_ultron.vbs" in inst
    assert "Remove-Item" in uninst
    assert "ULTRON HUD.lnk" in uninst
