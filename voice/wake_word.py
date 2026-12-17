from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)


class WakeWordDetector:
    """Wake word detector. Uses openwakeword if available, else disabled (PTT fallback)."""

    def __init__(self, wake_word: str = 'ultron', enabled: bool = True):
        self.wake_word = wake_word.lower().strip()
        self.enabled = enabled
        self._available = False
        self._model = None
        self._oww = None
        if enabled:
            self._init()

    def _init(self) -> None:
        try:
            from openwakeword.model import Model
            # try default models; user can say 'hey jarvis' style models may not include ultron
            # so we fall back to transcript matching
            self._model = Model()
            self._oww = True
            self._available = True
            logger.info('openwakeword loaded (wake word support enabled; transcript fallback for custom word).')
        except Exception as e:
            self._available = False
            logger.info('Wake word engine unavailable (%s). Use PTT Ctrl+Shift+Space.', e)

    @property
    def available(self) -> bool:
        return self._available

    def heard_wake_word(self, transcript: str) -> bool:
        if not transcript:
            return False
        t = transcript.lower().strip()
        return self.wake_word in t

    def extract_command_after_wake(self, transcript: str) -> str:
        t = (transcript or '').strip()
        low = t.lower()
        idx = low.find(self.wake_word)
        if idx == -1:
            return t
        cmd = t[idx + len(self.wake_word):].strip(' ,:.-')
        return cmd
