from __future__ import annotations

import asyncio

from core.event_bus import EventBus
from core.missions import MissionManager, MissionStore
from core.safety import SafetyGate, RiskTier
from tools.registry import Tool, ToolRegistry


def make_manager(tmp_path):
    bus = EventBus()
    safety = SafetyGate(bus)
    registry = ToolRegistry()
    registry.register(Tool('t1', 'tier1', {'type':'object','properties':{'x':{'type':'string'}},'additionalProperties':False}, lambda x='': {'ok': True, 'x': x}, tier=1))
    registry.register(Tool('t2', 'tier2', {'type':'object','properties':{'x':{'type':'string'}},'additionalProperties':False}, lambda x='': {'ok': True, 'x': x}, tier=2))
    # stubs for fallback planner
    registry.register(Tool('get_system_stats', 'stats', {'type':'object','properties':{},'additionalProperties':False}, lambda: {'cpu_percent': 1, 'ram_percent': 2, 'disk_percent': 3}, tier=1))
    registry.register(Tool('write_note', 'note', {'type':'object','properties':{'path':{'type':'string'},'content':{'type':'string'},'overwrite':{'type':'boolean'}},'additionalProperties':True}, lambda path='', content='', overwrite=False: {'ok': True, 'path': path}, tier=2))

    async def executor(name, args):
        tool = registry.get(name)
        tier = RiskTier(tool.tier if tool else 1)
        if safety.requires_confirmation(tier):
            approved = await safety.request_confirmation(name, tier, {'tool': name, 'args': args, 'tier': int(tier)}, 'test')
            if not approved:
                return {'cancelled': True}
        return registry.execute(name, args)

    store = MissionStore(tmp_path / 'ultron.db')
    manager = MissionManager(store=store, bus=bus, tool_executor=executor, tool_tier_lookup=lambda n: (registry.get(n).tier if registry.get(n) else 1))
    return manager, store, bus, safety, registry


def test_mission_creation_and_async_execution(tmp_path):
    async def scenario():
        manager, store, bus, safety, registry = make_manager(tmp_path)
        async def planner(goal):
            return [
                {'title': 'Step 1', 'tool_name': 't1', 'tool_args': {'x': 'a'}},
                {'title': 'Step 2', 'tool_name': 't1', 'tool_args': {'x': 'b'}},
            ]
        mission = await manager.plan_and_start('do thing', planner=planner)
        assert mission['id']
        assert mission['status'] in {'pending', 'running', 'completed'}
        # wait for background execution
        for _ in range(50):
            m = store.get_mission(mission['id'])
            if m and m['status'] in {'completed', 'failed', 'cancelled'}:
                break
            await asyncio.sleep(0.05)
        m = store.get_mission(mission['id'])
        assert m['status'] == 'completed'
        assert len(m['steps']) == 2
        assert all(s['status'] == 'completed' for s in m['steps'])
    asyncio.run(scenario())


def test_tier2_pause_and_resume_on_confirmation(tmp_path):
    async def scenario():
        manager, store, bus, safety, registry = make_manager(tmp_path)
        # create mission manually with a tier2 step
        mission = store.create_mission('needs confirm', [
            {'title': 'Tier2 step', 'tool_name': 't2', 'tool_args': {'x': 'hi'}},
            {'title': 'Final step', 'tool_name': 't1', 'tool_args': {'x': 'done'}},
        ])
        await manager._emit(mission['id'])
        manager.start_mission(mission['id'])

        # wait for awaiting_approval
        for _ in range(50):
            m = store.get_mission(mission['id'])
            if m and m['status'] == 'awaiting_approval':
                break
            await asyncio.sleep(0.05)
        m = store.get_mission(mission['id'])
        assert m['status'] == 'awaiting_approval'
        assert any(s['status'] == 'awaiting_approval' for s in m['steps'])

        # approve pending confirmation
        pending = list(safety._pending.keys())
        assert pending
        assert safety.resolve(pending[0], True) is True

        for _ in range(50):
            m = store.get_mission(mission['id'])
            if m and m['status'] == 'completed':
                break
            await asyncio.sleep(0.05)
        m = store.get_mission(mission['id'])
        assert m['status'] == 'completed'
        assert [s['status'] for s in m['steps']] == ['completed', 'completed']
    asyncio.run(scenario())


def test_cancel_mission(tmp_path):
    async def scenario():
        manager, store, bus, safety, registry = make_manager(tmp_path)
        mission = store.create_mission('cancel me', [
            {'title': 'Tier2 step', 'tool_name': 't2', 'tool_args': {'x': 'wait'}},
            {'title': 'Should not run', 'tool_name': 't1', 'tool_args': {'x': 'no'}},
        ])
        await manager._emit(mission['id'])
        manager.start_mission(mission['id'])

        for _ in range(50):
            m = store.get_mission(mission['id'])
            if m and m['status'] == 'awaiting_approval':
                break
            await asyncio.sleep(0.05)
        m = store.get_mission(mission['id'])
        assert m['status'] == 'awaiting_approval'

        await manager.cancel_mission(mission['id'])
        # deny/resolve pending to unblock worker
        for req_id in list(safety._pending.keys()):
            safety.resolve(req_id, False)

        for _ in range(50):
            m = store.get_mission(mission['id'])
            if m and m['status'] == 'cancelled':
                break
            await asyncio.sleep(0.05)
        m = store.get_mission(mission['id'])
        assert m['status'] == 'cancelled'
        assert m['steps'][1]['status'] in {'pending', 'cancelled'}
    asyncio.run(scenario())


def test_reload_unfinished_after_restart(tmp_path):
    async def scenario():
        # first "process"
        manager1, store1, bus1, safety1, registry1 = make_manager(tmp_path)
        mission = store1.create_mission('resume me', [
            {'title': 'Step 1', 'tool_name': 't1', 'tool_args': {'x': 'a'}},
            {'title': 'Step 2', 'tool_name': 't1', 'tool_args': {'x': 'b'}},
        ])
        # simulate interrupted state
        store1.update_mission(mission['id'], status='running')
        store1.update_step(mission['steps'][0]['id'], status='completed', result_json='{"ok":true}')
        store1.update_step(mission['steps'][1]['id'], status='running')
        store1.close()

        # "restart"
        manager2, store2, bus2, safety2, registry2 = make_manager(tmp_path)
        await manager2.resume_unfinished()

        for _ in range(50):
            m = store2.get_mission(mission['id'])
            if m and m['status'] in {'completed', 'failed', 'cancelled'}:
                break
            await asyncio.sleep(0.05)
        m = store2.get_mission(mission['id'])
        assert m['status'] == 'completed'
        assert m['steps'][0]['status'] == 'completed'
        assert m['steps'][1]['status'] == 'completed'
    asyncio.run(scenario())
