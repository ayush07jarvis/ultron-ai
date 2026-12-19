from __future__ import annotations

from typing import Any

from tools.protocols import ProtocolManager
from tools.registry import Tool, ToolRegistry


def register_skill_forge_tools(registry: ToolRegistry, protocol_manager: ProtocolManager) -> None:
    def create_protocol(name: str, steps: list[dict[str, Any]], description: str = '') -> dict[str, Any]:
        result = protocol_manager.create_protocol(name=name, steps=steps, description=description)
        if result.get('ok'):
            result['preview'] = {
                'name': result['protocol']['name'],
                'description': result['protocol'].get('description', ''),
                'steps': result['protocol'].get('steps', []),
            }
        return result

    def update_protocol(name: str, steps: list[dict[str, Any]] | None = None, description: str | None = None) -> dict[str, Any]:
        result = protocol_manager.update_protocol(name=name, steps=steps, description=description)
        if result.get('ok'):
            result['preview'] = {
                'name': result['protocol']['name'],
                'description': result['protocol'].get('description', ''),
                'steps': result['protocol'].get('steps', []),
            }
        return result

    def delete_protocol(name: str) -> dict[str, Any]:
        return protocol_manager.delete_protocol(name)

    registry.register(Tool(
        name='create_protocol',
        description='Create a new named multi-step voice protocol/macro. Validates referenced tools and persists to protocols.json. Tier 2 confirmation required.',
        parameters={
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'description': 'Protocol name'},
                'description': {'type': 'string', 'description': 'What the protocol does'},
                'steps': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'tool': {'type': 'string'},
                            'args': {'type': 'object'}
                        },
                        'required': ['tool'],
                        'additionalProperties': True,
                    }
                },
            },
            'required': ['name', 'steps'],
            'additionalProperties': False,
        },
        handler=create_protocol,
        tier=2,
    ))

    registry.register(Tool(
        name='update_protocol',
        description='Update an existing protocol (steps/description). Validates referenced tools and persists to protocols.json. Tier 2 confirmation required.',
        parameters={
            'type': 'object',
            'properties': {
                'name': {'type': 'string'},
                'description': {'type': 'string'},
                'steps': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'tool': {'type': 'string'},
                            'args': {'type': 'object'}
                        },
                        'required': ['tool'],
                        'additionalProperties': True,
                    }
                },
            },
            'required': ['name'],
            'additionalProperties': False,
        },
        handler=update_protocol,
        tier=2,
    ))

    registry.register(Tool(
        name='delete_protocol',
        description='Delete an existing protocol from protocols.json. Tier 2 confirmation required.',
        parameters={'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name'], 'additionalProperties': False},
        handler=delete_protocol,
        tier=2,
    ))
