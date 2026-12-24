import asyncio
from pathlib import Path

from config import Settings, load_settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from tools.memory_tools import register_memory_tools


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


def test_config_loads_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv('ASSISTANT_NAME', 'ULTRON')
    monkeypatch.setenv('WAKE_WORD', 'ultron')
    monkeypatch.setenv('WORKSPACE_DIR', str(tmp_path / 'ws'))
    monkeypatch.delenv('LLM_API_KEY', raising=False)
    monkeypatch.delenv('VOICE_NAME', raising=False)
    s = Settings(_env_file=None)
    assert s.assistant_name == 'ULTRON'
    assert s.wake_word == 'ultron'
    assert s.voice_name == 'en-US-ChristopherNeural'
    assert s.workspace_dir == Path(tmp_path / 'ws')


def test_state_transitions():
    async def _run():
        bus = EventBus()
        sm = StateMachine(bus)
        assert sm.state == AssistantState.IDLE
        await sm.set_state(AssistantState.LISTENING)
        assert sm.state == AssistantState.LISTENING
        await sm.set_state(AssistantState.THINKING)
        assert sm.state == AssistantState.THINKING
        await sm.set_state(AssistantState.SPEAKING)
        assert sm.state == AssistantState.SPEAKING
        await sm.set_state(AssistantState.IDLE)
        assert sm.state == AssistantState.IDLE
        # invalid transition
        try:
            await sm.set_state(AssistantState.SPEAKING)
            assert False, 'should have raised'
        except ValueError:
            pass
    asyncio.run(_run())


def test_event_bus_publish():
    async def _run():
        bus = EventBus()
        seen = []
        bus.subscribe('ping', lambda e: seen.append(e['payload']['x']))
        await bus.publish('ping', {'x': 42})
        assert seen == [42]
    asyncio.run(_run())


def test_memory_crud(tmp_path):
    s = make_settings(tmp_path)
    mem = MemoryStore(s.memory_db_path)
    mem.remember_fact('favorite_color', 'red')
    facts = mem.recall_facts('favorite')
    assert len(facts) == 1
    assert facts[0]['key'] == 'favorite_color'
    assert facts[0]['value'] == 'red'
    mem.remember_fact('favorite_color', 'blue')
    facts = mem.recall_facts('favorite')
    assert facts[0]['value'] == 'blue'
    assert mem.forget_fact('favorite_color') is True
    assert mem.recall_facts('favorite') == []
    assert mem.forget_fact('favorite_color') is False
    mem.close()


def test_tool_registry_and_schemas(tmp_path):
    s = make_settings(tmp_path)
    mem = MemoryStore(s.memory_db_path)
    reg = ToolRegistry()
    register_system_tools(reg)
    register_memory_tools(reg, mem)
    names = {t.name for t in reg.list_tools()}
    assert {'get_current_time','get_system_stats','remember_fact','recall_facts','forget_fact'}.issubset(names)
    schemas = reg.schemas()
    assert all(s['type'] == 'function' for s in schemas)
    assert all('name' in s['function'] and 'parameters' in s['function'] for s in schemas)
    time_res = reg.execute('get_current_time')
    assert 'iso' in time_res
    mem.close()


def test_fast_lane_routing(tmp_path):
    async def _run():
        s = make_settings(tmp_path)
        bus = EventBus()
        sm = StateMachine(bus)
        mem = MemoryStore(s.memory_db_path)
        reg = ToolRegistry()
        register_system_tools(reg)
        register_memory_tools(reg, mem)
        agent = Agent(s, bus, sm, reg, mem)

        r = await agent.handle_text('what time is it')
        assert r.fast_lane is True
        assert any(c['name'] == 'get_current_time' for c in r.tool_calls)

        r = await agent.handle_text('remember favorite editor is VS Code')
        assert r.fast_lane is True
        assert 'remembered' in r.text.lower()

        r = await agent.handle_text('recall favorite')
        assert r.fast_lane is True
        assert 'vs code' in r.text.lower()

        r = await agent.handle_text('system stats')
        assert r.fast_lane is True
        assert 'cpu' in r.text.lower()

        r = await agent.handle_text('standby')
        assert r.fast_lane is True
        assert 'standing by' in r.text.lower()

        mem.close()
    asyncio.run(_run())
