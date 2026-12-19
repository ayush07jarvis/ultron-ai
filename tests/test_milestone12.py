from __future__ import annotations

import asyncio
import json
import time

from core.briefing import BriefingManager
from core.event_bus import EventBus
from core.safety import SafetyGate
from tools.protocols import ProtocolManager
from tools.registry import Tool, ToolRegistry
from tools.skill_forge import register_skill_forge_tools


def _make_registry():
    reg = ToolRegistry()
    reg.register.__self__
    # minimal tools
    from tools.registry import Tool
    reg.register(Tool(name='get_system_stats', description='stats', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=lambda: {'ok': True}, tier=1))
    reg.register(Tool(name='open_application', description='open', parameters={'type':'object','properties':{'name':{'type':'string'}},'required':['name'],'additionalProperties':False}, handler=lambda name='': {'ok': True, 'name': name}, tier=1))
    return reg


def test_protocol_validation_tier2_and_persistence(tmp_path):
    reg = _make_registry()
    pm = ProtocolManager(path=tmp_path / 'protocols.json', registry=reg)
    register_skill_forge_tools(reg, pm)

    # unknown tool rejected
    bad = pm.create_protocol('bad', [{'tool': 'nonexistent_tool', 'args': {}}], 'bad')
    assert bad.get('ok') is False
    assert 'Unknown tool' in bad.get('error', '')

    # valid create persists
    good_steps = [
        {'tool': 'open_application', 'args': {'name': 'obs'}},
        {'tool': 'get_system_stats', 'args': {}},
    ]
    ok = pm.create_protocol('streaming', good_steps, 'Streaming setup')
    assert ok.get('ok') is True
    assert (tmp_path / 'protocols.json').exists()
    saved = json.loads((tmp_path / 'protocols.json').read_text(encoding='utf-8'))
    assert 'streaming' in saved['protocols']
    assert saved['protocols']['streaming']['steps'] == good_steps

    # Tier 2 gating
    assert reg.get('create_protocol').tier == 2
    assert reg.get('update_protocol').tier == 2
    assert reg.get('delete_protocol').tier == 2
    bus = EventBus()
    safety = SafetyGate(bus)
    # create/update/delete require confirmation
    assert safety.requires_confirmation(safety.classify('create_protocol', reg.get('create_protocol').tier)) is True

    # update validates and persists
    upd = pm.update_protocol('streaming', steps=[{'tool': 'get_system_stats', 'args': {}}], description='updated')
    assert upd.get('ok') is True
    saved2 = json.loads((tmp_path / 'protocols.json').read_text(encoding='utf-8'))
    assert len(saved2['protocols']['streaming']['steps']) == 1
    assert saved2['protocols']['streaming']['description'] == 'updated'

    # delete persists
    deleted = pm.delete_protocol('streaming')
    assert deleted.get('ok') is True
    saved3 = json.loads((tmp_path / 'protocols.json').read_text(encoding='utf-8'))
    assert 'streaming' not in saved3['protocols']


def test_mcp_supervisor_crash_recovery_and_backoff(monkeypatch, tmp_path):
    from core import mcp_supervisor as ms

    class FakeClient:
        def __init__(self, config):
            self.config = config
            self.started = 0
            self.closed = 0
            self.fail_list = True
            self.fail_call = False

        def start(self):
            self.started += 1
            # start succeeds; health check may fail via list_tools

        def list_tools(self):
            if self.fail_list:
                raise RuntimeError('server down')
            return [{'name': 'ping', 'description': 'ping', 'inputSchema': {'type': 'object', 'properties': {}}}]

        def call_tool(self, name, arguments):
            if self.fail_call:
                raise RuntimeError('call failed')
            return {'ok': True, 'name': name, 'args': arguments}

        def close(self):
            self.closed += 1

    monkeypatch.setattr(ms, 'MCPStdioClient', FakeClient)

    bus = EventBus()
    reg = ToolRegistry()
    cfg = ms.MCPServerConfig(name='fake', command='fake', args=[])
    sup = ms.MCPServerSupervisor(cfg, registry=reg, bus=bus)

    # initial connect fails => down + backoff scheduled
    try:
        sup._connect_and_register()
    except Exception:
        sup._set_status('down', 'server down')
        sup._schedule_reconnect()
    assert sup.status == 'down'
    assert sup._backoff >= 2.0
    first_retry = sup._next_retry_at
    assert first_retry > time.time() - 1

    # recovery: server comes back
    sup.client.fail_list = False
    sup._connect_and_register()
    assert sup.status == 'healthy'
    assert sup._backoff == 1.0
    # tool registered
    tool = reg.get('mcp_fake_ping')
    assert tool is not None

    # crash during call triggers down + backoff and returns safe error
    sup.client.fail_list = True
    sup.client.fail_call = True
    res = tool.handler()
    assert res.get('ok') is False
    assert 'unavailable' in res.get('error', '').lower()
    assert sup.status in {'down', 'degraded'}
    assert sup._backoff >= 2.0


def test_daily_briefing_once_per_day_and_manual(tmp_path):
    bus = EventBus()
    events = []

    async def capture(e):
        events.append(e)

    async def scenario():
        bus.subscribe('daily_briefing', capture)
        mgr = BriefingManager(
            db_path=tmp_path / 'ultron.db',
            bus=bus,
            enabled=True,
            reminder_provider=lambda: [{'id': '1', 'text': 'Pay bills', 'when': 'today'}],
            mission_store=None,
        )

        # monkeypatch mission/system pieces for deterministic text
        mgr._mission_summary = lambda: {'paused': [{'id': 1, 'goal': 'scan repo', 'status': 'paused'}], 'completed_overnight': [], 'pending': []}  # type: ignore
        mgr._system_health = lambda: {'cpu_percent': 12.0, 'memory_percent': 34.0, 'memory_used_gb': 5.0, 'memory_total_gb': 16.0, 'battery': {'percent': 90, 'plugged': True}}  # type: ignore

        first = await mgr.maybe_deliver_first_wake()
        assert first is not None
        assert 'briefing' in first['text'].lower()
        assert 'Pay bills' in first['text']
        assert 'CPU' in first['text']

        second = await mgr.maybe_deliver_first_wake()
        assert second is None  # once per day

        manual = await mgr.deliver(reason='manual', mark_date=True)
        assert manual.get('ok') is True
        assert len(events) == 2  # first wake + manual
        assert events[0]['payload']['reason'] == 'first_wake'
        assert events[1]['payload']['reason'] == 'manual'
        mgr.close()

    asyncio.run(scenario())
