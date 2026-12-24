"""Windows UI Automation Tree Inspector — Fast Tier 3 (Milestone 17).

Inspects the active window via `pywinauto` (backend="uia") with strict depth,
node-count, and time caps so complex Electron/browser trees never hang.
"""
from __future__ import annotations

import difflib
import logging
import time
from typing import Any, Optional

from tools.desktop_control import focus_window, set_dpi_awareness

logger = logging.getLogger(__name__)

INTERACTIVE_CONTROL_TYPES = {
    "Button",
    "Edit",
    "MenuItem",
    "TabItem",
    "CheckBox",
    "RadioButton",
    "Hyperlink",
    "ListItem",
    "ComboBox",
}


def is_uia_available() -> bool:
    try:
        import pywinauto  # type: ignore  # noqa: F401
        return True
    except Exception:
        return False


def _get_foreground_uia_window():
    import ctypes
    from pywinauto import Desktop  # type: ignore

    desktop = Desktop(backend="uia")
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if hwnd:
        try:
            return desktop.window(handle=hwnd).wrapper_object()
        except Exception:
            pass
    return desktop.window(active_only=True).wrapper_object()


def inspect_active_window(
    max_depth: int = 14,
    max_nodes: int = 450,
    timeout_sec: float = 3.0,
) -> dict[str, Any]:
    """Extract visible interactive UIA controls from the active foreground window."""
    set_dpi_awareness()
    try:
        import pywinauto  # type: ignore  # noqa: F401
    except Exception:
        return {"ok": False, "controls": [], "error": "pywinauto is not installed."}

    deadline = time.time() + max(0.5, float(timeout_sec))
    controls: list[dict[str, Any]] = []
    handles: dict[int, Any] = {}

    try:
        win = _get_foreground_uia_window()
        win_title = ""
        try:
            win_title = win.window_text() or ""
        except Exception:
            pass

        queue: list[tuple[Any, int]] = [(win, 0)]
        visited = 0
        while queue and visited < max_nodes and time.time() < deadline:
            ctrl, depth = queue.pop(0)
            visited += 1
            try:
                info = ctrl.element_info
                ctype = str(getattr(info, "control_type", "") or "")
                name = str(getattr(info, "name", "") or "").strip()
                visible = True
                try:
                    visible = bool(ctrl.is_visible())
                except Exception:
                    pass
                if visible and ctype in INTERACTIVE_CONTROL_TYPES and name:
                    r = ctrl.rectangle()
                    if r.right > r.left and r.bottom > r.top:
                        cid = len(controls) + 1
                        controls.append({
                            "id": cid,
                            "name": name,
                            "control_type": ctype,
                            "bbox": {
                                "left": int(r.left),
                                "top": int(r.top),
                                "right": int(r.right),
                                "bottom": int(r.bottom),
                            },
                        })
                        handles[cid] = ctrl
                if depth < max_depth:
                    for child in ctrl.children():
                        if visited + len(queue) >= max_nodes * 2:
                            break
                        queue.append((child, depth + 1))
            except Exception:
                continue

        return {
            "ok": True,
            "window_title": win_title,
            "controls": controls,
            "_handles": handles,
        }
    except Exception as exc:
        return {"ok": False, "controls": [], "error": str(exc)}


def _match_control(target: str, controls: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], float, list[str]]:
    q = (target or "").strip().lower()
    if not q or not controls:
        return None, 0.0, []

    best: Optional[dict[str, Any]] = None
    best_score = 0.0
    scored: list[tuple[float, dict[str, Any]]] = []

    for c in controls:
        name_low = c["name"].lower()
        if name_low == q:
            score = 100.0
        elif q in name_low or name_low in q:
            score = 88.0
        else:
            score = difflib.SequenceMatcher(None, q, name_low).ratio() * 100.0
        scored.append((score, c))
        if score > best_score:
            best_score = score
            best = c

    scored.sort(key=lambda x: -x[0])
    top_names = [x[1]["name"] for x in scored[:5]]
    return best, best_score, top_names


def find_and_click_uia(
    target_description: str | list[str],
    app_name: Optional[str] = None,
    min_confidence: float = 72.0,
) -> dict[str, Any]:
    """Find and invoke/click a UI control via UIA. Accepts one label or fallback labels."""
    if app_name:
        foc = focus_window(app_name, launch_app_if_missing=None)
        if not foc.get("ok"):
            return {"clicked": False, "found": False, "error": foc.get("error", "Focus failed"), "candidates": []}

    snap = inspect_active_window()
    if not snap.get("ok"):
        return {"clicked": False, "found": False, "error": snap.get("error", "UIA unavailable"), "candidates": []}

    controls = snap.get("controls") or []
    handles = snap.get("_handles") or {}
    targets = [target_description] if isinstance(target_description, str) else list(target_description)

    best = None
    score = 0.0
    candidates: list[str] = []
    for t in targets:
        b, sc, cands = _match_control(t, controls)
        if not candidates:
            candidates = cands
        if b and sc > score:
            best, score = b, sc

    if not best or score < min_confidence:
        return {
            "clicked": False,
            "found": False,
            "method": "uia",
            "candidates": candidates,
            "controls": controls,
        }

    ctrl = handles.get(best["id"])
    if ctrl is not None:
        try:
            if hasattr(ctrl, "invoke"):
                ctrl.invoke()
            else:
                ctrl.click_input()
            return {
                "clicked": True,
                "found": True,
                "control_name": best["name"],
                "control_type": best["control_type"],
                "method": "uia",
                "confidence": round(score / 100.0, 2),
            }
        except Exception:
            try:
                ctrl.click_input()
                return {
                    "clicked": True,
                    "found": True,
                    "control_name": best["name"],
                    "control_type": best["control_type"],
                    "method": "uia",
                    "confidence": round(score / 100.0, 2),
                }
            except Exception as exc:
                return {"clicked": False, "found": True, "error": str(exc), "candidates": candidates}

    return {"clicked": False, "found": False, "method": "uia", "candidates": candidates, "controls": controls}
