from __future__ import annotations

import difflib
import logging
import re

logger = logging.getLogger(__name__)

# Common STT mishearings for "ultron".
_WAKE_ALIASES = (
    'altron', 'oltron', 'ultran', 'ultrone', 'eltron', 'ultrawn', 'ultra on',
    'old tron', 'all tron', 'ul drone', 'l drone', 'el drone', 'ill drone', "i'll drone",
    'aldron', 'oldron', 'voltron', 'ultrons',
)
_FUZZY_WAKE_TOKENS = {'drone', 'drawn', 'drown', 'tron', 'dron', 'ultraman'}


def _normalize_transcript(text: str) -> str:
    tn = re.sub(r"[^a-z0-9\s']", ' ', (text or '').lower())
    return re.sub(r"\s+", ' ', tn).strip()


def _find_wake_match(tn: str, wake_word: str) -> tuple[int, str]:
    """Return the start index and matched token for a wake word/phrase."""
    idx = tn.find(wake_word)
    found = wake_word
    if idx == -1 and wake_word == 'ultron':
        for alias in _WAKE_ALIASES:
            idx = tn.find(alias)
            if idx != -1:
                found = alias
                break
        if idx == -1:
            words = tn.split()
            for w in words:
                fuzzy_hit = w in _FUZZY_WAKE_TOKENS or (
                    len(words) <= 4 and (w.endswith('tron') or w.endswith('dron') or w.endswith('drawn'))
                )
                if fuzzy_hit and len(words) <= 6:
                    found = w
                    idx = tn.find(w)
                    break
    return idx, found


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
        tn = _normalize_transcript(transcript)
        if self.wake_word in tn:
            return True
        if self.wake_word == 'ultron':
            if any(alias in tn for alias in _WAKE_ALIASES):
                return True
            words = tn.split()
            wordset = set(words)
            # token-level fuzzy: "drone/drawn" often appears when user said ultron
            if any(w in wordset for w in _FUZZY_WAKE_TOKENS) and len(words) <= 5:
                return True
            # "hey electron" / "hey ultron" mishears where a *tron/*dron word appears
            if len(words) <= 4 and any(w.endswith(('tron', 'dron', 'drawn')) for w in words):
                return True
        # Fuzzy similarity fallback for any wake word
        for w in tn.split():
            if len(w) >= 4 and difflib.SequenceMatcher(None, self.wake_word, w).ratio() >= 0.76:
                return True
        return False

    def extract_command_after_wake(self, transcript: str) -> str:
        t = (transcript or '').strip()
        tn = _normalize_transcript(transcript)
        idx, found = _find_wake_match(tn, self.wake_word)
        if idx == -1:
            return t
        # Use normalized position to cut; best-effort
        return tn[idx + len(found):].strip(' ,:.-')
