"""Lightweight Vision + Set-of-Mark Fallback & Unified click_ui_element (Milestone 17).

- Tier 3 (`uia_inspector`) always runs first (fast, zero vision tokens).
- Tier 4 captures ONLY the active window region via `mss` in memory, scales down to <=1280px
  wide, annotates numbered Set-of-Mark bounding boxes, and asks the configured multimodal
  LLM for strict JSON coordinates/mark_id.
- Enforces destructive-action confirmation guard, max 5 UI actions per turn, and
  foreground-window lock before clicking.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import re
from typing import Any, Optional

from tools import desktop_control, uia_inspector
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

DESTRUCTIVE_KEYWORDS = (
    "delete",
    "remove",
    "uninstall",
    "format",
    "buy",
    "purchase",
    "pay",
    "send",
    "transfer",
    "shutdown",
    "reset",
)

MAX_UI_ACTIONS_PER_TURN = 5
_TURN_ACTION_COUNT = 0


def reset_turn_ui_actions() -> None:
    global _TURN_ACTION_COUNT
    _TURN_ACTION_COUNT = 0


def is_destructive_label(text: str) -> Optional[str]:
    low = (text or "").strip().lower()
    for kw in DESTRUCTIVE_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", low):
            return kw
    return None


def _capture_active_window_image(rect: dict[str, Any]):
    import mss  # type: ignore
    from PIL import Image  # type: ignore

    region = {
        "left": int(rect["left"]),
        "top": int(rect["top"]),
        "width": max(1, int(rect["width"])),
        "height": max(1, int(rect["height"])),
    }
    with mss.mss() as sct:
        shot = sct.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.rgb)
    return img


def _annotate_set_of_mark(img, controls: list[dict[str, Any]], rect: dict[str, Any], max_width: int = 1280):
    from PIL import ImageDraw  # type: ignore

    orig_w, orig_h = img.size
    scale = 1.0
    if orig_w > max_width:
        scale = max_width / float(orig_w)
        new_h = max(1, int(round(orig_h * scale)))
        img = img.resize((max_width, new_h))

    draw = ImageDraw.Draw(img)
    win_l = int(rect["left"])
    win_t = int(rect["top"])

    marks: dict[int, dict[str, Any]] = {}
    for c in controls[:40]:
        cid = int(c["id"])
        bb = c["bbox"]
        x1 = int((bb["left"] - win_l) * scale)
        y1 = int((bb["top"] - win_t) * scale)
        x2 = int((bb["right"] - win_l) * scale)
        y2 = int((bb["bottom"] - win_t) * scale)
        if x2 <= x1 or y2 <= y1:
            continue
        draw.rectangle([x1, y1, x2, y2], outline="red", width=2)
        draw.text((x1 + 2, max(0, y1 - 12)), str(cid), fill="yellow")
        marks[cid] = bb

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, marks, scale


def _bbox_center(bb: dict[str, int]) -> tuple[int, int]:
    cx = int(round((int(bb["left"]) + int(bb["right"])) / 2.0))
    cy = int(round((int(bb["top"]) + int(bb["bottom"])) / 2.0))
    return cx, cy


def norm_to_screen(norm_x: float, norm_y: float, rect: dict[str, Any]) -> tuple[int, int]:
    nx = max(0.0, min(1.0, float(norm_x)))
    ny = max(0.0, min(1.0, float(norm_y)))
    sx = int(round(int(rect["left"]) + nx * int(rect["width"])))
    sy = int(round(int(rect["top"]) + ny * int(rect["height"])))
    return sx, sy


def _ask_vision_llm(agent: Any, b64_png: str, target_description: str) -> dict[str, Any]:
    """Query the configured multimodal LLM and parse strict JSON response."""
    client = agent._ensure_client() if (agent and hasattr(agent, "_ensure_client")) else None
    model = getattr(getattr(agent, "settings", None), "llm_model", "") if agent else ""
    if client is None or not model:
        return {"ok": False, "error": "No multimodal LLM client configured for vision fallback."}

    prompt = (
        f"Locate UI element: '{target_description}'. "
        "If a red numbered Set-of-Mark box matches, return its mark_id. "
        "Otherwise return normalized coordinates (0.0 to 1.0) inside this window image. "
        'Reply ONLY with JSON: {"action":"click"|"not_found","mark_id":int|null,"norm_x":float|null,"norm_y":float|null,"label":str,"confidence":float}'
    )
    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_png}"}},
                    ],
                }
            ],
            max_tokens=160,
            temperature=0,
        )
        raw = (resp.choices[0].message.content or "").strip()
        m = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not m:
            return {"ok": False, "error": "Vision model did not return valid JSON."}
        data = json.loads(m.group(0))
        return {"ok": True, "result": data}
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "image" in low or "multimodal" in low or "vision" in low or "400" in low:
            return {"ok": False, "error": f"Active LLM model '{model}' does not support image inputs."}
        return {"ok": False, "error": f"Vision fallback failed: {msg[:120]}"}


def locate_and_click(
    target_description: str,
    app_name: Optional[str] = None,
    confirm_destructive: bool = False,
    agent: Any = None,
    uia_controls: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Tier 4 vision fallback: capture active window, ask multimodal LLM, click safely."""
    rect = desktop_control.get_active_window_rect()
    if not rect.get("ok"):
        return {"clicked": False, "error": rect.get("error", "No active window")}

    expected_win = app_name or rect.get("title") or None
    try:
        img = _capture_active_window_image(rect)
        b64_png, marks, _scale = _annotate_set_of_mark(img, uia_controls or [], rect)
    except Exception as exc:
        return {"clicked": False, "error": f"Screen capture failed: {exc}"}

    llm_res = _ask_vision_llm(agent, b64_png, target_description)
    if not llm_res.get("ok"):
        return {"clicked": False, "error": llm_res.get("error", "Vision unavailable")}

    parsed = llm_res["result"]
    if parsed.get("action") != "click":
        return {"clicked": False, "found": False, "method": "vision", "label": parsed.get("label", "")}

    matched_label = str(parsed.get("label") or target_description)
    kw = is_destructive_label(matched_label) or is_destructive_label(target_description)
    if kw and not confirm_destructive:
        return {
            "clicked": False,
            "needs_confirmation": True,
            "matched_label": matched_label,
            "reason": f"Matched label '{matched_label}' contains destructive keyword '{kw}'.",
        }

    mark_id = parsed.get("mark_id")
    if mark_id is not None and int(mark_id) in marks:
        sx, sy = _bbox_center(marks[int(mark_id)])
    elif parsed.get("norm_x") is not None and parsed.get("norm_y") is not None:
        sx, sy = norm_to_screen(float(parsed["norm_x"]), float(parsed["norm_y"]), rect)
    else:
        return {"clicked": False, "found": False, "error": "Vision returned no mark_id or coordinates."}

    click_res = desktop_control.safe_click(sx, sy, expected_window=expected_win)
    if not click_res.get("ok"):
        return {"clicked": False, **click_res}
    return {
        "clicked": True,
        "found": True,
        "method": "vision",
        "label": matched_label,
        "x": sx,
        "y": sy,
        "confidence": float(parsed.get("confidence") or 0.0),
    }


