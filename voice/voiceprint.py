from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class VoiceprintResult:
    matched: bool
    score: float
    enrolled: bool
    mode: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched": self.matched,
            "score": round(float(self.score), 4),
            "enrolled": self.enrolled,
            "mode": self.mode,
            "reason": self.reason,
        }


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    b = np.asarray(b, dtype=np.float32).reshape(-1)
    if a.size == 0 or b.size == 0:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10 ** (mel / 2595.0) - 1.0)


def _mel_filterbank(sr: int, n_fft: int, n_mels: int = 26) -> np.ndarray:
    n_freqs = n_fft // 2 + 1
    low = _hz_to_mel(80.0)
    high = _hz_to_mel(sr / 2)
    mels = np.linspace(low, high, n_mels + 2)
    hz = _mel_to_hz(mels)
    bins = np.floor((n_fft + 1) * hz / sr).astype(int)
    fb = np.zeros((n_mels, n_freqs), dtype=np.float32)
    for i in range(n_mels):
        l, c, r = bins[i], bins[i + 1], bins[i + 2]
        if c <= l:
            c = l + 1
        if r <= c:
            r = c + 1
        for j in range(l, min(c, n_freqs)):
            fb[i, j] = (j - l) / max(1, c - l)
        for j in range(c, min(r, n_freqs)):
            fb[i, j] = (r - j) / max(1, r - c)
    return fb


def mfcc_fallback_embedding(audio: np.ndarray, sr: int = 16000) -> np.ndarray | None:
    """Lightweight MFCC-like embedding using numpy only."""
    if audio is None:
        return None
    x = np.asarray(audio, dtype=np.float32).reshape(-1)
    if x.size < sr * 0.25:
        return None
    peak = float(np.max(np.abs(x)) + 1e-9)
    x = x / peak
    # pre-emphasis
    if x.size < 2:
        return None
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])
    frame_len = int(sr * 0.025)
    hop = int(sr * 0.010)
    n_fft = 512
    if x.size < frame_len:
        return None
    n_frames = 1 + (x.size - frame_len) // hop
    if n_frames < 5:
        return None
    idx = np.arange(frame_len)[None, :] + np.arange(n_frames)[:, None] * hop
    frames = x[idx]
    window = np.hamming(frame_len).astype(np.float32)
    frames = frames * window
    spec = np.fft.rfft(frames, n=n_fft)
    power = (np.abs(spec) ** 2) / n_fft
    fb = _mel_filterbank(sr, n_fft, n_mels=26)
    mel = np.dot(power, fb.T) + 1e-9
    logmel = np.log(mel)
    # simple DCT-II for first 13 coeffs
    n_mels = logmel.shape[1]
    n_ceps = 13
    k = np.arange(n_ceps)[:, None]
    n = np.arange(n_mels)[None, :]
    dct = np.cos(np.pi * k * (2 * n + 1) / (2 * n_mels))
    mfcc = np.dot(logmel, dct.T)  # (frames, 13)
    # delta
    if mfcc.shape[0] >= 3:
        delta = np.zeros_like(mfcc)
        delta[1:-1] = (mfcc[2:] - mfcc[:-2]) / 2.0
        delta[0] = mfcc[1] - mfcc[0]
        delta[-1] = mfcc[-1] - mfcc[-2]
    else:
        delta = np.zeros_like(mfcc)
    feat = np.concatenate([mfcc, delta], axis=1)
    emb = np.concatenate([feat.mean(axis=0), feat.std(axis=0)]).astype(np.float32)
    norm = float(np.linalg.norm(emb) + 1e-9)
    return emb / norm


