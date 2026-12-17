from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)


class AudioDucker:
    """Lowers/restores system output volume. Safe no-op when unavailable."""

    def __init__(self, duck_volume: float = 0.15):
        self.duck_volume = max(0.0, min(1.0, duck_volume))
        self._original: float | None = None
        self._lock = threading.Lock()
        self._available = False
        self._endpoint = None
        self._init()

    def _init(self) -> None:
        try:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            devices = AudioUtilities.GetSpeakers()
            # Newer pycaw exposes EndpointVolume directly
            endpoint = getattr(devices, 'EndpointVolume', None)
            if endpoint is None:
                interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                endpoint = cast(interface, POINTER(IAudioEndpointVolume))
            self._endpoint = endpoint
            self._available = True
            logger.info('Audio ducking enabled (pycaw).')
        except Exception as e:
            self._available = False
            logger.info('Audio ducking unavailable (safe no-op): %s', e)

    def _get_volume(self) -> float | None:
        if not self._available or self._endpoint is None:
            return None
        try:
            return float(self._endpoint.GetMasterVolumeLevelScalar())
        except Exception:
            return None

    def _set_volume(self, value: float) -> None:
        if not self._available or self._endpoint is None:
            return
        try:
            self._endpoint.SetMasterVolumeLevelScalar(max(0.0, min(1.0, value)), None)
        except Exception as e:
            logger.warning('Failed to set volume: %s', e)

    def duck(self) -> None:
        with self._lock:
            if not self._available:
                return
            current = self._get_volume()
            if current is None:
                return
            if self._original is None:
                self._original = current
            target = min(current, self.duck_volume)
            steps = 5
            for i in range(1, steps + 1):
                self._set_volume(current + (target - current) * (i / steps))
                time.sleep(0.03)

    def restore(self) -> None:
        with self._lock:
            if not self._available or self._original is None:
                return
            current = self._get_volume() or self.duck_volume
            target = self._original
            steps = 5
            for i in range(1, steps + 1):
                self._set_volume(current + (target - current) * (i / steps))
                time.sleep(0.03)
            self._original = None
