from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import tempfile
import threading
from pathlib import Path
from typing import Iterable

import numpy as np

logger = logging.getLogger(__name__)


def split_sentences(text: str) -> list[str]:
    text = (text or '').strip()
    if not text:
        return []
    parts = re.split(r'(?<=[.!?])\s+', text)
    out = [p.strip() for p in parts if p.strip()]
    return out or [text]


class TTSEngine:
    def __init__(self, voice: str = 'en-US-ChristopherNeural', voice_volume: float = 0.85, sfx_volume: float = 0.35, fx_enabled: bool = False):
        self.voice = voice
        self.voice_volume = max(0.0, min(1.0, voice_volume))
        self.sfx_volume = max(0.0, min(1.0, sfx_volume))
        self.fx_enabled = fx_enabled
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._speaking = False

    @property
    def speaking(self) -> bool:
        return self._speaking

    def stop(self) -> None:
        self._stop_event.set()
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

    def _reset_stop(self) -> None:
        self._stop_event.clear()

    async def _synthesize_mp3(self, text: str) -> bytes:
        import edge_tts
        communicate = edge_tts.Communicate(text, self.voice)
        buf = bytearray()
        async for chunk in communicate.stream():
            if self._stop_event.is_set():
                break
            if chunk['type'] == 'audio':
                buf.extend(chunk['data'])
        return bytes(buf)

    def _decode_mp3(self, mp3_bytes: bytes) -> tuple[np.ndarray, int]:
        import miniaudio
        decoded = miniaudio.decode(mp3_bytes, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1)
        samples = np.array(decoded.samples, dtype=np.float32)
        return samples, decoded.sample_rate

    def _apply_ultron_fx(self, samples: np.ndarray, sr: int) -> np.ndarray:
        if not self.fx_enabled or len(samples) == 0:
            return samples
        # subtle pitch drop ~ -1.5 semitones via simple resample
        factor = 2 ** (-1.5 / 12.0)
        new_len = max(1, int(len(samples) / factor))
        x_old = np.linspace(0, 1, len(samples), endpoint=False)
        x_new = np.linspace(0, 1, new_len, endpoint=False)
        pitched = np.interp(x_new, x_old, samples).astype(np.float32)
        # light metallic resonance (short comb)
        delay = max(1, int(sr * 0.012))
        reson = np.copy(pitched)
        if len(reson) > delay:
            reson[delay:] += 0.12 * pitched[:-delay]
        # tight room reverb (two short comb echoes)
        out = np.copy(reson)
        for d_ms, gain in ((23, 0.08), (41, 0.05)):
            d = int(sr * d_ms / 1000)
            if len(out) > d:
                out[d:] += gain * reson[:-d]
        # normalize
        peak = float(np.max(np.abs(out))) or 1.0
        out = out / max(1.0, peak)
        return out.astype(np.float32)

    def _play_samples(self, samples: np.ndarray, sr: int, volume: float) -> None:
        import sounddevice as sd
        if len(samples) == 0:
            return
        audio = np.clip(samples * volume, -1.0, 1.0)
        sd.play(audio, sr)
        # wait in small chunks so we can barge-in
        while sd.get_stream() is not None and sd.get_stream().active:
            if self._stop_event.is_set():
                sd.stop()
                break
            sd.sleep(30)

    def play_sfx(self, name: str) -> None:
        try:
            sr = 22050
            t = np.linspace(0, 0.18, int(sr * 0.18), endpoint=False)
            if name == 'awaken':
                freq = 220 + 440 * t / 0.18
                tone = np.sin(2 * np.pi * freq * t) * np.exp(-3 * t)
                tone += 0.2 * np.sin(2 * np.pi * (freq * 2) * t) * np.exp(-5 * t)
            elif name == 'think':
                freq = 440 - 120 * t / 0.18
                tone = 0.6 * np.sin(2 * np.pi * freq * t) * np.exp(-6 * t)
                tone += 0.15 * np.sin(2 * np.pi * 1200 * t) * np.exp(-20 * t)
            else:
                tone = 0.3 * np.sin(2 * np.pi * 330 * t) * np.exp(-8 * t)
            tone = tone.astype(np.float32)
            self._play_samples(tone, sr, self.sfx_volume)
        except Exception as e:
            logger.debug('SFX playback failed: %s', e)

    async def speak_text(self, text: str) -> bool:
        self._reset_stop()
        sentences = split_sentences(text)
        if not sentences:
            return False
        self._speaking = True
        try:
            # pre-synthesize first sentence
            next_task = asyncio.create_task(self._synthesize_mp3(sentences[0]))
            for i, sentence in enumerate(sentences):
                if self._stop_event.is_set():
                    return False
                try:
                    mp3 = await next_task
                except Exception as e:
                    logger.warning('TTS synthesis failed: %s', e)
                    mp3 = b''
                # start synthesizing next while playing current
                if i + 1 < len(sentences) and not self._stop_event.is_set():
                    next_task = asyncio.create_task(self._synthesize_mp3(sentences[i + 1]))
                else:
                    next_task = None
                if mp3 and not self._stop_event.is_set():
                    try:
                        samples, sr = self._decode_mp3(mp3)
                        samples = self._apply_ultron_fx(samples, sr)
                        self._play_samples(samples, sr, self.voice_volume)
                    except Exception as e:
                        logger.warning('TTS playback failed: %s', e)
                if next_task is None:
                    break
            return not self._stop_event.is_set()
        finally:
            self._speaking = False
