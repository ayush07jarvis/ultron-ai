import asyncio
from pathlib import Path

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from tools.memory_tools import register_memory_tools
from voice.tts import split_sentences
from voice.ducking import AudioDucker
from voice.wake_word import WakeWordDetector


def make_settings(tmp_path: Path) -> Settings:
    s = Settings(
        _env_file=None,
        llm_api_key='',
        workspace_dir=tmp_path / 'workspace',
        data_dir=tmp_path / 'data',
        memory_db_path=tmp_path / 'data' / 'ultron.db',
        trash_dir=tmp_path / '.ultron_trash',
        enable_voice=True,
    )
    s.ensure_dirs()
    return s


def test_config_has_voice_fields(tmp_path, monkeypatch):
    monkeypatch.delenv('VOICE_NAME', raising=False)
    s = make_settings(tmp_path)
    assert s.wake_word == 'ultron'
    assert s.voice_name == 'en-US-ChristopherNeural'
    assert s.ptt_hotkey == 'ctrl+shift+space'
    assert s.listen_window_seconds == 60
    assert 0 <= s.sfx_volume <= 1
    assert 0 <= s.voice_volume <= 1
    assert isinstance(s.fx_enabled, bool)


def test_sentence_splitting():
    assert split_sentences('Hello world. How are you? I am fine!') == ['Hello world.', 'How are you?', 'I am fine!']
    assert split_sentences('Single sentence') == ['Single sentence']
    assert split_sentences('') == []


def test_wake_word_detection():
    w = WakeWordDetector(wake_word='ultron', enabled=False)
    assert w.heard_wake_word('hey ultron what time is it')
    assert not w.heard_wake_word('hello there')
    assert w.extract_command_after_wake('ultron what time is it') == 'what time is it'
    assert w.extract_command_after_wake('hey ultron, open chrome') == 'open chrome'


def test_ducker_noop_safe():
    d = AudioDucker(duck_volume=0.15)
    # Should never raise even if unavailable
    d.duck()
    d.restore()


def test_voice_loop_import_and_construct(tmp_path, monkeypatch):
    monkeypatch.delenv('VOICE_NAME', raising=False)
    s = make_settings(tmp_path)
    bus = EventBus()
    sm = StateMachine(bus)
    mem = MemoryStore(s.memory_db_path)
    reg = ToolRegistry()
    register_system_tools(reg)
    register_memory_tools(reg, mem)
    agent = Agent(s, bus, sm, reg, mem)
    from voice.loop import VoiceLoop
    loop = VoiceLoop(settings=s, bus=bus, state=sm, registry=reg, memory=mem, agent=agent)
    assert loop.tts.voice == 'en-US-ChristopherNeural'
    assert loop.settings.listen_window_seconds == 60
    mem.close()


def test_audio_device_check_degrades_cleanly(tmp_path):
    s = make_settings(tmp_path)
    from voice.vad_stt import SpeechListener
    listener = SpeechListener(stt_model='small.en', mic_device='__nonexistent_device__')
    # should not crash
    try:
        available = listener.audio_devices_available()
        assert isinstance(available, bool)
    except Exception as e:
        raise AssertionError(f'audio device check should not crash: {e}')


def test_text_mode_still_works(tmp_path):
    # ensure core text path still works
    s = make_settings(tmp_path)
    bus = EventBus()
    sm = StateMachine(bus)
    mem = MemoryStore(s.memory_db_path)
    reg = ToolRegistry()
    register_system_tools(reg)
    register_memory_tools(reg, mem)
    agent = Agent(s, bus, sm, reg, mem)
    async def _run():
        r = await agent.handle_text('what time is it')
        assert r.fast_lane
        assert 'standing by' in (await agent.handle_text('standby')).text.lower()
    asyncio.run(_run())
    mem.close()
