from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, Awaitable

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class ProtocolManager:
    def __init__(self, path: str = 'protocols.json', executor: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None, registry: ToolRegistry | None = None):
        self.path = Path(path)
        self.executor = executor
        self.registry = registry
        self.protocols = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding='utf-8-sig'))
            return data.get('protocols', {}) if isinstance(data, dict) else {}
        except Exception as e:
            logger.warning('Failed to load protocols: %s', e)
            return {}

    def list_protocols(self) -> list[dict[str, Any]]:
        return [{'name': k, 'description': v.get('description',''), 'steps': len(v.get('steps',[]))} for k, v in self.protocols.items()]

    async def run_protocol(self, name: str) -> dict[str, Any]:
        proto = self.protocols.get(name)
        if not proto:
            return {'ok': False, 'error': f'Unknown protocol: {name}', 'available': list(self.protocols.keys())}
        results = []
        for i, step in enumerate(proto.get('steps', []), 1):
            tool = step.get('tool')
            args = step.get('args', {}) or {}
            try:
                if self.executor:
                    res = await self.executor(tool, args)
                elif self.registry:
                    res = self.registry.execute(tool, args)
                else:
                    res = {'error': 'No executor available'}
            except Exception as e:
                res = {'error': str(e)}
            results.append({'step': i, 'tool': tool, 'args': args, 'result': res})
            # stop on denial/cancel
            if isinstance(res, dict) and res.get('cancelled'):
                return {'ok': False, 'protocol': name, 'cancelled': True, 'results': results}
        return {'ok': True, 'protocol': name, 'results': results}


def register_protocol_tools(registry: ToolRegistry, protocol_manager: ProtocolManager) -> None:
    registry.register(Tool(
        name='list_protocols',
        description='List available ULTRON voice protocols/macros.',
        parameters={'type':'object','properties':{},'additionalProperties':False},
        handler=protocol_manager.list_protocols,
        tier=1,
    ))

    async def _run(name: str):
        return await protocol_manager.run_protocol(name)

    registry.register(Tool(
        name='run_protocol',
        description='Run a named multi-step ULTRON protocol.',
        parameters={'type':'object','properties':{'name':{'type':'string'}},'required':['name'],'additionalProperties':False},
        handler=_run,
        tier=2,
    ))
