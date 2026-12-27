from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import subprocess
import tempfile
import threading
import time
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
    def __init__(self, voice: str = 'en-US-ChristopherNeural', voice_volume: float = 0.85, sfx_volume: float = 0.35, fx_enabled: bool = False, speaker_device: str = '', speech_rate: int = 0, fx_depth: float = 0.35):
        self.voice = voice
        self.voice_volume = max(0.0, min(1.0, voice_volume))
        self.sfx_volume = max(0.0, min(1.0, sfx_volume))
        self.fx_enabled = fx_enabled
        self.speaker_device = (speaker_device or '').strip()
        self.speech_rate = int(max(-30, min(30, speech_rate)))
        self.fx_depth = float(max(0.0, min(1.0, fx_depth)))
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._speaking = False
        self._playing = False
        self.last_first_audio_ms: float = 0.0
        self.last_tts_route: str = 'edge'
        self._mp3_cache: dict[tuple[str, str, str], bytes] = {}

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

    async def prewarm(self, phrases: list[str] | None = None) -> None:
        """Pre-synthesize common phrases into memory cache to reduce first-response latency."""
        phrases = phrases or [
            "Yes?",
            "Online.",
            "Shutting down.",
            "Done.",
            "Mic off.",
            "Mic on.",
            "I did not catch that.",
        ]
        for phrase in phrases:
            if self._stop_event.is_set():
                break
            text = (phrase or '').strip()
            if not text:
                continue
            try:
                await self._synthesize_mp3(text)
            except Exception:
                logger.debug('TTS prewarm skipped for phrase: %r', text[:40])

    def _edge_rate_str(self) -> str:
        r = int(max(-30, min(30, getattr(self, 'speech_rate', 0) or 0)))
        sign = '+' if r >= 0 else ''
        return f"{sign}{r}%"

    async def _synthesize_mp3(self, text: str) -> bytes:
        rate = self._edge_rate_str()
        key = (self.voice, rate, text)
        cached = self._mp3_cache.get(key)
        if cached:
            return cached
        import edge_tts
        try:
            communicate = edge_tts.Communicate(text, self.voice, rate=rate)
        except TypeError:
            # older edge-tts signature fallback
            communicate = edge_tts.Communicate(text, self.voice)
        buf = bytearray()
        async for chunk in communicate.stream():
            if self._stop_event.is_set():
                break
            if chunk['type'] == 'audio':
                buf.extend(chunk['data'])
        data = bytes(buf)
        if data and not self._stop_event.is_set():
            if len(self._mp3_cache) >= 128:
                try:
                    self._mp3_cache.pop(next(iter(self._mp3_cache)))
                except Exception:
                    pass
            self._mp3_cache[key] = data
        return data

    def _decode_mp3(self, mp3_bytes: bytes) -> tuple[np.ndarray, int]:
        import miniaudio
        decoded = miniaudio.decode(mp3_bytes, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=1)
        samples = np.array(decoded.samples, dtype=np.float32)
        return samples, decoded.sample_rate

    def _apply_ultron_fx(self, samples: np.ndarray, sr: int) -> np.ndarray:
        if not self.fx_enabled or len(samples) == 0:
            return samples
        depth = float(max(0.0, min(1.0, getattr(self, 'fx_depth', 0.65) or 0.0)))
        # Deep robotic pitch drop (-1.8 to -4.2 semitones depending on depth)
        semitones = -1.8 - (depth * 2.4)
        factor = 2 ** (semitones / 12.0)
        new_len = max(1, int(len(samples) / factor))
        x_old = np.linspace(0, 1, len(samples), endpoint=False)
        x_new = np.linspace(0, 1, new_len, endpoint=False)
        pitched = np.interp(x_new, x_old, samples).astype(np.float32)

        # Subtle robotic sub-harmonic / ring-mod carrier (42 Hz) for synthetic timbre
        t = np.arange(len(pitched), dtype=np.float32) / float(max(1, sr))
        ring = 1.0 - (0.08 + 0.14 * depth) * (0.5 * (1.0 - np.cos(2.0 * np.pi * 42.0 * t)))
        robotic = pitched * ring

        # Dual-tap metallic resonator (7 ms & 13 ms)
        reson = np.copy(robotic)
        for m_ms, gain in ((7, 0.14 + 0.18 * depth), (13, 0.08 + 0.12 * depth)):
            d = max(1, int(sr * m_ms / 1000))
            if len(reson) > d:
                reson[d:] += gain * robotic[:-d]

        # Tight cybernetic chamber reflections (21 ms & 37 ms)
        out = np.copy(reson)
        for d_ms, gain in ((21, 0.06 + 0.12 * depth), (37, 0.04 + 0.08 * depth)):
            d = max(1, int(sr * d_ms / 1000))
            if len(out) > d:
                out[d:] += gain * reson[:-d]

        # Warm soft-clip & peak normalize for crisp, booming intelligibility
        out = np.tanh(out * (1.15 + 0.35 * depth)).astype(np.float32)
        peak = float(np.max(np.abs(out))) or 1.0
        out = (out / max(1.0, peak)) * 0.95
        return out.astype(np.float32)

    def _resolve_output_device(self):
        dev = (getattr(self, 'speaker_device', '') or '').strip()
        if not dev or dev.lower() in {'auto', 'default', 'system', 'system default'}:
            return None
        try:
            # allow numeric index
            return int(dev)
        except Exception:
            return dev

    def _play_samples(self, samples: np.ndarray, sr: int, volume: float) -> None:
        import sounddevice as sd
        if len(samples) == 0:
            return
        audio = np.clip(samples * volume, -1.0, 1.0)
        device = self._resolve_output_device()
        self._playing = True
        try:
            sd.play(audio, sr, device=device)
            # wait in small chunks so we can barge-in
            while sd.get_stream() is not None and sd.get_stream().active:
                if self._stop_event.is_set():
                    sd.stop()
                    break
                sd.sleep(30)
        finally:
            self._playing = False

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

    def _speak_local_fallback(self, text: str) -> bool:
        """Offline/local TTS fallback (pyttsx3 or Windows SAPI)."""
        if not text or self._stop_event.is_set():
            return False
        # Try pyttsx3 first (optional)
        try:
            import pyttsx3  # type: ignore
            engine = pyttsx3.init()
            try:
                engine.setProperty('volume', max(0.0, min(1.0, self.voice_volume)))
            except Exception:
                pass
            engine.say(text)
            engine.runAndWait()
            return not self._stop_event.is_set()
        except Exception:
            pass
        # Windows SAPI via PowerShell (no extra python deps)
        try:
            safe = (text or '').replace("'", "''")
            rate_val = -2 if self.fx_enabled else 0
            cmd = [
                'powershell', '-NoProfile', '-Command',
                "Add-Type -AssemblyName System.Speech; "
                "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Rate={rate_val}; "
                f"$s.Volume=[int]({max(0, min(100, int(self.voice_volume*100)))}); "
                f"$s.Speak('{safe}');"
            ]
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            return not self._stop_event.is_set()
        except Exception as e:
            logger.warning('Local TTS fallback failed: %s', e)
            return False

    async def speak_text(self, text: str) -> bool:
        self._reset_stop()
        self.last_first_audio_ms = 0.0
        self.last_tts_route = 'edge'
        sentences = split_sentences(text)
        if not sentences:
            return False
        self._speaking = True
        started = time.perf_counter()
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
                played = False
                if mp3 and not self._stop_event.is_set():
                    try:
                        samples, sr = self._decode_mp3(mp3)
                        samples = self._apply_ultron_fx(samples, sr)
                        if self.last_first_audio_ms == 0.0:
                            self.last_first_audio_ms = (time.perf_counter() - started) * 1000
                        await asyncio.to_thread(self._play_samples, samples, sr, self.voice_volume)
                        played = True
                        self.last_tts_route = 'edge'
                    except Exception as e:
                        logger.warning('TTS playback failed: %s', e)
                if not played and not self._stop_event.is_set():
                    # Offline fallback for this sentence
                    self.last_tts_route = 'local_fallback'
                    if self.last_first_audio_ms == 0.0:
                        self.last_first_audio_ms = (time.perf_counter() - started) * 1000
                    await asyncio.to_thread(self._speak_local_fallback, sentence)
                if next_task is None:
                    break
            return not self._stop_event.is_set()
        finally:
            self._speaking = False

    async def speak_sentence_stream(self, sentence_queue: 'asyncio.Queue') -> bool:
        """Speak sentences as they arrive from a queue (sentinel None ends stream)."""
        self._reset_stop()
        self.last_first_audio_ms = 0.0
        self.last_tts_route = 'edge'
        self._speaking = True
        started = time.perf_counter()
        synth_q: asyncio.Queue = asyncio.Queue()

        async def producer():
            try:
                while True:
                    sentence = await sentence_queue.get()
                    if sentence is None:
                        break
                    if self._stop_event.is_set():
                        break
                    task = asyncio.create_task(self._synthesize_mp3(sentence))
                    await synth_q.put((sentence, task))
            except asyncio.CancelledError:
                pass
            finally:
                await synth_q.put(None)

        prod_task = asyncio.create_task(producer())
        try:
            while True:
                item = await synth_q.get()
                if item is None:
                    break
                sentence, task = item
                if self._stop_event.is_set():
                    task.cancel()
                    break
                try:
                    mp3 = await task
                except Exception as e:
                    logger.warning('TTS synthesis failed: %s', e)
                    mp3 = b''
                if self._stop_event.is_set():
                    break
                played = False
                if mp3:
                    try:
                        samples, sr = self._decode_mp3(mp3)
                        samples = self._apply_ultron_fx(samples, sr)
                        if self.last_first_audio_ms == 0.0:
                            self.last_first_audio_ms = (time.perf_counter() - started) * 1000
                        await asyncio.to_thread(self._play_samples, samples, sr, self.voice_volume)
                        played = True
                        self.last_tts_route = 'edge'
                    except Exception as e:
                        logger.warning('TTS playback failed: %s', e)
                if not played and not self._stop_event.is_set():
                    self.last_tts_route = 'local_fallback'
                    if self.last_first_audio_ms == 0.0:
                        self.last_first_audio_ms = (time.perf_counter() - started) * 1000
                    await asyncio.to_thread(self._speak_local_fallback, sentence)
            return not self._stop_event.is_set()
        finally:
            if not prod_task.done():
                prod_task.cancel()
                try:
                    await prod_task
                except Exception:
                    pass
            try:
                while True:
                    item = synth_q.get_nowait()
                    if item is None:
                        continue
                    _sentence, task = item
                    if not task.done():
                        task.cancel()
            except asyncio.QueueEmpty:
                pass
            self._speaking = False
