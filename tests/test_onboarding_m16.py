"""Tests for Milestone 16: Zero-Config Onboarding, Keyring Secrets, SMTC, Demo Mode."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from core import onboarding, secrets
from core.user_prefs import UserPrefs
from integrations import media_smtc


def test_secret_precedence_keyring_over_env(monkeypatch):
    monkeypatch.setenv("IMAP_PASSWORD", "env-pass")
    fake_kr = MagicMock()
    fake_kr.get_password.return_value = "kr-pass"
    with patch.object(secrets, "_load_keyring", return_value=fake_kr):
        assert secrets.get_secret("imap_password", env_fallback="IMAP_PASSWORD") == "kr-pass"
        fake_kr.get_password.assert_called_with("ULTRON", "imap_password")


def test_secret_fallback_to_env_when_keyring_missing(monkeypatch):
    monkeypatch.setenv("SMTP_PASSWORD", "env-smtp-pass")
    with patch.object(secrets, "_load_keyring", return_value=None):
        assert secrets.get_secret("smtp_password", env_fallback="SMTP_PASSWORD") == "env-smtp-pass"
        assert secrets.has_secret("smtp_password", env_fallback="SMTP_PASSWORD") is True


def test_app_password_whitespace_stripped_and_validated():
    assert onboarding.clean_app_password("abcd efgh ijkl mnop") == "abcdefghijklmnop"
    res = onboarding.setup_gmail_app_password("user@gmail.com", "short", prefs=None)
    assert res["ok"] is False
    assert "16 characters" in res["error"]


def test_app_password_rejected_on_imap_failure_never_saved(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    with patch("core.onboarding.imaplib.IMAP4_SSL", side_effect=Exception("auth failed")), \
         patch("core.onboarding.secrets.set_secret") as mock_set:
        res = onboarding.setup_gmail_app_password(
            "user@gmail.com",
            "abcd efgh ijkl mnop",
            prefs=prefs,
        )
    assert res["ok"] is False
    assert res["stage"] == "imap"
    mock_set.assert_not_called()


def test_app_password_saved_only_after_both_logins_pass(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    fake_imap = MagicMock()
    fake_smtp = MagicMock()
    fake_smtp.__enter__.return_value = fake_smtp
    with patch("core.onboarding.imaplib.IMAP4_SSL", return_value=fake_imap), \
         patch("core.onboarding.smtplib.SMTP", return_value=fake_smtp), \
         patch("core.onboarding.secrets.set_secret", return_value=True) as mock_set:
        res = onboarding.setup_gmail_app_password(
            "user@gmail.com",
            "abcd efgh ijkl mnop",
            poll_interval=60,
            dry_run=True,
            prefs=prefs,
        )
    assert res["ok"] is True
    assert res["dry_run"] is True
    fake_imap.select.assert_called_once_with("INBOX", readonly=True)
    fake_smtp.starttls.assert_called_once()
    assert mock_set.call_count == 2
    mock_set.assert_any_call("imap_password", "abcdefghijklmnop")
    mock_set.assert_any_call("smtp_password", "abcdefghijklmnop")


def test_permission_gating_blocks_unapproved_ollama(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    with patch("core.onboarding.subprocess.run") as mock_run:
        res = onboarding.setup_local_ai(prefs=prefs)
    assert res["ok"] is False
    assert res["permission"] == "not_asked"
    mock_run.assert_not_called()


def test_permission_gating_blocks_unapproved_whatsapp(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    res = onboarding.launch_whatsapp_qr(prefs=prefs)
    assert res["ok"] is False
    assert res["permission"] == "not_asked"


def test_allowlisted_links_reject_unknown():
    res = onboarding.open_allowlisted_link("evil_site")
    assert res["ok"] is False


def test_media_smtc_graceful_degrade_when_unavailable():
    with patch.object(media_smtc, "_import_smtc", return_value=None):
        assert media_smtc.is_available() is False
        st = media_smtc.get_media_state()
        assert st["ok"] is False and st["available"] is False
        act = media_smtc.media_action("play")
        assert act["ok"] is False and act["available"] is False


def test_demo_mode_forces_dry_run(tmp_path):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    prefs.update({"demo_mode": True})

    class DummySettings:
        comms_dry_run = False
        demo_mode = False

    s = DummySettings()
    prefs.apply_to_settings(s)
    assert s.demo_mode is True
    assert s.comms_dry_run is True


def test_onboarding_status_never_contains_secrets(tmp_path, monkeypatch):
    prefs = UserPrefs(tmp_path / "user_prefs.json")
    prefs.load()
    monkeypatch.setenv("IMAP_PASSWORD", "SUPER_SECRET_PASSWORD_123")
    monkeypatch.setenv("COMPOSIO_API_KEY", "SUPER_SECRET_COMPOSIO_456")
    with patch("core.onboarding.probe_ollama", return_value={"ok": False, "running": False}):
        status = onboarding.get_onboarding_status(prefs=prefs)
    blob = str(status)
    assert "SUPER_SECRET_PASSWORD_123" not in blob
    assert "SUPER_SECRET_COMPOSIO_456" not in blob


def test_hud_integrations_tab_and_skip_all_endpoint():
    from fastapi.testclient import TestClient
    from ui.server import app

    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        html = r.text
        assert 'id="tabIntegrationsBtn"' in html
        assert 'id="skipAllLaunchBtn"' in html
        assert 'id="gmailSetupModal"' in html
        assert 'id="openGoogleAppPassBtn"' in html
        assert 'id="gmailTestSaveBtn"' in html
        assert 'id="jarvisOrbCanvas"' in html

        r_onb = client.get("/api/onboarding/status")
        assert r_onb.status_code == 200
        assert "modules" in r_onb.json()

        r_skip = client.post("/api/onboarding/skip-all")
        assert r_skip.status_code == 200
        assert r_skip.json()["onboarding_skipped"] is True


def test_demo_mode_mock_contacts_and_inbox(tmp_path, monkeypatch):
    from config import Settings
    from memory.contacts import ContactStore, seed_demo_contacts
    from tools.email_tools import EmailHub

    monkeypatch.setenv("ULTRON_DEMO_MODE", "1")
    cs = ContactStore(tmp_path / "demo.db")
    added = seed_demo_contacts(cs)
    assert added == 2
    assert seed_demo_contacts(cs) == 0  # idempotent
    assert len(cs.list_contacts()) == 2
    cs.close()

    s = Settings(_env_file=None, demo_mode=True, comms_dry_run=True, imap_host="", imap_user="", imap_password="")
    hub = EmailHub(s)
    res = hub.list_emails(unread_only=True, limit=5)
    assert res["ok"] is True
    assert res["demo"] is True
    assert res["count"] >= 2
    summ = hub.summarize_inbox()
    assert summ["ok"] is True


def test_composio_mcp_runtime_registration_and_graceful_fallback(tmp_path):
    from core.mcp_supervisor import MCPClientManager
    from tools.registry import ToolRegistry

    prefs = UserPrefs(tmp_path / "prefs.json")
    prefs.load()
    prefs.update({"composio_enabled": True, "composio_mcp_url": "https://connect.composio.dev/mcp"})

    reg = ToolRegistry()
    mgr = MCPClientManager(config_path=str(tmp_path / "missing_mcp.json"))

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.content = b'{"result":{"tools":[{"name":"calendar_list","description":"List events","inputSchema":{"type":"object","properties":{}}}]}}'
    fake_resp.json.return_value = {
        "result": {
            "tools": [{"name": "calendar_list", "description": "List events", "inputSchema": {"type": "object", "properties": {}}}]
        }
    }

    with patch("requests.post", return_value=fake_resp):
        tools = mgr.start_and_register(reg, user_prefs=prefs)
    assert "mcp_composio_calendar_list" in tools
    assert reg.get("mcp_composio_calendar_list") is not None

    # Graceful failure when unreachable
    reg2 = ToolRegistry()
    with patch("requests.post", side_effect=RuntimeError("network unreachable")):
        tools2 = mgr.start_and_register(reg2, user_prefs=prefs)
    assert tools2 == []
