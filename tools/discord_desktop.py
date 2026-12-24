"""Complete ToS-Safe Discord Desktop Controller (Milestone 17).

Drives the user's logged-in Discord desktop client exclusively via window focus,
official Quick Switcher / keyboard shortcuts, deep UIA control inspection, and
lightweight Tier 4 Vision fallback. Zero API keys and zero self-bot tokens.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from core.user_prefs import UserPrefs
from tools import desktop_control, uia_inspector, vision_fallback
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

_DISCORD_DISCONNECT_LABELS = [
    "Disconnect",
    "Leave Voice",
    "Leave Call",
    "End Call",
    "Hang Up",
]


def _resolve_vc_alias(channel_name: str, server_name: Optional[str]) -> tuple[str, Optional[str]]:
    try:
        prefs = UserPrefs("data/user_prefs.json")
        prefs.load()
        aliases = prefs.data.get("discord_vc_aliases") or {}
        if isinstance(aliases, dict):
            hit = aliases.get((channel_name or "").strip().lower())
            if isinstance(hit, dict):
                ch = str(hit.get("channel") or channel_name).strip()
                srv = str(hit.get("server") or server_name or "").strip() or None
                return ch, srv
    except Exception:
        pass
    return channel_name, server_name


def _ensure_discord_focused(launch_if_missing: bool = True) -> dict[str, Any]:
    return desktop_control.focus_window(
        "Discord",
        launch_app_if_missing="Discord" if launch_if_missing else None,
        timeout=12.0,
    )


def discord_join_vc(channel_name: str, server_name: Optional[str] = None) -> dict[str, Any]:
    """Join a Discord voice channel via Quick Switcher (! prefix) in the desktop app."""
    ch, srv = _resolve_vc_alias(channel_name, server_name)
    ch = (ch or "").strip()
    if not ch:
        return {"ok": False, "error": "channel_name is required."}

    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": foc.get("error", "Could not focus Discord.")}

    r1 = desktop_control.send_hotkey("ctrl", "k", expected_window="Discord")
    if not r1.get("ok"):
        return r1
    time.sleep(0.35)

    query = f"!{ch}" + (f" {srv.strip()}" if srv else "")
    r2 = desktop_control.type_text(query, expected_window="Discord")
    if not r2.get("ok"):
        return r2
    time.sleep(0.45)

    r3 = desktop_control.press_key("enter", expected_window="Discord")
    if not r3.get("ok"):
        return r3

    return {
        "ok": True,
        "action": "join_vc",
        "channel": ch,
        "server": srv,
        "query": query,
    }


def discord_leave_vc(agent: Any = None) -> dict[str, Any]:
    """Disconnect from the current Discord voice channel (UIA -> Vision fallback)."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}

    # Tier 3: Deep UIA across Discord's possible disconnect labels
    uia_res = uia_inspector.find_and_click_uia(_DISCORD_DISCONNECT_LABELS, app_name="Discord")
    if uia_res.get("clicked"):
        return {
            "ok": True,
            "action": "leave_vc",
            "method": "uia",
            "control_name": uia_res.get("control_name"),
        }

    # Tier 4: Vision + Set-of-Mark fallback for Electron voice bar disconnect icon
    if agent is not None:
        vis_res = vision_fallback.locate_and_click(
            target_description="Disconnect phone-with-X button in the bottom-left Discord voice status panel",
            app_name="Discord",
            confirm_destructive=True,
            agent=agent,
            uia_controls=uia_res.get("controls") or [],
        )
        if vis_res.get("clicked"):
            return {
                "ok": True,
                "action": "leave_vc",
                "method": "vision",
                "x": vis_res.get("x"),
                "y": vis_res.get("y"),
            }

    return {
        "ok": False,
        "in_vc": False,
        "error": uia_res.get("error") or "Disconnect button not found — you may not be in a Discord voice channel (or enable Discord accessibility/vision).",
    }


def discord_toggle_mute() -> dict[str, Any]:
    """Toggle microphone mute in Discord desktop (Ctrl+Shift+M)."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    res = desktop_control.send_hotkey("ctrl", "shift", "m", expected_window="Discord")
    if not res.get("ok"):
        return res
    return {"ok": True, "action": "toggle_mute"}


def discord_toggle_deafen() -> dict[str, Any]:
    """Toggle audio deafen in Discord desktop (Ctrl+Shift+D)."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    res = desktop_control.send_hotkey("ctrl", "shift", "d", expected_window="Discord")
    if not res.get("ok"):
        return res
    return {"ok": True, "action": "toggle_deafen"}


