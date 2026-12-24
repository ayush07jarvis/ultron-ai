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
        # normalize punctuation
        import re as _re
        tn = _re.sub(r"[^a-z0-9\s']", ' ', t)
        tn = _re.sub(r"\s+", ' ', tn).strip()
        if self.wake_word in tn:
            return True
        # common STT mishearings for "ultron"
        if self.wake_word == 'ultron':
            for alias in (
                'altron', 'oltron', 'ultran', 'ultrone', 'eltron', 'ultrawn', 'ultra on',
                'old tron', 'all tron', 'ul drone', 'l drone', 'el drone', 'ill drone', "i'll drone",
                'aldron', 'oldron', 'voltron', 'ultrons'
            ):
                if alias in tn:
                    return True
            # token-level fuzzy: "drone/drawn" often appears when user said ultron
            words = tn.split()
            wordset = set(words)
            if 'ultron' in wordset:
                return True
            if any(w in wordset for w in ('drone', 'drawn', 'drown', 'tron', 'dron', 'ultraman')):
                # accept only short utterances to reduce false positives
                if len(words) <= 5:
                    return True
            # "hey electron" / "hey ultron" mishears where a *tron/*dron word appears
            if len(words) <= 4 and any(w.endswith('tron') or w.endswith('dron') or w.endswith('drawn') for w in words):
                return True
        # Fuzzy similarity fallback for any wake word
        import difflib as _dl
        for w in tn.split():
            if len(w) >= 4 and _dl.SequenceMatcher(None, self.wake_word, w).ratio() >= 0.76:
                return True
        return False

    def extract_command_after_wake(self, transcript: str) -> str:
        t = (transcript or '').strip()
        low = t.lower()
        import re as _re
        tn = _re.sub(r"[^a-z0-9\s']", ' ', low)
        tn = _re.sub(r"\s+", ' ', tn).strip()
        idx = tn.find(self.wake_word)
        found = self.wake_word
        if idx == -1 and self.wake_word == 'ultron':
            for alias in (
                'altron', 'oltron', 'ultran', 'ultrone', 'eltron', 'ultrawn', 'ultra on',
                'old tron', 'all tron', 'ul drone', 'l drone', 'el drone', 'ill drone', "i'll drone",
                'aldron', 'oldron', 'voltron', 'ultrons'
            ):
                idx = tn.find(alias)
                if idx != -1:
                    found = alias
                    break
            if idx == -1:
                # token fallback: common Ultrons mishearings
                words = tn.split()
                for i, w in enumerate(words):
                    if (w in {'drone', 'drawn', 'drown', 'tron', 'dron', 'ultraman'} or (len(words) <= 4 and (w.endswith('tron') or w.endswith('dron') or w.endswith('drawn')))) and len(words) <= 6:
                        found = w
                        idx = tn.find(w)
                        break
        if idx == -1:
            return t
        # Use normalized position to cut; best-effort
        cmd = tn[idx + len(found):].strip(' ,:.-')
        return cmd
