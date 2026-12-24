"""Global Non-Admin Emergency Abort Hotkey (Milestone 18).

Uses `pynput.keyboard.GlobalHotKeys` in a daemon thread (never `keyboard`, which
requires elevated permissions on many setups). Default hotkey: `<ctrl>+<alt>+x`
(avoids Windows' reserved Ctrl+Shift+Esc Task Manager shortcut).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


class GlobalAbortHotkey:
    def __init__(
        self,
        routine_runner: Any,
        tts: Any = None,
        hotkey: str = "<ctrl>+<alt>+x",
    ):
        self.routine_runner = routine_runner
        self.tts = tts
        self.hotkey = hotkey or "<ctrl>+<alt>+x"
        self._listener = None
        self.available = False
        self.error: Optional[str] = None

    def _on_trigger(self) -> None:
        try:
            if self.routine_runner and self.routine_runner.is_running():
                self.routine_runner.abort(reason="hotkey")
            if self.tts is not None and hasattr(self.tts, "stop"):
                self.tts.stop()
        except Exception as exc:
            logger.debug("Abort hotkey handler error: %s", exc)

    def start(self) -> bool:
        try:
            from pynput import keyboard  # type: ignore

            listener = keyboard.GlobalHotKeys({self.hotkey: self._on_trigger})
            listener.daemon = True
            listener.start()
            self._listener = listener
            self.available = True
            self.error = None
            logger.info("Global emergency abort hotkey registered: %s", self.hotkey)
            return True
        except Exception as exc:
            self.available = False
            self.error = str(exc)
            logger.info("Global abort hotkey unavailable (%s)", exc)
            return False

    def stop(self) -> None:
        try:
            if self._listener is not None:
                self._listener.stop()
        except Exception:
            pass
        self._listener = None