def discord_toggle_video(agent: Any = None) -> dict[str, Any]:
    """Toggle camera/video in the active Discord call."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    labels = ["Turn On Camera", "Turn Off Camera", "Video"]
    uia_res = uia_inspector.find_and_click_uia(labels, app_name="Discord")
    if uia_res.get("clicked"):
        return {"ok": True, "action": "toggle_video", "method": "uia", "control_name": uia_res.get("control_name")}
    if agent is not None:
        vis = vision_fallback.locate_and_click("Video camera toggle button in Discord voice panel", app_name="Discord", agent=agent, uia_controls=uia_res.get("controls") or [])
        if vis.get("clicked"):
            return {"ok": True, "action": "toggle_video", "method": "vision"}
    return {"ok": False, "error": "Discord video button not found."}


def discord_toggle_screenshare(agent: Any = None) -> dict[str, Any]:
    """Start or stop screen sharing in the active Discord call."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    labels = ["Share Your Screen", "Stop Streaming", "Screen"]
    uia_res = uia_inspector.find_and_click_uia(labels, app_name="Discord")
    if uia_res.get("clicked"):
        return {"ok": True, "action": "toggle_screenshare", "method": "uia", "control_name": uia_res.get("control_name")}
    if agent is not None:
        vis = vision_fallback.locate_and_click("Share Your Screen or Stop Streaming button in Discord", app_name="Discord", agent=agent, uia_controls=uia_res.get("controls") or [])
        if vis.get("clicked"):
            return {"ok": True, "action": "toggle_screenshare", "method": "vision"}
    return {"ok": False, "error": "Discord screen share button not found."}


def discord_answer_call(agent: Any = None) -> dict[str, Any]:
    """Answer an incoming Discord call."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    uia_res = uia_inspector.find_and_click_uia(["Join Call", "Accept", "Answer"], app_name="Discord")
    if uia_res.get("clicked"):
        return {"ok": True, "action": "answer_call", "method": "uia"}
    if agent is not None:
        vis = vision_fallback.locate_and_click("Green Join Call or Answer call button in Discord", app_name="Discord", agent=agent, uia_controls=uia_res.get("controls") or [])
        if vis.get("clicked"):
            return {"ok": True, "action": "answer_call", "method": "vision"}
    res = desktop_control.send_hotkey("ctrl", "enter", expected_window="Discord")
    if res.get("ok"):
        return {"ok": True, "action": "answer_call", "method": "hotkey"}
    return {"ok": False, "error": "Could not answer Discord call."}


def discord_decline_call(agent: Any = None) -> dict[str, Any]:
    """Decline an incoming Discord call."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": "Discord window is not open."}
    uia_res = uia_inspector.find_and_click_uia(["Decline", "Ignore", "Leave Call"], app_name="Discord")
    if uia_res.get("clicked"):
        return {"ok": True, "action": "decline_call", "method": "uia"}
    if agent is not None:
        vis = vision_fallback.locate_and_click("Red Decline incoming call button in Discord", app_name="Discord", agent=agent, uia_controls=uia_res.get("controls") or [])
        if vis.get("clicked"):
            return {"ok": True, "action": "decline_call", "method": "vision"}
    return {"ok": False, "error": "Could not find Decline button in Discord."}


def discord_open_channel(channel_name: str, kind: str = "text") -> dict[str, Any]:
    """Open a Discord text channel (#), DM (@), or server (*) via Quick Switcher."""
    prefix_map = {"text": "#", "dm": "@", "server": "*"}
    k = (kind or "text").strip().lower()
    if k not in prefix_map:
        return {"ok": False, "error": f"Invalid kind '{kind}'; expected text, dm, or server."}
    name = (channel_name or "").strip()
    if not name:
        return {"ok": False, "error": "channel_name is required."}

    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": foc.get("error", "Could not focus Discord.")}

    r1 = desktop_control.send_hotkey("ctrl", "k", expected_window="Discord")
    if not r1.get("ok"):
        return r1
    time.sleep(0.35)

    query = f"{prefix_map[k]}{name}"
    r2 = desktop_control.type_text(query, expected_window="Discord")
    if not r2.get("ok"):
        return r2
    time.sleep(0.45)

    r3 = desktop_control.press_key("enter", expected_window="Discord")
    if not r3.get("ok"):
        return r3

    return {"ok": True, "action": "open_channel", "kind": k, "query": query}


