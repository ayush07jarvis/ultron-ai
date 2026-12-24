"""Comprehensive tests for Milestone 20: Next-Gen Web Intelligence Suite."""
from __future__ import annotations

import socket
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from config import load_settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import StateMachine
from core.user_prefs import UserPrefs
from memory.store import MemoryStore
from tools import web_browser, web_reader, web_research, web_search
from tools.registry import ToolRegistry
from ui.server import app


def test_web_search_cascade_ratelimit_fallback_and_cache(tmp_path):
    web_search.clear_search_cache()
    prefs = UserPrefs(tmp_path / "prefs.json")
    prefs.load()

    class RatelimitException(Exception):
        pass

    fake_ddgs_instance = MagicMock()
    fake_ddgs_instance.__enter__.return_value = fake_ddgs_instance
    fake_ddgs_instance.text.side_effect = RatelimitException("rate limit")

    with patch("tools.web_search.secrets.get_secret", return_value=None), \
         patch("ddgs.DDGS", return_value=fake_ddgs_instance), \
         patch("tools.web_search.time.sleep", return_value=None), \
         patch("tools.web_search._search_instant_fallback", return_value=[
             {"index": 1, "title": "Python", "url": "https://en.wikipedia.org/wiki/Python", "snippet": "Language", "source": "wikipedia", "published_at": "", "provider": "instant_fallback"}
         ]) as mock_fb:
        res = web_search.web_search("python language", prefs=prefs)

    assert res["ok"] is True
    assert res["provider"] == "instant_fallback"
    assert res["cached"] is False
    assert fake_ddgs_instance.text.call_count == 3
    mock_fb.assert_called_once()

    # Second identical call hits 10-min TTL cache
    res2 = web_search.web_search("python language", prefs=prefs)
    assert res2["ok"] is True
    assert res2["cached"] is True
    assert mock_fb.call_count == 1


def test_web_search_keyed_provider_cascade(tmp_path):
    web_search.clear_search_cache()
    prefs = UserPrefs(tmp_path / "prefs.json")
    prefs.load()

    def fake_secret(key, env_fallback=None):
        return "tvly-test-key" if key == "tavily_api_key" else None

    with patch("tools.web_search.secrets.get_secret", side_effect=fake_secret), \
         patch("tools.web_search._search_tavily", return_value=[
             {"index": 1, "title": "Tavily Hit", "url": "https://example.org/t", "snippet": "fast", "source": "example.org", "published_at": "", "provider": "tavily"}
         ]) as mock_tav:
        res = web_search.web_search("latest ai news", kind="news", prefs=prefs)

    assert res["ok"] is True
    assert res["provider"] == "tavily"
    mock_tav.assert_called_once()


