from __future__ import annotations

import asyncio
import types

from fastapi.testclient import TestClient

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate
from core.state import StateMachine
from memory.store import MemoryStore
from memory.telemetry import TelemetryStore
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
import ui.server as server


class FakeResp:
    def __init__(self, content='ok', tool_calls=None):
        self.choices = [types.SimpleNamespace(message=types.SimpleNamespace(content=content, tool_calls=tool_calls))]


class FakeChatCompletions:
    def __init__(self, responder):
        self._responder = responder
    def create(self, **kwargs):
        return self._responder(**kwargs)


class FakeClient:
    def __init__(self, responder):
        self.chat = types.SimpleNamespace(completions=FakeChatCompletions(responder))


def make_agent(tmp_path, cloud_responder=None, ollama_responder=None):
    settings = Settings(
        llm_api_key='test-key',
        llm_model='gpt-test',
        memory_db_path=tmp_path / 'ultron.db',
        data_dir=tmp_path,
        workspace_dir=tmp_path / 'workspace',
        trash_dir=tmp_path / '.trash',
    )
    settings.ensure_dirs()
    bus = EventBus()
    state = StateMachine(bus)
    safety = SafetyGate(bus)
    memory = MemoryStore(settings.memory_db_path)
    registry = ToolRegistry()
    register_system_tools(registry)
    agent = Agent(settings=settings, bus=bus, state=state, registry=registry, memory=memory, safety=safety)
    # avoid real network checks
    agent.connectivity.check_sync = lambda: False
    async def fake_check():
        ok = agent.connectivity.check_sync()
        if ok:
            await agent.connectivity.mark_online('healthcheck')
        else:
            await agent.connectivity.mark_offline('healthcheck')
        return ok
    agent.connectivity.check = fake_check

    if cloud_responder is not None:
        agent._ensure_client = lambda: FakeClient(cloud_responder)
    if ollama_responder is not None:
        agent._ensure_ollama_client = lambda: FakeClient(ollama_responder)
    return agent, bus, memory


def test_cloud_to_offline_failover_and_telemetry(tmp_path):
    def cloud_fail(**kwargs):
        raise RuntimeError('network down')

    def ollama_ok(**kwargs):
        return FakeResp(content='local ok')

    agent, bus, memory = make_agent(tmp_path, cloud_responder=cloud_fail, ollama_responder=ollama_ok)

    resp = asyncio.run(agent.handle_text('hello there'))

    assert resp.route == 'offline_ollama'
    assert 'local ok' in resp.text.lower()
    assert agent.connectivity.mode == 'OFFLINE CORE'

    rows = agent.telemetry.recent(limit=5)
    assert len(rows) >= 1
    last = rows[0]
    assert last['route'] == 'offline_ollama'
    assert last['total_ms'] >= 0
    assert 'cloud_error' in (last.get('meta') or {})
    memory.close()


def test_auto_recovery_to_cloud(tmp_path):
    state = {'cloud_fail': True}

    def cloud(**kwargs):
        if state['cloud_fail']:
            raise RuntimeError('temporary outage')
        return FakeResp(content='cloud ok')

    def ollama_ok(**kwargs):
        return FakeResp(content='local ok')

    agent, bus, memory = make_agent(tmp_path, cloud_responder=cloud, ollama_responder=ollama_ok)

    r1 = asyncio.run(agent.handle_text('first'))
    assert r1.route == 'offline_ollama'
    assert agent.connectivity.mode == 'OFFLINE CORE'

    # recover
    state['cloud_fail'] = False
    agent.connectivity.check_sync = lambda: True
    r2 = asyncio.run(agent.handle_text('second'))
    assert r2.route == 'cloud'
    assert agent.connectivity.mode == 'ONLINE'

    rows = agent.telemetry.recent(limit=10)
    routes = [r['route'] for r in rows]
    assert 'offline_ollama' in routes
    assert 'cloud' in routes
    memory.close()


def test_telemetry_api_endpoint(tmp_path, monkeypatch):
    # point server runtime to temp DB-backed telemetry
    rt = server.runtime
    old_telemetry = rt.agent.telemetry
    old_conn = rt.agent.connectivity
    temp_tel = TelemetryStore(tmp_path / 'telemetry_api.db')
    temp_tel.record_turn(user_text='hi', route='fast_local', stt_ms=1, llm_ttft_ms=0, tool_exec_ms=2, tts_first_audio_ms=3, total_ms=6, tool_ok=True, tool_errors=0, meta={'x':1})
    rt.agent.telemetry = temp_tel
    try:
        with TestClient(server.app) as client:
            r = client.get('/api/telemetry?limit=20')
            assert r.status_code == 200
            data = r.json()
            assert data['ok'] is True
            assert isinstance(data['turns'], list)
            assert len(data['turns']) >= 1
            turn = data['turns'][0]
            for key in ('route','stt_ms','llm_ttft_ms','tool_exec_ms','tts_first_audio_ms','total_ms','tool_ok','tool_errors'):
                assert key in turn
            assert data['summary']['count'] >= 1
    finally:
        rt.agent.telemetry = old_telemetry
        rt.agent.connectivity = old_conn
        temp_tel.close()
