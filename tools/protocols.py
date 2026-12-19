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

    def reload(self) -> dict[str, Any]:
        self.protocols = self._load()
        return {'ok': True, 'count': len(self.protocols), 'protocols': self.list_protocols()}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {'protocols': self.protocols}
        self.path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')

    def list_protocols(self) -> list[dict[str, Any]]:
        return [{'name': k, 'description': v.get('description',''), 'steps': len(v.get('steps',[]))} for k, v in self.protocols.items()]

    def get_protocol(self, name: str) -> dict[str, Any] | None:
        p = self.protocols.get(name)
        if not p:
            return None
        return {'name': name, **p}

    def validate_steps(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(steps, list) or not steps:
            return {'ok': False, 'error': 'steps must be a non-empty list'}
        normalized: list[dict[str, Any]] = []
        unknown: list[str] = []
        for i, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                return {'ok': False, 'error': f'step {i} must be an object'}
            tool = str(step.get('tool') or '').strip()
            if not tool:
                return {'ok': False, 'error': f'step {i} missing tool'}
            args = step.get('args', {}) or {}
            if not isinstance(args, dict):
                return {'ok': False, 'error': f'step {i} args must be an object'}
            if self.registry and not self.registry.get(tool):
                unknown.append(tool)
            normalized.append({'tool': tool, 'args': args})
        if unknown:
            return {'ok': False, 'error': f'Unknown tool(s): {", ".join(sorted(set(unknown)))}', 'unknown_tools': sorted(set(unknown))}
        return {'ok': True, 'steps': normalized}

    def create_protocol(self, name: str, steps: list[dict[str, Any]], description: str = '') -> dict[str, Any]:
        name = (name or '').strip().lower().replace(' ', '_')
        if not name:
            return {'ok': False, 'error': 'Protocol name is required'}
        if name in self.protocols:
            return {'ok': False, 'error': f'Protocol already exists: {name}'}
        v = self.validate_steps(steps)
        if not v.get('ok'):
            return v
        proto = {'description': (description or '').strip(), 'steps': v['steps']}
        self.protocols[name] = proto
        self._save()
        return {'ok': True, 'action': 'created', 'protocol': {'name': name, **proto}}

    def update_protocol(self, name: str, steps: list[dict[str, Any]] | None = None, description: str | None = None) -> dict[str, Any]:
        name = (name or '').strip().lower().replace(' ', '_')
        if name not in self.protocols:
            return {'ok': False, 'error': f'Unknown protocol: {name}'}
        proto = dict(self.protocols[name])
        if description is not None:
            proto['description'] = str(description).strip()
        if steps is not None:
            v = self.validate_steps(steps)
            if not v.get('ok'):
                return v
            proto['steps'] = v['steps']
        self.protocols[name] = proto
        self._save()
        return {'ok': True, 'action': 'updated', 'protocol': {'name': name, **proto}}

    def delete_protocol(self, name: str) -> dict[str, Any]:
        name = (name or '').strip().lower().replace(' ', '_')
        if name not in self.protocols:
            return {'ok': False, 'error': f'Unknown protocol: {name}'}
        removed = self.protocols.pop(name)
        self._save()
        return {'ok': True, 'action': 'deleted', 'protocol': {'name': name, **removed}}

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
