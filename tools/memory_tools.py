from __future__ import annotations

from typing import Any

from memory.store import MemoryStore
from tools.registry import Tool, ToolRegistry


def register_memory_tools(registry: ToolRegistry, memory: MemoryStore) -> None:
    def remember_fact(key: str, value: str) -> dict[str, Any]:
        return memory.remember_fact(key, value)

    def recall_facts(query: str = '', limit: int = 20) -> list[dict[str, Any]]:
        return memory.recall_facts(query=query, limit=limit)

    def forget_fact(key: str) -> dict[str, Any]:
        ok = memory.forget_fact(key)
        return {'deleted': ok, 'key': key}

    registry.register(Tool(
        name='remember_fact',
        description='Store a persistent fact in ULTRON memory.',
        parameters={
            'type': 'object',
            'properties': {
                'key': {'type': 'string', 'description': 'Short fact key/name'},
                'value': {'type': 'string', 'description': 'Fact value to remember'},
            },
            'required': ['key', 'value'],
            'additionalProperties': False,
        },
        handler=remember_fact,
        tier=1,
    ))
    registry.register(Tool(
        name='recall_facts',
        description='Recall stored facts from ULTRON memory.',
        parameters={
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': 'Optional search query'},
                'limit': {'type': 'integer', 'description': 'Max results', 'default': 20},
            },
            'additionalProperties': False,
        },
        handler=recall_facts,
        tier=1,
    ))
    registry.register(Tool(
        name='forget_fact',
        description='Delete a stored fact from ULTRON memory.',
        parameters={
            'type': 'object',
            'properties': {
                'key': {'type': 'string', 'description': 'Fact key to delete'},
            },
            'required': ['key'],
            'additionalProperties': False,
        },
        handler=forget_fact,
        tier=1,
    ))