class VoiceprintEngine:
    def __init__(self, mode: str = "auto", threshold: float = 0.78, path: str | Path = "data/voiceprint.npy"):
        self.configured_mode = (mode or "auto").strip().lower()
        self.threshold = float(threshold)
        self.path = Path(path)
        self._embedding: np.ndarray | None = None
        self._encoder = None
        self._encoder_kind = "mfcc"
        self._load()

    @property
    def enrolled(self) -> bool:
        return self._embedding is not None

    def effective_mode(self) -> str:
        mode = self.configured_mode
        if mode in {"off", "confirm_only", "strict"}:
            # explicit mode; but if not enrolled we gracefully degrade to off
            if mode != "off" and not self.enrolled:
                return "off"
            return mode
        # auto/default
        return "confirm_only" if self.enrolled else "off"

    def _load(self) -> None:
        try:
            if self.path.exists():
                emb = np.load(self.path)
                emb = np.asarray(emb, dtype=np.float32).reshape(-1)
                if emb.size > 0:
                    norm = float(np.linalg.norm(emb) + 1e-9)
                    self._embedding = emb / norm
                    logger.info("Voiceprint loaded (%s dims) from %s", self._embedding.size, self.path)
        except Exception as e:
            logger.warning("Voiceprint load failed (disabled): %s", e)
            self._embedding = None

    def save_embedding(self, embedding: np.ndarray) -> None:
        emb = np.asarray(embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(emb) + 1e-9)
        emb = emb / norm
        self.path.parent.mkdir(parents=True, exist_ok=True)
        np.save(self.path, emb)
        self._embedding = emb

    def _try_load_encoder(self):
        if self._encoder is not None:
            return self._encoder
        try:
            from resemblyzer import VoiceEncoder  # type: ignore
            self._encoder = VoiceEncoder()
            self._encoder_kind = "resemblyzer"
            logger.info("Voiceprint encoder: resemblyzer")
            return self._encoder
        except Exception:
            self._encoder = False
            self._encoder_kind = "mfcc"
            return None

    def extract_embedding(self, audio: np.ndarray, sr: int = 16000) -> np.ndarray | None:
        if audio is None:
            return None
        x = np.asarray(audio, dtype=np.float32).reshape(-1)
        if x.size < sr * 0.25:
            return None
        enc = self._try_load_encoder()
        if enc:
            try:
                emb = np.asarray(enc.embed_utterance(x), dtype=np.float32).reshape(-1)
                norm = float(np.linalg.norm(emb) + 1e-9)
                return emb / norm
            except Exception as e:
                logger.warning("Resemblyzer embed failed, falling back to MFCC: %s", e)
        return mfcc_fallback_embedding(x, sr=sr)

    def verify_audio(self, audio: np.ndarray | None, sr: int = 16000) -> VoiceprintResult:
        mode = self.effective_mode()
        if mode == "off":
            return VoiceprintResult(matched=True, score=1.0, enrolled=self.enrolled, mode=mode, reason="voiceprint_off")
        if not self.enrolled:
            return VoiceprintResult(matched=True, score=0.0, enrolled=False, mode=mode, reason="not_enrolled")
        if audio is None:
            return VoiceprintResult(matched=False, score=0.0, enrolled=True, mode=mode, reason="no_audio")
        emb = self.extract_embedding(audio, sr=sr)
        if emb is None:
            return VoiceprintResult(matched=False, score=0.0, enrolled=True, mode=mode, reason="embedding_failed")
        score = cosine_similarity(emb, self._embedding)  # type: ignore[arg-type]
        matched = score >= self.threshold
        return VoiceprintResult(matched=matched, score=score, enrolled=True, mode=mode, reason="ok" if matched else "below_threshold")

    def status_payload(self, last_result: VoiceprintResult | None = None) -> dict[str, Any]:
        mode = self.effective_mode()
        if not self.enrolled:
            state = "OFF"
        elif mode == "off":
            state = "ENROLLED"
        elif last_result is None:
            state = "ENROLLED"
        elif last_result.matched:
            state = "MATCHED"
        else:
            state = "REJECTED"
        payload = {
            "state": state,
            "enrolled": self.enrolled,
            "mode": mode,
            "threshold": self.threshold,
            "encoder": self._encoder_kind,
        }
        if last_result is not None:
            payload.update({"score": round(float(last_result.score), 4), "matched": last_result.matched, "reason": last_result.reason})
        return payload


def average_embeddings(embeddings: list[np.ndarray]) -> np.ndarray:
    if not embeddings:
        raise ValueError("No embeddings to average")
    arr = np.stack([np.asarray(e, dtype=np.float32).reshape(-1) for e in embeddings], axis=0)
    mean = arr.mean(axis=0)
    norm = float(np.linalg.norm(mean) + 1e-9)
    return (mean / norm).astype(np.float32)
