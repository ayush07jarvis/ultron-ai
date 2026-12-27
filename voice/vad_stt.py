from __future__ import annotations

import logging
import os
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
        self._noise_floor = 0.002
        self.last_listen_wait_ms = 0.0
        self.last_capture_ms = 0.0
        self.last_transcribe_ms = 0.0

    def _resolve_input_device(self):
        dev = (getattr(self, 'mic_device', '') or '').strip()
        if not dev or dev.lower() in {'auto', 'default', 'system', 'system default'}:
            return None
        try:
            return int(dev)
        except Exception:
            return dev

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
            threads = max(2, min(8, (os.cpu_count() or 4)))
            try:
                self._whisper = WhisperModel(self.stt_model_name, device='cpu', compute_type='int8', cpu_threads=threads, num_workers=1)
            except TypeError:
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

    def listen_for_speech(self, max_seconds: float = 8.0, silence_seconds: float = 0.8, min_speech_seconds: float = 0.20) -> TranscriptResult:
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
        speech_started_at = None
        noise_samples: list[float] = []
        dynamic_threshold = float(self.energy_threshold)
        voiced_run = 0
        self.last_listen_wait_ms = 0.0
        self.last_capture_ms = 0.0
        self.last_transcribe_ms = 0.0

        def callback(indata, frames, time_info, status):
            if status:
                pass
            q.put(bytes(indata))

        try:
            with sd.RawInputStream(samplerate=self.sample_rate, blocksize=self.frame_samples, dtype='int16', channels=1, callback=callback, device=self._resolve_input_device()):
                while True:
                    now = time.time()
                    if now - start > max_seconds:
                        break
                    try:
                        frame = q.get(timeout=0.05)
                    except queue.Empty:
                        if started and (time.time() - last_voice >= silence_seconds):
                            break
                        continue
                    is_speech = False
                    frame_energy = None
                    try:
                        if vad == 'energy':
                            samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
                            frame_energy = float(np.sqrt(np.mean(samples*samples) + 1e-9))
                            if not started:
                                noise_samples.append(frame_energy)
                                if len(noise_samples) >= 8:
                                    noise_floor = float(np.median(noise_samples[-30:]))
                                    self._noise_floor = max(0.001, noise_floor)
                                    # more sensitive: closer to noise floor, but still above it
                                    dynamic_threshold = min(0.02, max(self.energy_threshold, self._noise_floor * 1.8))
                            is_speech = frame_energy > dynamic_threshold
                        else:
                            is_speech = vad.is_speech(frame, self.sample_rate)
                    except Exception:
                        is_speech = False
                    if is_speech:
                        voiced_run += 1
                        if not started:
                            speech_started_at = now
                            self.last_listen_wait_ms = max(0.0, (now - start) * 1000)
                            # include a little pre-roll for softer starts
                            voiced.extend(pre_roll[-8:])
                            pre_roll.clear()
                        voiced.append(frame)
                        started = True
                        last_voice = now
                    elif started:
                        voiced_run = 0
                        voiced.append(frame)
                        if now - last_voice >= silence_seconds:
                            break
                    else:
                        voiced_run = 0
                        pre_roll.append(frame)
                        if len(pre_roll) > 10:
                            pre_roll.pop(0)
                if not started:
                    self.last_listen_wait_ms = max(0.0, (time.time() - start) * 1000)
                    return TranscriptResult('', timed_out=True)
                capture_end = time.time()
                if speech_started_at is not None:
                    self.last_capture_ms = max(0.0, (capture_end - speech_started_at) * 1000)
                audio_bytes = b''.join(voiced)
                audio = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                if len(audio) < self.sample_rate * min_speech_seconds:
                    return TranscriptResult('', timed_out=True, audio=audio)
                t_stt = time.perf_counter()
                text = self._transcribe(audio)
                self.last_transcribe_ms = max(0.0, (time.perf_counter() - t_stt) * 1000)
                return TranscriptResult(text, timed_out=False, audio=audio)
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
            with sd.RawInputStream(samplerate=self.sample_rate, blocksize=self.frame_samples, dtype='int16', channels=1, callback=callback, device=self._resolve_input_device()):
                consec = 0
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
                            # Strict barge-in threshold so speaker echo does not interrupt TTS
                            threshold = max(0.06, getattr(self, '_noise_floor', 0.002) * 4.5)
                            is_speech = energy > threshold
                        else:
                            # Even with webrtcvad, require high energy so speaker playback doesn't self-barge
                            samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
                            energy = float(np.sqrt(np.mean(samples*samples) + 1e-9))
                            is_speech = (energy > 0.045) and vad.is_speech(frame, self.sample_rate)
                    except Exception:
                        is_speech = False
                    if is_speech:
                        consec += 1
                    else:
                        consec = 0
                    if consec >= 4:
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
                                    threshold = min(0.015, max(self.energy_threshold, getattr(self, '_noise_floor', 0.002) * 1.6))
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

    def _is_hallucination(self, text: str, segments=None) -> bool:
        cleaned = (text or '').strip().lower().strip(' .,!?:;"\'-')
        if not cleaned:
            return True
        # Common Whisper silence/noise hallucinations seen in the wild
        hallucinations = {
            'you', 'thank you', 'thanks', 'thanks for watching', 'thank you for watching',
            'uh', 'um', 'hmm', 'mm', 'ah', 'ahh', 'oh',
            'silence', 'no sound', 'no audio', 'sound', 'sound effect', 'sound of wind',
            'music', 'background music', 'wind', 'noise',
            'search for', 'search', 'mode', 'all right', 'i am sorry', "i'm sorry", 'sorry',
            'whoa', 'okay', 'ok',
            "what is today's date", 'what is todays date',
        }
        if cleaned in hallucinations:
            return True
        # Repeated short phrase hallucination (e.g. "What is today's date. ..." repeated)
        words = cleaned.split()
        if len(words) >= 6:
            uniq = set(words)
            if len(uniq) <= 4:
                return True
        # Segment-level no-speech confidence when available
        if segments:
            try:
                probs = [float(getattr(s, 'no_speech_prob', 0.0) or 0.0) for s in segments]
                if probs and (sum(probs) / len(probs)) > 0.6:
                    return True
                avg_lp = [float(getattr(s, 'avg_logprob', 0.0) or 0.0) for s in segments]
                if avg_lp and (sum(avg_lp) / len(avg_lp)) < -1.2 and max(probs or [0]) > 0.35:
                    return True
            except Exception:
                pass
        return False

    def _transcribe(self, audio: np.ndarray) -> str:
        try:
            model = self._ensure_whisper()
            # Use whisper VAD filter when our own VAD is only energy-based (reduces silence hallucinations).
            use_vad_filter = (self._vad == 'energy')
            prompt = (
                "Ultron assistant. Hey Ultron. Open Discord. Join General VC. Leave VC. Disconnect. "
                "Mute me on Discord. Deafen. Open Valorant. Open Downloads. Open Spotify. "
                "What is the time. System stats. Set a timer for 20 minutes. Standby."
            )
            segments_iter, _ = model.transcribe(
                audio,
                beam_size=1,
                best_of=1,
                language='en',
                vad_filter=use_vad_filter,
                condition_on_previous_text=False,
                initial_prompt=prompt,
                temperature=0.0,
                without_timestamps=True,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
            )
            segments = list(segments_iter)
            text = ' '.join((seg.text or '').strip() for seg in segments).strip()
            if self._is_hallucination(text, segments):
                return ''
            return text
        except Exception as e:
            logger.warning('STT failed: %s', e)
            return ''
