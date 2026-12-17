import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate
from core.state import StateMachine
from memory.store import MemoryStore
from memory.rag import WorkspaceRAG
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from tools.memory_tools import register_memory_tools
from tools.app_tools import register_app_tools
from tools.web_media_tools import register_web_media_tools
from tools.vision_tools import register_vision_tools
from tools.workspace_tools import register_workspace_tools
from tools.productivity_tools import register_productivity_tools
from tools.protocols import ProtocolManager, register_protocol_tools
from tools.watchdogs import register_watchdog_tools
from tools.rag_tools import register_rag_tools
from core.mcp_client import MCPClientManager
from ui.server import app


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


def test_smoke_end_to_end(tmp_path):
    async def _run():
        s = make_settings(tmp_path)
        bus = EventBus()
        state = StateMachine(bus)
        safety = SafetyGate(bus)
        mem = MemoryStore(s.memory_db_path)
        reg = ToolRegistry()

        register_system_tools(reg)
        register_memory_tools(reg, mem)
        register_app_tools(reg)
        register_web_media_tools(reg, s)
        register_vision_tools(reg, s)
        register_workspace_tools(reg, s)
        register_productivity_tools(reg, s, bus)
        register_watchdog_tools(reg, bus)
        register_rag_tools(reg, s)

        agent = Agent(s, bus, state, reg, mem, safety=safety)
        pm = ProtocolManager('protocols.json', executor=agent._execute_tool, registry=reg)
        register_protocol_tools(reg, pm)

        # MCP empty config should not crash
        mcp = MCPClientManager('mcp_servers.json')
        names = mcp.start_and_register(reg)
        assert isinstance(names, list)

        # RAG smoke
        (s.workspace_dir / 'notes.txt').write_text('ULTRON uses a modular python architecture with voice and HUD.', encoding='utf-8')
        rag = WorkspaceRAG(s.workspace_dir)
        idx = rag.index()
        assert idx['indexed_chunks'] >= 1
        results = rag.query('modular python HUD')
        assert results and results[0]['path'].endswith('notes.txt')

        # Protocols list
        protos = pm.list_protocols()
        assert any(p['name'] == 'dev_mode' for p in protos)

        # run harmless custom protocol (no system side effects)
        proto_path = tmp_path / 'protocols.json'
        proto_path.write_text('{"protocols":{"safe_test":{"description":"test","steps":[{"tool":"get_current_time","args":{}},{"tool":"list_files","args":{"path":"."}}]}}}', encoding='utf-8')
        pm2 = ProtocolManager(str(proto_path), executor=agent._execute_tool, registry=reg)
        res = await pm2.run_protocol('safe_test')
        assert res['ok'] is True
        assert len(res['results']) == 2

        # fast lane still works
        r = await agent.handle_text('what time is it')
        assert r.fast_lane is True

        mem.close()

    asyncio.run(_run())


def test_hud_e2e():
    with TestClient(app) as client:
        r = client.get('/api/status')
        assert r.status_code == 200
        r = client.get('/')
        assert r.status_code == 200
        assert 'ULTRON' in r.text