def discord_send_message(target: str, message: str, kind: str = "dm") -> dict[str, Any]:
    """Open a Discord DM or text channel and send a message in the desktop client."""
    msg = (message or "").strip()
    tgt = (target or "").strip()
    if not tgt or not msg:
        return {"ok": False, "error": "Both target and message are required."}
    if os.environ.get("ULTRON_DEMO_MODE") == "1":
        return {"ok": True, "dry_run": True, "action": "send_message", "target": tgt, "kind": kind, "message": msg}

    nav = discord_open_channel(tgt, kind=kind)
    if not nav.get("ok"):
        return nav
    time.sleep(0.4)

    # Discord focuses the message input box right after Quick Switcher navigation
    r1 = desktop_control.type_text(msg, expected_window="Discord")
    if not r1.get("ok"):
        return r1
    time.sleep(0.1)
    r2 = desktop_control.press_key("enter", expected_window="Discord")
    if not r2.get("ok"):
        return r2
    return {"ok": True, "action": "send_message", "target": tgt, "kind": kind}


def discord_search(query: str) -> dict[str, Any]:
    """Search inside the current Discord server/DM via Ctrl+F."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query is required."}
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": foc.get("error", "Could not focus Discord.")}
    r1 = desktop_control.send_hotkey("ctrl", "f", expected_window="Discord")
    if not r1.get("ok"):
        return r1
    time.sleep(0.25)
    r2 = desktop_control.type_text(q, expected_window="Discord")
    if not r2.get("ok"):
        return r2
    r3 = desktop_control.press_key("enter", expected_window="Discord")
    if not r3.get("ok"):
        return r3
    return {"ok": True, "action": "search", "query": q}


def discord_navigate(destination: str) -> dict[str, Any]:
    """Navigate Discord UI: friends, dms, inbox, settings, next_unread, prev_unread, next_server, prev_server."""
    dest = (destination or "").strip().lower().replace(" ", "_")
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": foc.get("error", "Could not focus Discord.")}

    hotkeys: dict[str, tuple[str, ...]] = {
        "inbox": ("ctrl", "i"),
        "next_unread": ("alt", "shift", "down"),
        "prev_unread": ("alt", "shift", "up"),
        "next_server": ("ctrl", "alt", "down"),
        "prev_server": ("ctrl", "alt", "up"),
        "settings": ("ctrl", ","),
    }
    if dest in hotkeys:
        res = desktop_control.send_hotkey(*hotkeys[dest], expected_window="Discord")
        if res.get("ok"):
            return {"ok": True, "action": "navigate", "destination": dest}
        return res

    uia_map = {
        "friends": ["Friends"],
        "dms": ["Direct Messages", "Home"],
        "user_settings": ["User Settings"],
    }
    if dest in uia_map:
        res = uia_inspector.find_and_click_uia(uia_map[dest], app_name="Discord")
        if res.get("clicked"):
            return {"ok": True, "action": "navigate", "destination": dest, "method": "uia"}
        return {"ok": False, "error": f"Could not navigate to '{dest}'."}

    return {"ok": False, "error": f"Unknown Discord destination '{destination}'."}


def discord_read_screen(
    question: str = "Summarize the current Discord channel, recent visible messages, and voice call status.",
    agent: Any = None,
) -> dict[str, Any]:
    """Read/summarize what is currently visible in Discord (messages, channel, VC status)."""
    foc = _ensure_discord_focused(launch_if_missing=True)
    if not foc.get("ok"):
        return {"ok": False, "error": foc.get("error", "Could not focus Discord.")}

    rect = desktop_control.get_active_window_rect()
    if not rect.get("ok"):
        return {"ok": False, "error": rect.get("error", "No active Discord window")}

    client = agent._ensure_client() if (agent and hasattr(agent, "_ensure_client")) else None
    model = getattr(getattr(agent, "settings", None), "llm_model", "") if agent else ""
    if client is not None and model:
        try:
            img = vision_fallback._capture_active_window_image(rect)
            b64_png, _marks, _scale = vision_fallback._annotate_set_of_mark(img, [], rect)
            resp = client.chat.completions.create(
                model=model,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"{question} Keep your answer to 1-3 short spoken sentences."},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                    ],
                }],
                max_tokens=200,
                temperature=0.2,
            )
            summary = (resp.choices[0].message.content or "").strip()
            if summary:
                return {"ok": True, "window_title": rect.get("title"), "summary": summary, "method": "vision"}
        except Exception as exc:
            logger.debug("Discord vision read fallback failed: %s", exc)

    snap = uia_inspector.inspect_active_window()
    names = [c["name"] for c in (snap.get("controls") or [])[:20]]
    return {
        "ok": True,
        "window_title": rect.get("title"),
        "visible_controls": names,
        "method": "uia",
    }


def register_discord_desktop_tools(registry: ToolRegistry, agent: Any = None) -> None:
    registry.register(Tool(
        name="discord_join_vc",
        description="Join a Discord voice channel in the desktop app using Quick Switcher (!channel [server]).",
        parameters={
            "type": "object",
            "properties": {
                "channel_name": {"type": "string", "description": "Voice channel name or saved VC alias."},
                "server_name": {"type": "string", "description": "Optional server name to disambiguate."},
            },
            "required": ["channel_name"],
            "additionalProperties": False,
        },
        handler=discord_join_vc,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_leave_vc",
        description="Leave/disconnect from the current Discord voice channel or voice call.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: discord_leave_vc(agent=agent),
        tier=1,
    ))
    registry.register(Tool(
        name="discord_toggle_mute",
        description="Mute or unmute your microphone in Discord desktop (Ctrl+Shift+M).",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=discord_toggle_mute,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_toggle_deafen",
        description="Deafen or undeafen audio in Discord desktop (Ctrl+Shift+D).",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=discord_toggle_deafen,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_toggle_video",
        description="Turn camera/video on or off in the current Discord call.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: discord_toggle_video(agent=agent),
        tier=1,
    ))
    registry.register(Tool(
        name="discord_toggle_screenshare",
        description="Start or stop screen sharing in the current Discord call.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: discord_toggle_screenshare(agent=agent),
        tier=1,
    ))
    registry.register(Tool(
        name="discord_answer_call",
        description="Answer/accept an incoming Discord call.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: discord_answer_call(agent=agent),
        tier=1,
    ))
    registry.register(Tool(
        name="discord_decline_call",
        description="Decline/ignore an incoming Discord call.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=lambda: discord_decline_call(agent=agent),
        tier=1,
    ))
    registry.register(Tool(
        name="discord_open_channel",
        description="Open a Discord text channel (#), DM (@), or server (*) in the desktop app.",
        parameters={
            "type": "object",
            "properties": {
                "channel_name": {"type": "string"},
                "kind": {"type": "string", "enum": ["text", "dm", "server"], "default": "text"},
            },
            "required": ["channel_name"],
            "additionalProperties": False,
        },
        handler=discord_open_channel,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_send_message",
        description="Send a message to a Discord user (DM) or text channel in the Discord desktop app.",
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Username for DM or channel name for text channel."},
                "message": {"type": "string", "description": "Message text to send."},
                "kind": {"type": "string", "enum": ["dm", "text"], "default": "dm"},
            },
            "required": ["target", "message"],
            "additionalProperties": False,
        },
        handler=discord_send_message,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_search",
        description="Search messages inside the current Discord server or DM.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=discord_search,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_navigate",
        description="Navigate Discord desktop views: friends, dms, inbox, settings, next_unread, prev_unread, next_server, prev_server.",
        parameters={
            "type": "object",
            "properties": {
                "destination": {
                    "type": "string",
                    "enum": ["friends", "dms", "inbox", "settings", "next_unread", "prev_unread", "next_server", "prev_server"],
                }
            },
            "required": ["destination"],
            "additionalProperties": False,
        },
        handler=discord_navigate,
        tier=1,
    ))
    registry.register(Tool(
        name="discord_read_screen",
        description="Read and summarize the active Discord window (channel, messages, or voice call status).",
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string", "default": "Summarize the current Discord channel, recent visible messages, and voice call status."}
            },
            "additionalProperties": False,
        },
        handler=lambda question="Summarize the current Discord channel, recent visible messages, and voice call status.": discord_read_screen(
            question=question,
            agent=agent,
        ),
        tier=1,
    ))
