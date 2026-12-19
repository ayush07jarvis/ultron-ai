from __future__ import annotations

import numpy as np

from voice.voiceprint import VoiceprintEngine, cosine_similarity, average_embeddings, mfcc_fallback_embedding


def _tone(freq=220.0, sr=16000, dur=1.2, noise=0.01, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(sr * dur)) / sr
    x = 0.6 * np.sin(2 * np.pi * freq * t) + 0.15 * np.sin(2 * np.pi * 2 * freq * t) + noise * rng.standard_normal(len(t))
    return x.astype(np.float32)


def test_cosine_similarity_scoring():
    a = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    b = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    c = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    assert cosine_similarity(a, b) > 0.99
    assert cosine_similarity(a, c) < 0.01
    assert cosine_similarity(a, -a) < -0.99


def test_threshold_rejection_and_match(tmp_path):
    sr = 16000
    enroll_audio = _tone(freq=220.0, sr=sr, seed=1)
    same_audio = _tone(freq=220.0, sr=sr, seed=2)   # same profile, different noise
    diff_audio = 0.7 * _tone(freq=440.0, sr=sr, seed=3) + 0.3 * _tone(freq=660.0, sr=sr, seed=4)

    # Build enrollment embedding
    base = VoiceprintEngine(mode='confirm_only', threshold=0.0, path=tmp_path / 'vp.npy')
    emb = base.extract_embedding(enroll_audio, sr=sr)
    assert emb is not None
    base.save_embedding(emb)
    assert base.enrolled is True

    same_score = cosine_similarity(emb, base.extract_embedding(same_audio, sr=sr))
    diff_score = cosine_similarity(emb, base.extract_embedding(diff_audio, sr=sr))
    assert same_score > diff_score

    # Pick a midpoint threshold so this test is deterministic across fallback encoders.
    threshold = (same_score + diff_score) / 2
    engine = VoiceprintEngine(mode='confirm_only', threshold=threshold, path=tmp_path / 'vp.npy')
    engine._embedding = emb

    ok = engine.verify_audio(same_audio, sr=sr)
    bad = engine.verify_audio(diff_audio, sr=sr)
    assert ok.matched is True
    assert bad.matched is False
    assert ok.score > threshold >= bad.score


def test_confirm_only_gating_logic(tmp_path):
    """confirm_only should enforce match only when enrolled+mode requires it."""
    sr = 16000
    enroll_audio = _tone(freq=220.0, sr=sr, seed=10)
    diff_audio = 0.7 * _tone(freq=520.0, sr=sr, seed=11) + 0.3 * _tone(freq=780.0, sr=sr, seed=12)

    engine = VoiceprintEngine(mode='confirm_only', threshold=0.99, path=tmp_path / 'vp.npy')
    emb = engine.extract_embedding(enroll_audio, sr=sr)
    engine.save_embedding(emb)

    rejected = engine.verify_audio(diff_audio, sr=sr)
    assert engine.effective_mode() == 'confirm_only'
    assert rejected.matched is False

    # off mode bypasses
    engine_off = VoiceprintEngine(mode='off', threshold=0.99, path=tmp_path / 'vp.npy')
    engine_off._embedding = engine._embedding
    res = engine_off.verify_audio(diff_audio, sr=sr)
    assert res.matched is True
    assert res.reason == 'voiceprint_off'


def test_graceful_fallback_when_unenrolled(tmp_path):
    engine = VoiceprintEngine(mode='confirm_only', threshold=0.78, path=tmp_path / 'missing.npy')
    assert engine.enrolled is False
    # no enrolled voiceprint => should not crash and should degrade gracefully
    res = engine.verify_audio(_tone(), sr=16000)
    assert res.enrolled is False
    assert res.matched is True
    assert res.reason in {'not_enrolled', 'voiceprint_off'}
    assert engine.effective_mode() == 'off'
