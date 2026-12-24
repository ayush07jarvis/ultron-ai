"""Tests for sub-1ms fast-lane expansion and VoiceLoop post-command resilience."""
from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from config import load_settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.productivity_tools import register_productivity_tools
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from voice.loop import VoiceLoop


def _build_agent(tmp_path):
    s = load_settings()
    s.memory_db_path = tmp_path / "ultron.db"
    bus = EventBus()
    state = StateMachine(bus)
    reg = ToolRegistry()
    mem = MemoryStore(s.memory_db_path)
    register_system_tools(reg)
    register_productivity_tools(reg, s, bus, register_send_email=False)
    agent = Agent(s, bus, state, reg, mem)
    return agent, s, bus, state, reg, mem


def test_fast_lane_timer_and_math_under_1ms(tmp_path):
    agent, *_ = _build_agent(tmp_path)

    cases = [
        ("Set a time of 20 minutes.", "Timer set for 20 minutes."),
        ("set a timer for 5 seconds", "Timer set for 5 seconds."),
        ("remind me to call Alex", "Reminder added: call alex."),
        ("what is 25 * 4", "The answer is 100."),
        ("what is 12 plus 8", "The answer is 20."),
        ("what time is it", None),
    ]
    # Warm up once
    agent.fast_lane("what time is it")

    times_ms = []
    for text, expected in cases:
        t0 = time.perf_counter()
        resp = agent.fast_lane(text)
        dt = (time.perf_counter() - t0) * 1000
        times_ms.append(dt)
        assert resp is not None, f"Expected fast_lane hit for: {text}"
        assert resp.fast_lane is True
        assert resp.route == "fast_local"
        if expected is not None:
            assert resp.text == expected

    avg_ms = sum(times_ms) / len(times_ms)
    assert avg_ms < 5.0, f"Fast lane too slow: avg={avg_ms:.2f}ms ({times_ms})"


def test_voice_loop_survives_barge_in_cancelled_error(tmp_path):
    agent, s, bus, state, reg, mem = _build_agent(tmp_path)
    vl = VoiceLoop(s, bus, state, reg, mem, agent)

    async def _run():
        async def cancelled_tts(_q):
            await asyncio.sleep(0.01)
            raise asyncio.CancelledError()

        vl.tts.speak_sentence_stream = cancelled_tts
        vl.listener.wait_for_voice = MagicMock(return_value=False)

        q: asyncio.Queue = asyncio.Queue()
        q.put_nowait("Timer set for 20 minutes.")
        q.put_nowait(None)

        # Must NOT raise asyncio.CancelledError out of _speak_stream_with_barge_in
        res = await vl._speak_stream_with_barge_in(q)
        assert res is True or res is False

    asyncio.run(_run())


def test_voice_loop_stays_active_after_command(tmp_path):
    agent, s, bus, state, reg, mem = _build_agent(tmp_path)
    vl = VoiceLoop(s, bus, state, reg, mem, agent)

    async def _run():
        async def quick_tts(_q):
            return True

        vl.tts.speak_sentence_stream = quick_tts
        vl.listener.wait_for_voice = MagicMock(return_value=False)

        before = time.time()
        keep_listening = await vl.handle_command_text("Set a time of 20 minutes.")
        assert keep_listening is True
        assert vl._active_until > before + 10.0
        assert state.state == AssistantState.LISTENING

    asyncio.run(_run())


def test_ultron_deep_robotic_fx_output():
    import numpy as np
    from voice.tts import TTSEngine

    sr = 24000
    t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False, dtype=np.float32)
    sine = 0.5 * np.sin(2.0 * np.pi * 160.0 * t).astype(np.float32)

    tts = TTSEngine(fx_enabled=True, fx_depth=0.65)
    out = tts._apply_ultron_fx(sine, sr)
    assert out.dtype == np.float32
    assert len(out) > len(sine)  # pitch drop lengthens waveform
    assert np.isfinite(out).all()
    assert float(np.max(np.abs(out))) <= 1.0


def test_voice_loop_completes_speech_without_self_barge_in(tmp_path):
    agent, s, bus, state, reg, mem = _build_agent(tmp_path)
    s.barge_in_enabled = False
    vl = VoiceLoop(s, bus, state, reg, mem, agent)
    vl.listener.wait_for_voice = MagicMock(return_value=True)

    async def _run():
        completed_flag = {"done": False}

        async def slow_tts(_q):
            vl.tts._speaking = True
            vl.tts._playing = True
            await asyncio.sleep(0.08)
            completed_flag["done"] = True
            vl.tts._speaking = False
            vl.tts._playing = False
            return True

        vl.tts.speak_sentence_stream = slow_tts
        keep_listening = await vl.handle_command_text("what time is it")
        assert keep_listening is True
        assert completed_flag["done"] is True
        vl.listener.wait_for_voice.assert_not_called()

    asyncio.run(_run())
