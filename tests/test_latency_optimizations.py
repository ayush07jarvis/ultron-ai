from __future__ import annotations

import asyncio
import types

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate
from core.state import StateMachine
from memory.store import MemoryStore
from tools.app_tools import register_app_tools
from tools.memory_tools import register_memory_tools
from tools.registry import Tool, ToolRegistry
from tools.system_tools import register_system_tools


def _make_agent(tmp_path):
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
    memory = MemoryStore(settings.memory_db_path)
    safety = SafetyGate(bus)
    registry = ToolRegistry()
    register_system_tools(registry)
    register_memory_tools(registry, memory)
    register_app_tools(registry)
    registry.register(Tool(name='send_email', description='Send an email message via SMTP.', parameters={'type': 'object', 'properties': {}}, handler=lambda: {'ok': True}, tier=2))
    registry.register(Tool(name='mcp_playwright_browser_navigate', description='[MCP:playwright] Navigate browser to a url.', parameters={'type': 'object', 'properties': {}}, handler=lambda: {'ok': True}, tier=2, source='mcp:playwright'))
    agent = Agent(settings=settings, bus=bus, state=state, registry=registry, memory=memory, safety=safety)
    return agent, memory


def test_tool_schema_selection_is_compact_and_relevant(tmp_path):
    agent, memory = _make_agent(tmp_path)
    try:
        all_schemas = agent.registry.schemas()
        close_schemas = agent._select_tool_schemas('Close discord')
        names = [s['function']['name'] for s in close_schemas]
        assert 'close_process' in names
        assert len(close_schemas) < len(all_schemas)
        assert len(close_schemas) <= 14

        email_schemas = agent._select_tool_schemas('Send an email to mom')
        email_names = [s['function']['name'] for s in email_schemas]
        assert 'send_email' in email_names
        # MCP browser tools stay out of normal requests to keep prompts small.
        assert all(not n.startswith('mcp_') for n in email_names)

        browser_schemas = agent._select_tool_schemas('Open the browser and navigate to github.com')
        browser_names = [s['function']['name'] for s in browser_schemas]
        assert 'mcp_playwright_browser_navigate' in browser_names
    finally:
        memory.close()


def test_streaming_sentences_and_tool_signature_roundtrip(tmp_path):
    agent, memory = _make_agent(tmp_path)

    def chunk(content=None, tool_calls=None, finish=None):
        delta = types.SimpleNamespace(content=content, tool_calls=tool_calls)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)])

    class Stream:
        def __init__(self, chunks):
            self.chunks = chunks

        def __iter__(self):
            return iter(self.chunks)

    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                assert kwargs.get('stream') is True
                tc = types.SimpleNamespace(
                    index=None, id='call_1',
                    function=types.SimpleNamespace(name='get_system_stats', arguments='{}'),
                    extra_content={'google': {'thought_signature': 'sig-abc'}},
                )
                return Stream([chunk(tool_calls=[tc], finish='tool_calls')])
            return Stream([
                chunk(content='System is '),
                chunk(content='healthy. '),
                chunk(content='All good.'),
                chunk(finish='stop'),
            ])

    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Completions()))
    agent._ensure_client = lambda: client
    agent._ensure_ollama_client = lambda: None

    sentences = []
    try:
        resp = asyncio.run(agent.handle_text('how is my computer doing', on_sentence=lambda s: sentences.append(s)))
        assert resp.route == 'cloud'
        assert sentences == ['System is healthy.', 'All good.']
        assert [t['name'] for t in resp.tool_calls] == ['get_system_stats']
        # Gemini requires the thought_signature to be echoed back on tool_calls.
        assistant_msgs = [m for m in calls[1]['messages'] if m.get('role') == 'assistant' and m.get('tool_calls')]
        assert assistant_msgs and assistant_msgs[0]['tool_calls'][0]['extra_content']['google']['thought_signature'] == 'sig-abc'
    finally:
        memory.close()


def test_cloud_transient_retry_then_success(tmp_path):
    agent, memory = _make_agent(tmp_path)

    class Completions:
        def __init__(self):
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError('429 rate limit')
            msg = types.SimpleNamespace(content='Recovered.', tool_calls=None)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason='stop')])

    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Completions()))
    agent._ensure_client = lambda: client
    agent._ensure_ollama_client = lambda: (_ for _ in ()).throw(RuntimeError('ollama should not be used'))

    try:
        resp = asyncio.run(agent.handle_text('hello there'))
        assert resp.route == 'cloud'
        assert resp.text == 'Recovered.'
        assert client.chat.completions.calls == 2
    finally:
        memory.close()