def test_web_reader_ssrf_blocks_private_loopback_and_file():
    for bad in (
        "http://127.0.0.1",
        "http://127.0.0.1:8765/api/status",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.10/",
        "http://10.0.0.1/",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ):
        r = web_reader.read_webpage(bad)
        assert r["ok"] is False

    # DNS resolving to private IP must also be blocked
    with patch("tools.web_reader.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]):
        r_dns = web_reader.read_webpage("http://internal.corp.test/secret")
    assert r_dns["ok"] is False
    assert "blocked" in r_dns["error"].lower()


def test_web_reader_trafilatura_fast_path_skips_playwright_and_wraps_truncates():
    long_p1 = "First clean paragraph. " * 15
    long_p2 = "Second clean paragraph. " * 15
    html = f"<html><head><title>Fast Article</title></head><body><article><p>{long_p1}</p><p>{long_p2}</p></article></body></html>"

    fake_resp = MagicMock()
    fake_resp.url = "https://example.com/fast"
    fake_resp.content = html.encode("utf-8")
    fake_resp.encoding = "utf-8"
    fake_resp.raise_for_status = lambda: None

    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.get.return_value = fake_resp

    with patch("tools.web_reader.validate_safe_url", return_value=(True, None)), \
         patch("httpx.Client", return_value=fake_client), \
         patch("tools.web_reader._fetch_js_rendered_html") as mock_pw:
        res = web_reader.read_webpage("https://example.com/fast", max_chars=380)

    assert res["ok"] is True
    assert res["method"] == "httpx+trafilatura"
    mock_pw.assert_not_called()
    assert res["text"].startswith('<web_content source="https://example.com/fast">')
    assert res["text"].endswith("</web_content>")
    assert "...[truncated]" in res["text"]

    # JS fallback triggers when static extraction < 250 chars
    short_resp = MagicMock()
    short_resp.url = "https://spa.example.com/"
    short_resp.content = b"<html><body><div id='root'></div></body></html>"
    short_resp.encoding = "utf-8"
    short_resp.raise_for_status = lambda: None
    fake_client.get.return_value = short_resp

    js_html = "<html><body><article><p>" + ("Rendered SPA body content. " * 25) + "</p></article></body></html>"
    with patch("tools.web_reader.validate_safe_url", return_value=(True, None)), \
         patch("httpx.Client", return_value=fake_client), \
         patch("tools.web_reader._fetch_js_rendered_html", return_value=js_html) as mock_pw2:
        res_js = web_reader.read_webpage("https://spa.example.com/", use_browser_fallback=True)

    assert res_js["ok"] is True
    assert res_js["method"] == "playwright+trafilatura"
    mock_pw2.assert_called_once()


def test_deep_research_parallel_dedup_and_citations():
    fake_search = {
        "ok": True,
        "provider": "ddgs",
        "results": [
            {"title": "Binary PDF", "url": "https://arxiv.org/pdf/2501.0001.pdf", "snippet": "pdf"},
            {"title": "Alpha", "url": "https://alpha.example.com/1", "snippet": "a1"},
            {"title": "Alpha Dup", "url": "https://www.alpha.example.com/2", "snippet": "a2"},
            {"title": "Beta", "url": "https://beta.example.org/post", "snippet": "b1"},
        ],
    }

    def fake_read(url, max_chars=2500, use_browser_fallback=False):
        return {"ok": True, "url": url, "title": f"Title:{url}", "text": f'<web_content source="{url}">Clean body</web_content>', "method": "httpx+trafilatura"}

    bus = EventBus()
    with patch("tools.web_research.web_search", return_value=fake_search), \
         patch("tools.web_research.validate_safe_url", return_value=(True, None)), \
         patch("tools.web_research.read_webpage", side_effect=fake_read):
        res = web_research.deep_research("quantum networking", max_sources=4, bus=bus)

    assert res["ok"] is True
    assert res["source_count"] == 2
    assert [s["url"] for s in res["sources"]] == [
        "https://alpha.example.com/1",
        "https://beta.example.org/post",
    ]
    assert "[1] Title:https://alpha.example.com/1" in res["dossier"]
    assert "[2] Title:https://beta.example.org/post" in res["dossier"]


def test_web_browser_tab_clipboard_restore_and_open_url(monkeypatch):
    monkeypatch.setattr(web_browser.time, "sleep", lambda _s: None)
    clip = {"text": "keep-my-clipboard"}

    def fake_hk(*keys, expected_window=None):
        if keys == ("ctrl", "c"):
            clip["text"] = "https://docs.python.org/3/"
        return {"ok": True}

    with patch("tools.web_browser.get_foreground_browser_info", return_value={"is_browser": True, "browser": "Zen Browser", "title": "Python Docs"}), \
         patch("tools.web_browser._extract_url_via_uia", return_value=None), \
         patch("tools.web_browser.read_clipboard", side_effect=lambda: {"ok": True, "text": clip["text"]}), \
         patch("tools.web_browser.write_clipboard", side_effect=lambda t: clip.__setitem__("text", t) or {"ok": True}), \
         patch("tools.web_browser.desktop_control.send_hotkey", side_effect=fake_hk), \
         patch("tools.web_browser.read_webpage", return_value={"ok": True, "url": "https://docs.python.org/3/", "title": "Python Docs", "text": "<web_content>Docs</web_content>"}):
        tab = web_browser.read_active_browser_tab()

    assert tab["ok"] is True
    assert tab["method"] == "hotkey_clipboard"
    assert clip["text"] == "keep-my-clipboard"

    assert web_browser.open_url_in_browser("file:///C:/secret.txt")["ok"] is False
    with patch("tools.web_browser.webbrowser.open") as mock_open:
        assert web_browser.open_url_in_browser("https://example.com")["ok"] is True
    mock_open.assert_called_once_with("https://example.com")


def test_hud_web_search_config_and_agent_selection(tmp_path):
    with TestClient(app) as client:
        assert 'id="wsProviderSelect"' in client.get("/").text
        with patch("core.onboarding.secrets.set_secret", return_value=True), \
             patch("core.onboarding.secrets.has_secret", return_value=True):
            r = client.post("/api/onboarding/web-search/configure", json={
                "default_provider": "ddgs",
                "tavily_api_key": "tvly-secret-999",
            })
        assert r.status_code == 200
        assert "tvly-secret-999" not in r.text

    s = load_settings()
    s.memory_db_path = tmp_path / "m20.db"
    bus = EventBus()
    reg = ToolRegistry()
    web_search.register_web_search_tools(reg)
    web_reader.register_web_reader_tools(reg)
    web_research.register_web_research_tools(reg)
    web_browser.register_web_browser_tools(reg)
    agent = Agent(s, bus, StateMachine(bus), reg, MemoryStore(s.memory_db_path))

    assert "read_active_browser_tab" in {x["function"]["name"] for x in agent._select_tool_schemas("Summarize this page")}
    assert "deep_research" in {x["function"]["name"] for x in agent._select_tool_schemas("Do deep research on solid state batteries")}
    assert "open_url_in_browser" in {x["function"]["name"] for x in agent._select_tool_schemas("Open this url in browser")}