def click_ui_element(
    target_description: str,
    app_name: Optional[str] = None,
    confirm_destructive: bool = False,
    agent: Any = None,
) -> dict[str, Any]:
    """Unified Tier 3 (UIA) -> Tier 4 (Vision) UI element clicker with safety guards."""
    global _TURN_ACTION_COUNT

    kw = is_destructive_label(target_description)
    if kw and not confirm_destructive:
        return {
            "clicked": False,
            "needs_confirmation": True,
            "matched_label": target_description,
            "reason": f"Target '{target_description}' contains destructive keyword '{kw}'.",
        }

    if _TURN_ACTION_COUNT >= MAX_UI_ACTIONS_PER_TURN:
        return {
            "clicked": False,
            "error": f"UI action limit ({MAX_UI_ACTIONS_PER_TURN} per turn) reached.",
        }

    if app_name:
        foc = desktop_control.focus_window(app_name, launch_app_if_missing=None)
        if not foc.get("ok"):
            return {"clicked": False, "error": foc.get("error", "Focus failed")}

    # Step 1: Fast Tier 3 UIA
    uia_res = uia_inspector.find_and_click_uia(target_description, app_name=None)
    if uia_res.get("clicked"):
        _TURN_ACTION_COUNT += 1
        return uia_res

    # Step 2: Lightweight Tier 4 Vision + Set-of-Mark fallback
    vis_res = locate_and_click(
        target_description=target_description,
        app_name=app_name,
        confirm_destructive=confirm_destructive,
        agent=agent,
        uia_controls=uia_res.get("controls") or [],
    )
    if vis_res.get("clicked"):
        _TURN_ACTION_COUNT += 1
    return vis_res


def register_desktop_ui_tools(registry: ToolRegistry, agent: Any = None) -> None:
    registry.register(Tool(
        name="click_ui_element",
        description="Click a button, menu item, or UI element in the active app (UIA first, vision fallback).",
        parameters={
            "type": "object",
            "properties": {
                "target_description": {"type": "string", "description": "Label or description of the UI element to click."},
                "app_name": {"type": "string", "description": "Optional app/window title to focus first."},
                "confirm_destructive": {"type": "boolean", "default": False},
            },
            "required": ["target_description"],
            "additionalProperties": False,
        },
        handler=lambda target_description, app_name=None, confirm_destructive=False: click_ui_element(
            target_description=target_description,
            app_name=app_name,
            confirm_destructive=confirm_destructive,
            agent=agent,
        ),
        tier=1,
    ))
    registry.register(Tool(
        name="focus_app_window",
        description="Bring a running app window to the foreground, optionally launching it if missing.",
        parameters={
            "type": "object",
            "properties": {
                "title_substring": {"type": "string"},
                "launch_app_if_missing": {"type": "string"},
            },
            "required": ["title_substring"],
            "additionalProperties": False,
        },
        handler=lambda title_substring, launch_app_if_missing=None: desktop_control.focus_window(
            title_substring=title_substring,
            launch_app_if_missing=launch_app_if_missing,
        ),
        tier=1,
    ))
