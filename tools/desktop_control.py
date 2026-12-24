"""DPI-Aware Windows Desktop Window & Input Controller (Milestone 17).

- Sets process DPI awareness so coordinates match multi-monitor / high-DPI screens.
- Enables pyautogui.FAILSAFE = True strictly.
- Verifies expected foreground window before sending clicks, hotkeys, or text.
"""
from __future__ import annotations

import ctypes
import logging
import os
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

_DPI_SET = False


def set_dpi_awareness() -> bool:
    """Enable per-monitor DPI awareness on Windows (safe no-op on non-Windows)."""
    global _DPI_SET
    if _DPI_SET or os.name != "nt":
        return _DPI_SET
    try:
        user32 = ctypes.windll.user32
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            _DPI_SET = True
            return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        _DPI_SET = True
        return True
    except Exception:
        return False


def _get_pyautogui():
    try:
        import pyautogui  # type: ignore
        pyautogui.FAILSAFE = True
        return pyautogui
    except Exception:
        return None


def _foreground_title() -> str:
    if os.name != "nt":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value or ""
    except Exception:
        return ""


def get_active_window_rect() -> dict[str, Any]:
    """Return exact (left, top, width, height) and title of the active foreground window."""
    set_dpi_awareness()
    if os.name != "nt":
        return {"ok": False, "error": "Windows only"}
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"ok": False, "error": "No active foreground window"}

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rect = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return {"ok": False, "error": "GetWindowRect failed"}
        width = max(1, int(rect.right - rect.left))
        height = max(1, int(rect.bottom - rect.top))
        return {
            "ok": True,
            "title": _foreground_title(),
            "left": int(rect.left),
            "top": int(rect.top),
            "width": width,
            "height": height,
            "right": int(rect.right),
            "bottom": int(rect.bottom),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _focus_existing_window(title_substring: str) -> Optional[str]:
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    needle = (title_substring or "").strip().lower()
    matched: dict[str, Optional[str]] = {"title": None}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        if needle in title.lower():
            # Attach thread input so SetForegroundWindow succeeds reliably from background processes
            fg_hwnd = user32.GetForegroundWindow()
            cur_tid = kernel32.GetCurrentThreadId()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
            attached_fg = False
            attached_tgt = False
            try:
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                if tgt_tid and tgt_tid != cur_tid:
                    attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                else:
                    user32.ShowWindow(hwnd, 5)  # SW_SHOW
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached_tgt:
                    user32.AttachThreadInput(cur_tid, tgt_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
            matched["title"] = title
            return False
        return True

    try:
        user32.EnumWindows(enum_cb, 0)
    except Exception:
        pass
    if matched["title"]:
        time.sleep(0.15)
    return matched["title"]


def focus_window(
    title_substring: str,
    launch_app_if_missing: Optional[str] = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Find a running window by title substring, restore & focus it; optionally launch and wait."""
    set_dpi_awareness()
    needle = (title_substring or "").strip()
    if not needle:
        return {"ok": False, "error": "title_substring is required"}

    title = _focus_existing_window(needle)
    if title:
        return {"ok": True, "matched": title, "launched": False}

    if launch_app_if_missing:
        from tools.windows_launcher import open_app
        launch_res = open_app(launch_app_if_missing)
        if not launch_res.get("opened"):
            return {"ok": False, "error": launch_res.get("error", "Launch failed"), "launch": launch_res}
        deadline = time.time() + max(1.0, float(timeout))
        while time.time() < deadline:
            time.sleep(0.35)
            title = _focus_existing_window(needle)
            if title:
                return {"ok": True, "matched": title, "launched": True}
        return {"ok": False, "error": f"Launched '{launch_app_if_missing}', but window '{needle}' did not appear within {timeout}s."}

    return {"ok": False, "error": f"Window matching '{needle}' not found."}


def _check_expected_window(expected_window: Optional[str]) -> Optional[dict[str, Any]]:
    if not expected_window:
        return None
    fg = _foreground_title()
    if expected_window.lower() in fg.lower():
        return None
    # One quick re-focus attempt in case Electron window lagged slightly
    _focus_existing_window(expected_window)
    fg = _foreground_title()
    if expected_window.lower() in fg.lower():
        return None
    return {
        "ok": False,
        "aborted": True,
        "error": f"Foreground window lock aborted input: expected '{expected_window}', got '{fg or '(none)'}'.",
    }


def send_hotkey(*keys: str, expected_window: Optional[str] = None) -> dict[str, Any]:
    """Send a keyboard hotkey after verifying foreground window lock."""
    set_dpi_awareness()
    abort = _check_expected_window(expected_window)
    if abort:
        return abort
    pag = _get_pyautogui()
    if pag is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    try:
        pag.hotkey(*keys)
        return {"ok": True, "keys": list(keys)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def type_text(text: str, interval: float = 0.01, expected_window: Optional[str] = None) -> dict[str, Any]:
    """Type text safely after verifying foreground window lock."""
    set_dpi_awareness()
    abort = _check_expected_window(expected_window)
    if abort:
        return abort
    pag = _get_pyautogui()
    if pag is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    try:
        pag.write(text, interval=interval)
        return {"ok": True, "length": len(text)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def press_key(key: str, expected_window: Optional[str] = None) -> dict[str, Any]:
    set_dpi_awareness()
    abort = _check_expected_window(expected_window)
    if abort:
        return abort
    pag = _get_pyautogui()
    if pag is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    try:
        pag.press(key)
        return {"ok": True, "key": key}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def safe_click(x: int, y: int, expected_window: Optional[str] = None) -> dict[str, Any]:
    """Click at physical screen coordinates (x, y) after verifying foreground window lock."""
    set_dpi_awareness()
    abort = _check_expected_window(expected_window)
    if abort:
        return abort
    pag = _get_pyautogui()
    if pag is None:
        return {"ok": False, "error": "pyautogui is not installed."}
    try:
        pag.click(int(x), int(y))
        return {"ok": True, "x": int(x), "y": int(y)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
