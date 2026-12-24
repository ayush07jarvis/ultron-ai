"""Comprehensive tests for Milestone 17: Universal Launcher, Discord Desktop, UIA, Vision Fallback."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

from config import load_settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import StateMachine
from memory.store import MemoryStore
from tools import desktop_control, discord_desktop, vision_fallback, windows_launcher
from tools.registry import ToolRegistry


def test_windows_launcher_uwp_aumid_and_alias_fuzzy(monkeypatch):
    fake_index = [
        {"name": "Calculator", "target": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "method": "uwp_aumid"},
        {"name": "Visual Studio Code", "target": r"C:\Users\me\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Visual Studio Code\Visual Studio Code.lnk", "method": "shortcut_lnk"},
        {"name": "VALORANT", "target": "RiotClient!VALORANT", "method": "uwp_aumid"},
    ]
    monkeypatch.setattr(windows_launcher, "_APP_CACHE", fake_index)

    with patch("tools.windows_launcher.subprocess.Popen") as mock_popen:
        r_uwp = windows_launcher.open_app("calculator")
        assert r_uwp["opened"] is True
        assert r_uwp["method"] == "uwp_aumid"
        mock_popen.assert_called_with(
            ["explorer.exe", "shell:AppsFolder\\Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"],
            shell=False,
        )

    with patch("tools.windows_launcher.os.startfile", create=True) as mock_startfile:
        r_alias = windows_launcher.open_app("vscode")
        assert r_alias["opened"] is True
        assert r_alias["matched_name"] == "Visual Studio Code"
        assert r_alias["method"] == "shortcut_lnk"
        mock_startfile.assert_called_once()


def test_open_file_or_folder_user_folder(tmp_path, monkeypatch):
    dl = tmp_path / "Downloads"
    dl.mkdir()
    monkeypatch.setattr(windows_launcher.Path, "home", lambda: tmp_path)
    with patch("tools.windows_launcher.os.startfile", create=True) as mock_start:
        res = windows_launcher.open_file_or_folder("my downloads folder")
    assert res["opened"] is True
    assert res["method"] == "user_folder"
    mock_start.assert_called_once_with(str(dl))


def test_discord_join_vc_uses_alias_and_exclamation_prefix(tmp_path, monkeypatch):
    prefs_file = tmp_path / "user_prefs.json"
    prefs_file.write_text(
        json.dumps({"discord_vc_aliases": {"squad": {"channel": "General", "server": "GamingHub"}}}),
        encoding="utf-8",
    )

    class _PatchedPrefs:
        def __init__(self, _path=None):
            from core.user_prefs import UserPrefs
            self._inner = UserPrefs(prefs_file)

        def load(self):
            return self._inner.load()

        @property
        def data(self):
            return self._inner.data

    monkeypatch.setattr(discord_desktop, "UserPrefs", _PatchedPrefs)
    monkeypatch.setattr(discord_desktop.time, "sleep", lambda _s: None)

    with patch("tools.discord_desktop.desktop_control.focus_window", return_value={"ok": True, "matched": "Discord"}), \
         patch("tools.discord_desktop.desktop_control.send_hotkey", return_value={"ok": True}) as mock_hk, \
         patch("tools.discord_desktop.desktop_control.type_text", return_value={"ok": True}) as mock_type, \
         patch("tools.discord_desktop.desktop_control.press_key", return_value={"ok": True}) as mock_press:
        res = discord_desktop.discord_join_vc("squad")

    assert res["ok"] is True
    assert res["query"] == "!General GamingHub"
    mock_hk.assert_called_once_with("ctrl", "k", expected_window="Discord")
    mock_type.assert_called_once_with("!General GamingHub", expected_window="Discord")
    mock_press.assert_called_once_with("enter", expected_window="Discord")


def test_discord_open_channel_prefixes(monkeypatch):
    monkeypatch.setattr(discord_desktop.time, "sleep", lambda _s: None)
    with patch("tools.discord_desktop.desktop_control.focus_window", return_value={"ok": True}), \
         patch("tools.discord_desktop.desktop_control.send_hotkey", return_value={"ok": True}), \
         patch("tools.discord_desktop.desktop_control.type_text", return_value={"ok": True}) as mock_type, \
         patch("tools.discord_desktop.desktop_control.press_key", return_value={"ok": True}):
        r_dm = discord_desktop.discord_open_channel("alex", kind="dm")
        assert r_dm["query"] == "@alex"
        r_srv = discord_desktop.discord_open_channel("gaming", kind="server")
        assert r_srv["query"] == "*gaming"
        r_txt = discord_desktop.discord_open_channel("memes", kind="text")
        assert r_txt["query"] == "#memes"
        assert mock_type.call_count == 3


def test_uia_first_skips_vision_fallback():
    vision_fallback.reset_turn_ui_actions()
    with patch("tools.vision_fallback.uia_inspector.find_and_click_uia", return_value={"clicked": True, "found": True, "control_name": "Play", "method": "uia"}) as mock_uia, \
         patch("tools.vision_fallback.locate_and_click") as mock_vis:
        res = vision_fallback.click_ui_element("Play")
    assert res["clicked"] is True
    assert res["method"] == "uia"
    mock_uia.assert_called_once()
    mock_vis.assert_not_called()


def test_vision_fallback_second_monitor_coords_and_som():
    vision_fallback.reset_turn_ui_actions()
    # Second monitor offset window: left=1920, top=100, width=1000, height=800
    offset_rect = {"ok": True, "title": "Spotify", "left": 1920, "top": 100, "width": 1000, "height": 800}
    sx, sy = vision_fallback.norm_to_screen(0.5, 0.25, offset_rect)
    assert (sx, sy) == (2420, 300)

    fake_img = Image.new("RGB", (1000, 800), color=(20, 20, 20))
    fake_llm = MagicMock()
    fake_llm.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"action":"click","mark_id":1,"norm_x":null,"norm_y":null,"label":"Play","confidence":0.95}'))]
    )
    fake_agent = SimpleNamespace(_ensure_client=lambda: fake_llm, settings=SimpleNamespace(llm_model="gemini-2.5-flash"))
    uia_boxes = [{"id": 1, "name": "Play", "control_type": "Button", "bbox": {"left": 2000, "top": 200, "right": 2040, "bottom": 240}}]

    with patch("tools.vision_fallback.desktop_control.get_active_window_rect", return_value=offset_rect), \
         patch("tools.vision_fallback._capture_active_window_image", return_value=fake_img), \
         patch("tools.vision_fallback.desktop_control.safe_click", return_value={"ok": True, "x": 2020, "y": 220}) as mock_click:
        res = vision_fallback.locate_and_click("Play", app_name="Spotify", agent=fake_agent, uia_controls=uia_boxes)

    assert res["clicked"] is True
    assert (res["x"], res["y"]) == (2020, 220)
    mock_click.assert_called_once_with(2020, 220, expected_window="Spotify")


def test_destructive_guard_and_foreground_lock_abort():
    vision_fallback.reset_turn_ui_actions()
    res = vision_fallback.click_ui_element("Delete Account")
    assert res["clicked"] is False
    assert res["needs_confirmation"] is True

    with patch("tools.desktop_control._foreground_title", return_value="Notepad"):
        abort = desktop_control.safe_click(100, 100, expected_window="Discord")
    assert abort["ok"] is False
    assert abort["aborted"] is True


def test_agent_schema_selection_for_m17_prompts(tmp_path):
    s = load_settings()
    s.memory_db_path = tmp_path / "ultron.db"
    bus = EventBus()
    reg = ToolRegistry()
    windows_launcher.register_windows_launcher_tools(reg)
    discord_desktop.register_discord_desktop_tools(reg)
    vision_fallback.register_desktop_ui_tools(reg, agent=None)
    agent = Agent(s, bus, StateMachine(bus), reg, MemoryStore(s.memory_db_path))

    def _names(prompt: str) -> set[str]:
        return {x["function"]["name"] for x in agent._select_tool_schemas(prompt)}

    assert "open_app" in _names("open Valorant")
    assert "open_file_or_folder" in _names("open my Downloads folder")
    assert "discord_join_vc" in _names("join the General voice channel in my gaming server on Discord")
    assert "discord_toggle_mute" in _names("mute me on Discord")
    assert "click_ui_element" in _names("click the Disconnect button in Discord")

    # Fast-lane Discord commands execute without LLM roundtrip
    with patch("tools.discord_desktop.desktop_control.focus_window", return_value={"ok": True, "matched": "Discord"}), \
         patch("tools.discord_desktop.desktop_control.send_hotkey", return_value={"ok": True}):
        r_mute = agent.fast_lane("mute me on Discord")
        assert r_mute is not None and r_mute.fast_lane is True
        assert "mute" in r_mute.text.lower()


def test_discord_leave_vc_falls_back_to_vision_when_uia_missing():
    fake_agent = SimpleNamespace()
    with patch("tools.discord_desktop._ensure_discord_focused", return_value={"ok": True, "matched": "Discord"}), \
         patch("tools.discord_desktop.uia_inspector.find_and_click_uia", return_value={"clicked": False, "found": False, "controls": []}), \
         patch("tools.discord_desktop.vision_fallback.locate_and_click", return_value={"clicked": True, "x": 220, "y": 980}) as mock_vis:
        res = discord_desktop.discord_leave_vc(agent=fake_agent)
    assert res["ok"] is True
    assert res["method"] == "vision"
    mock_vis.assert_called_once()


def test_discord_send_message_search_navigate_and_media_calls(monkeypatch):
    monkeypatch.setattr(discord_desktop.time, "sleep", lambda _s: None)
    monkeypatch.delenv("ULTRON_DEMO_MODE", raising=False)
    with patch("tools.discord_desktop.desktop_control.focus_window", return_value={"ok": True, "matched": "Discord"}), \
         patch("tools.discord_desktop.desktop_control.send_hotkey", return_value={"ok": True}) as mock_hk, \
         patch("tools.discord_desktop.desktop_control.type_text", return_value={"ok": True}) as mock_type, \
         patch("tools.discord_desktop.desktop_control.press_key", return_value={"ok": True}):
        r_msg = discord_desktop.discord_send_message("alex", "hello there", kind="dm")
        assert r_msg["ok"] is True
        r_srch = discord_desktop.discord_search("meeting notes")
        assert r_srch["ok"] is True
        r_nav = discord_desktop.discord_navigate("inbox")
        assert r_nav["ok"] is True
        assert mock_hk.call_count >= 3
        assert mock_type.call_count >= 3


def test_intent_normalizer_and_fuzzy_discord_guessing(tmp_path):
    from core.intent_normalizer import normalize_command_text
    from voice.wake_word import WakeWordDetector

    assert "discord" in normalize_command_text("mute me on this cord").lower()
    assert "disconnect" in normalize_command_text("this connect from vc").lower()
    assert "deafen" in normalize_command_text("defend me on discard").lower()
    assert "valorant" in normalize_command_text("open valerian").lower()

    ww = WakeWordDetector("ultron", enabled=False)
    assert ww.heard_wake_word("hey ulcron") is True

    s = load_settings()
    s.memory_db_path = tmp_path / "ultron.db"
    bus = EventBus()
    reg = ToolRegistry()
    discord_desktop.register_discord_desktop_tools(reg, agent=None)
    agent = Agent(s, bus, StateMachine(bus), reg, MemoryStore(s.memory_db_path))

    with patch("tools.discord_desktop.desktop_control.focus_window", return_value={"ok": True, "matched": "Discord"}), \
         patch("tools.discord_desktop.desktop_control.send_hotkey", return_value={"ok": True}), \
         patch("tools.discord_desktop.uia_inspector.find_and_click_uia", return_value={"clicked": True, "control_name": "Disconnect"}):
        r1 = agent.fast_lane("defend me on this cord")
        assert r1 is not None and "deafen" in r1.text.lower()
        r2 = agent.fast_lane("this connect from vc")
        assert r2 is not None and "disconnected" in r2.text.lower()
