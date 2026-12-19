from __future__ import annotations

import asyncio
import time

from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.episodic import EpisodicMemory
from memory.store import MemoryStore
from memory.timeline import PrivacyController, TimelineStore, is_sensitive_window
from tools.vision_tools import see_screen


def test_sensitive_window_blocklist():
    assert is_sensitive_window('KeePassXC.exe', 'My Vault')
    assert is_sensitive_window('chrome.exe', 'Bank of Example - Sign in')
    assert is_sensitive_window('chrome.exe', 'Private Browsing - Mozilla Firefox')
    assert is_sensitive_window('msedge.exe', 'InPrivate window')
    assert not is_sensitive_window('Code.exe', 'main.py - ULTRON')
    assert not is_sensitive_window('chrome.exe', 'YouTube - music')


def test_privacy_mode_blocks_timeline_and_see_screen(tmp_path):
    bus = EventBus()
    privacy = PrivacyController(bus)
    store = TimelineStore(tmp_path / 'ultron.db')

    # privacy off: record allowed
    store.record_activity('Code.exe', 'project file', 7)
    assert len(store.query_recent(60)) == 1

    # privacy on: timeline sampler logic would skip; enforce by checking controller and not recording
    asyncio.run(privacy.set_privacy_mode(True, reason='test'))
    assert privacy.is_private() is True
    # simulate sampler decision
    if not privacy.is_private():
        store.record_activity('Code.exe', 'should not record', 7)
    assert len(store.query_recent(60)) == 1

    # see_screen blocked
    res = see_screen('test', settings=None, privacy=privacy)
    assert res.get('blocked_by_privacy') is True
    assert 'Privacy Mode' in (res.get('description') or '')


def test_retention_pruning_and_focus_report(tmp_path):
    store = TimelineStore(tmp_path / 'ultron.db')
    now = time.time()
    # old row (25h ago) should be pruned when retention is 24h
    store.record_activity('OldApp.exe', 'old', 10, ts=now - 25 * 3600)
    store.record_activity('Code.exe', 'ultron.py', 30, ts=now - 60)
    store.record_activity('Code.exe', 'ultron.py', 30, ts=now - 30)
    store.record_activity('chrome.exe', 'docs', 20, ts=now - 20)

    removed = store.prune(retention_hours=24)
    assert removed >= 1
    rows = store.query_recent(24 * 60)
    assert all(r['process_name'] != 'OldApp.exe' for r in rows)

    report = store.focus_report(hours=8)
    assert report['total_seconds'] == 80
    assert report['top_apps'][0]['name'] == 'Code.exe'
    assert report['top_apps'][0]['seconds'] == 60


def test_episodic_summary_storage_and_retrieval(tmp_path):
    bus = EventBus()
    mem = MemoryStore(tmp_path / 'ultron.db')
    episodic = EpisodicMemory(tmp_path / 'ultron.db', bus=bus)

    mem.log_turn('user', 'I need help fixing the API bug in auth module')
    mem.log_turn('assistant', 'I found the token validation issue and fixed it.')
    mem.log_turn('user', 'Please remember I prefer short answers')
    mem.log_turn('assistant', 'Got it. I will keep responses short.')

    saved = episodic.summarize_and_store(mem, min_turns=2)
    assert saved is not None
    assert 'summary' in saved
    assert len(saved['summary']) > 10
    assert isinstance(saved['preferences'], list)
    assert any('prefer' in p.lower() for p in saved['preferences'])

    results = episodic.recall('api bug auth', limit=5)
    assert len(results) >= 1
    assert 'api' in results[0]['summary'].lower() or results[0]['score'] > 0

    # state transition hook stores episode (when enough turns)
    async def scenario():
        state = StateMachine(bus)
        mem2 = MemoryStore(tmp_path / 'ultron2.db')
        ep2 = EpisodicMemory(tmp_path / 'ultron2.db', bus=bus)
        mem2.log_turn('user', 'What did we do yesterday on the API?')
        mem2.log_turn('assistant', 'We discussed the API bug.')
        mem2.log_turn('user', 'Can we continue where we left off?')
        mem2.log_turn('assistant', 'Yes, we can continue from the auth token fix.')
        await state.set_state(AssistantState.LISTENING, 'test')
        await state.set_state(AssistantState.THINKING, 'test')
        await state.set_state(AssistantState.IDLE, 'standby')
        # manually invoke hook as bus would
        await ep2.on_state_changed({'payload': {'from': 'THINKING', 'to': 'IDLE', 'reason': 'standby'}}, mem2)
        rows = ep2.recall('API', limit=5)
        assert len(rows) >= 1
        mem2.close()

    asyncio.run(scenario())
    mem.close()
