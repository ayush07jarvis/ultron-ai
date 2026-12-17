import asyncio
import time
from pathlib import Path

from config import Settings
from core.event_bus import EventBus
from core.safety import SafetyGate, RiskTier
from core.state import StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from tools.memory_tools import register_memory_tools
from tools.workspace_tools import register_workspace_tools
from tools.productivity_tools import register_productivity_tools
from core.agent import Agent


def make_settings(tmp_path: Path) -> Settings:
    s = Settings(
        llm_api_key='',
        workspace_dir=tmp_path / 'workspace',
        data_dir=tmp_path / 'data',
        memory_db_path=tmp_path / 'data' / 'ultron.db',
        trash_dir=tmp_path / '.ultron_trash',
    )
    s.ensure_dirs()
    return s


def test_safety_tiers():
    bus = EventBus()
    gate = SafetyGate(bus)
    assert gate.classify('get_system_stats', 1) == RiskTier.TIER_1
    assert gate.classify('write_note', 2) == RiskTier.TIER_2
    assert gate.classify('danger', 3) == RiskTier.TIER_3
    assert gate.requires_confirmation(RiskTier.TIER_1) is False
    assert gate.requires_confirmation(RiskTier.TIER_2) is True
    assert gate.requires_confirmation(RiskTier.TIER_3) is True
    assert gate.can_voice_approve(RiskTier.TIER_2) is True
    assert gate.can_voice_approve(RiskTier.TIER_3) is False


def test_confirmation_flow_tier2_approved_and_denied():
    async def _run():
        bus = EventBus()
        gate = SafetyGate(bus)
        seen = []
        async def handler(e):
            seen.append(e['payload'])
            gate.resolve(e['payload']['id'], True)
        bus.subscribe('confirmation_request', handler)
        ok = await gate.request_confirmation('write_note', RiskTier.TIER_2, {'tool':'write_note','args':{'path':'a.txt'}})
        assert ok is True
        assert seen[0]['tier'] == 2

        bus2 = EventBus()
        gate2 = SafetyGate(bus2)
        async def deny(e):
            gate2.resolve(e['payload']['id'], False)
        bus2.subscribe('confirmation_request', deny)
        ok2 = await gate2.request_confirmation('write_note', RiskTier.TIER_2, {'tool':'write_note'})
        assert ok2 is False
    asyncio.run(_run())


def test_tier3_voice_blocked_by_policy():
    # Tier 3 is not voice-approvable; gate enforces this by flag
    gate = SafetyGate()
    assert gate.can_voice_approve(RiskTier.TIER_3) is False
    assert gate.can_voice_approve(RiskTier.TIER_2) is True


def test_workspace_sandbox_blocks_escape(tmp_path):
    s = make_settings(tmp_path)
    reg = ToolRegistry()
    ws = register_workspace_tools(reg, s)
    # create file inside
    res = ws.write_note('hello.txt', 'hi', overwrite=False)
    assert (s.workspace_dir / 'hello.txt').exists()
    # escape attempt
    try:
        ws.read_file('../evil.txt')
        assert False, 'should have blocked'
    except ValueError:
        pass
    try:
        ws.write_note('../../outside.txt', 'nope', overwrite=True)
        assert False, 'should have blocked'
    except ValueError:
        pass


def test_soft_delete_and_undo(tmp_path):
    s = make_settings(tmp_path)
    reg = ToolRegistry()
    ws = register_workspace_tools(reg, s)
    ws.write_note('note.txt', 'secret', overwrite=True)
    assert (s.workspace_dir / 'note.txt').exists()
    deleted = ws.delete_file('note.txt')
    assert deleted['soft_delete'] is True
    assert not (s.workspace_dir / 'note.txt').exists()
    trash_path = Path(deleted['trash_path'])
    assert trash_path.exists()
    restored = ws.undo_last_delete()
    assert restored['restored'] is True
    assert (s.workspace_dir / 'note.txt').exists()
    assert (s.workspace_dir / 'note.txt').read_text(encoding='utf-8') == 'secret'


def test_workspace_read_search_move(tmp_path):
    s = make_settings(tmp_path)
    reg = ToolRegistry()
    ws = register_workspace_tools(reg, s)
    ws.write_note('a.txt', 'hello ultron', overwrite=True)
    r = ws.read_file('a.txt')
    assert 'hello ultron' in r['content']
    hits = ws.search_files('ultron')
    assert any(h['path'].endswith('a.txt') for h in hits)
    ws.move_file('a.txt', 'b.txt')
    assert not (s.workspace_dir / 'a.txt').exists()
    assert (s.workspace_dir / 'b.txt').exists()


def test_timer_callback_publishes_event(tmp_path):
    async def _run():
        s = make_settings(tmp_path)
        bus = EventBus()
        reg = ToolRegistry()
        pm = register_productivity_tools(reg, s, bus)
        seen = []
        bus.subscribe('timer_done', lambda e: seen.append(e['payload']))
        res = pm.set_timer(1, 'test timer')
        assert res['ok'] is True
        # wait for timer fire
        for _ in range(30):
            if seen:
                break
            await asyncio.sleep(0.1)
        assert len(seen) == 1
        assert seen[0]['label'] == 'test timer'
        pm.cancel_all_timers()
    asyncio.run(_run())


def test_agent_tool_confirmation_blocks_tier2(tmp_path):
    async def _run():
        s = make_settings(tmp_path)
        bus = EventBus()
        state = StateMachine(bus)
        mem = MemoryStore(s.memory_db_path)
        reg = ToolRegistry()
        register_system_tools(reg)
        register_memory_tools(reg, mem)
        ws = register_workspace_tools(reg, s)
        safety = SafetyGate(bus)

        # deny
        async def deny(e):
            safety.resolve(e['payload']['id'], False)
        bus.subscribe('confirmation_request', deny)
        agent = Agent(s, bus, state, reg, mem, safety=safety)
        result = await agent._execute_tool('write_note', {'path': 'x.txt', 'content': 'x', 'overwrite': True})
        assert result.get('cancelled') is True
        assert not (s.workspace_dir / 'x.txt').exists()

        # approve on new bus/gate
        bus2 = EventBus(); state2 = StateMachine(bus2); safety2 = SafetyGate(bus2); mem2 = MemoryStore(s.memory_db_path)
        reg2 = ToolRegistry(); register_system_tools(reg2); register_memory_tools(reg2, mem2); register_workspace_tools(reg2, s)
        async def approve(e):
            safety2.resolve(e['payload']['id'], True)
        bus2.subscribe('confirmation_request', approve)
        agent2 = Agent(s, bus2, state2, reg2, mem2, safety=safety2)
        result2 = await agent2._execute_tool('write_note', {'path': 'y.txt', 'content': 'ok', 'overwrite': True})
        assert result2.get('cancelled') is not True
        assert (s.workspace_dir / 'y.txt').exists()
        mem.close(); mem2.close()
    asyncio.run(_run())
