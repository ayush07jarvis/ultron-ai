from __future__ import annotations

import logging
import queue
import time
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class TranscriptResult:
    text: str
    timed_out: bool = False
    audio: np.ndarray | None = None


class SpeechListener:
    def __init__(self, sample_rate: int = 16000, frame_ms: int = 30, vad_aggressiveness: int = 2, stt_model: str = 'small.en', mic_device: str = ''):
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.frame_samples = int(sample_rate * frame_ms / 1000)
        self.vad_aggressiveness = vad_aggressiveness
        self.stt_model_name = stt_model
        self.mic_device = mic_device
        self._vad = None
        self._whisper = None
        # Energy-VAD tuning (fallback when webrtcvad unavailable). Lower = more sensitive.
        self.energy_threshold = 0.006
        self._noise_floor = 0.003

    def _ensure_vad(self):
        if self._vad is None:
            try:
                import webrtcvad
                self._vad = webrtcvad.Vad(self.vad_aggressiveness)
            except Exception as e:
                logger.warning('webrtcvad unavailable (%s). Using energy-based VAD fallback.', e)
                self._vad = 'energy'
        return self._vad

    def _ensure_whisper(self):
        if self._whisper is None:
            from faster_whisper import WhisperModel
            logger.info('Loading Whisper model %s...', self.stt_model_name)
            self._whisper = WhisperModel(self.stt_model_name, device='cpu', compute_type='int8')
        return self._whisper

    def audio_devices_available(self) -> bool:
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            return any(d.get('max_input_channels', 0) > 0 for d in devices)
        except Exception as e:
            logger.warning('Audio device check failed: %s', e)
            return False

    def listen_for_speech(self, max_seconds: float = 8.0, silence_seconds: float = 0.8, min_speech_seconds: float = 0.2) -> TranscriptResult:
        try:
            import sounddevice as sd
        except Exception as e:
            logger.warning('sounddevice unavailable: %s', e)
            return TranscriptResult('', timed_out=True)

        try:
            vad = self._ensure_vad()
        except Exception as e:
            logger.warning('VAD unavailable: %s', e)
            return TranscriptResult('', timed_out=True)

        q: queue.Queue[np.ndarray] = queue.Queue()
        voiced: list[bytes] = []
        pre_roll: list[bytes] = []
        started = False
        last_voice = time.time()
        start = time.time()
        noise_samples: list[float] = []
        dynamic_threshold = float(self.energy_threshold)

        def callback(indata, frames, time_info, status):
            if status:
                pass
            q.put(bytes(indata))

        try:
            with sd.RawInputStream(samplerate=self.sample_rate, blocksize=self.frame_samples, dtype='int16', channels=1, callback=callback, device=self.mic_device or None):
                while True:
                    now = time.time()
                    if now - start > max_seconds:
                        break
                    try:
                        frame = q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    is_speech = False
                    frame_energy = None
                    try:
                        if vad == 'energy':
                            samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
                            frame_energy = float(np.sqrt(np.mean(samples*samples) + 1e-9))
                            if not started:
                                noise_samples.append(frame_energy)
                                if len(noise_samples) >= 10:
                                    noise_floor = float(np.median(noise_samples[-30:]))
                                    self._noise_floor = max(0.0015, noise_floor)
                                    dynamic_threshold = min(0.02, max(self.energy_threshold, self._noise_floor * 2.2))
                            is_speech = frame_energy > dynamic_threshold
                        else:
                            is_speech = vad.is_speech(frame, self.sample_rate)
                    except Exception:
                        is_speech = False
                    if is_speech:
                        if not started:
                            # include a little pre-roll for softer starts
                            voiced.extend(pre_roll[-6:])
                            pre_roll.clear()
                        voiced.append(frame)
                        started = True
                        last_voice = now
                    elif started:
                        voiced.append(frame)
                        if now - last_voice >= silence_seconds:
                            break
                    else:
                        pre_roll.append(frame)
                        if len(pre_roll) > 10:
                            pre_roll.pop(0)
                if not started:
                    return TranscriptResult('', timed_out=True)
                audio_bytes = b''.join(voiced)
                audio = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                if len(audio) < self.sample_rate * min_speech_seconds:
                    return TranscriptResult('', timed_out=True, audio=audio)
                return TranscriptResult(self._transcribe(audio), timed_out=False, audio=audio)
        except Exception as e:
            logger.warning('Microphone listen failed: %s', e)
            return TranscriptResult('', timed_out=True)

    def wait_for_voice(self, timeout_seconds: float = 1.0) -> bool:
        """Detect whether speech starts within timeout. Used for barge-in."""
        ok, _ = self.wait_for_voice_sample(timeout_seconds=timeout_seconds)
        return ok

    def wait_for_voice_sample(self, timeout_seconds: float = 1.0, max_capture_seconds: float = 1.2) -> tuple[bool, np.ndarray | None]:
        """Detect speech start and capture a short sample for verification."""
        try:
            import sounddevice as sd
            vad = self._ensure_vad()
        except Exception:
            return False, None
        q: queue.Queue[bytes] = queue.Queue()
        start = time.time()
        voiced: list[bytes] = []
        triggered = False
        last_voice = start
        def callback(indata, frames, time_info, status):
            q.put(bytes(indata))
        try:
            with sd.RawInputStream(samplerate=self.sample_rate, blocksize=self.frame_samples, dtype='int16', channels=1, callback=callback, device=self.mic_device or None):
                while time.time() - start < timeout_seconds:
                    try:
                        frame = q.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    is_speech = False
                    try:
                        if vad == 'energy':
                            samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
                            energy = float(np.sqrt(np.mean(samples*samples) + 1e-9))
                            threshold = min(0.02, max(self.energy_threshold, getattr(self, '_noise_floor', 0.003) * 2.0))
                            is_speech = energy > threshold
                        else:
                            is_speech = vad.is_speech(frame, self.sample_rate)
                    except Exception:
                        is_speech = False
                    if is_speech:
                        triggered = True
                        voiced.append(frame)
                        last_voice = time.time()
                        # capture a short sample for speaker verification
                        cap_start = time.time()
                        while time.time() - cap_start < max_capture_seconds:
                            try:
                                f2 = q.get(timeout=0.1)
                            except queue.Empty:
                                continue
                            voiced.append(f2)
                            try:
                                if vad == 'energy':
                                    s2 = np.frombuffer(f2, dtype=np.int16).astype(np.float32) / 32768.0
                                    e2 = float(np.sqrt(np.mean(s2*s2) + 1e-9))
                                    threshold = min(0.02, max(self.energy_threshold, getattr(self, '_noise_floor', 0.003) * 2.0))
                                    if e2 > threshold:
                                        last_voice = time.time()
                                elif vad.is_speech(f2, self.sample_rate):
                                    last_voice = time.time()
                            except Exception:
                                pass
                            if time.time() - last_voice >= 0.25:
                                break
                        audio = np.frombuffer(b''.join(voiced), dtype=np.int16).astype(np.float32) / 32768.0
                        return True, audio
        except Exception:
            return False, None
        return False, None

    def _transcribe(self, audio: np.ndarray) -> str:
        try:
            model = self._ensure_whisper()
            # We already perform VAD/segmentation; whisper's vad_filter can drop quiet speech.
            prompt = (
                "Ultron assistant. Hey Ultron. Open notepad. Open calculator. What is the time. "
                "What is today's date. Focus report. Privacy mode. Resume tracking. Standby. "
                "Open browser. Search for. Play music. System stats. Screenshot. Battery status."
            )
            segments, _ = model.transcribe(
                audio,
                beam_size=3,
                best_of=1,
                language='en',
                vad_filter=False,
                condition_on_previous_text=False,
                initial_prompt=prompt,
                temperature=0.0,
            )
            text = ' '.join(seg.text.strip() for seg in segments).strip()
            # light cleanup for common hallucinations/noise
            cleaned = text.strip(' .,!?:;-"\'')
            if cleaned.lower() in {'you', 'thank you', 'thanks', 'uh', 'um', 'hmm', 'mm', 'ah', 'ahh'}:
                # keep very short noise-like outputs from becoming commands, but don't hide real "you"? rare
                if len(cleaned.split()) <= 2:
                    return ''
            return text
        except Exception as e:
            logger.warning('STT failed: %s', e)
            return ''
