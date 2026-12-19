from __future__ import annotations

import json
from typing import Any

from core.missions import MissionManager
from tools.registry import Tool, ToolRegistry


def register_mission_tools(registry: ToolRegistry, manager: MissionManager, agent=None) -> None:
    async def plan_and_start_mission(goal: str) -> dict[str, Any]:
        async def planner(g: str):
            # Try LLM-based planning if agent is available
            if agent is None:
                return []
            client = None
            try:
                client = agent._ensure_client() if not agent.connectivity.is_offline() else None
            except Exception:
                client = None
            if client is None:
                try:
                    client = agent._ensure_ollama_client() if agent.connectivity.is_offline() else None
                except Exception:
                    client = None
            if client is None:
                return []
            prompt = (
                "Break the user's goal into 1-5 ordered mission steps. "
                "Return ONLY JSON array. Each item must be an object with keys: "
                "title (string), tool_name (string), tool_args (object). "
                "Use only available tool names. Prefer simple safe tools. "
                f"Available tools: {', '.join([t.name for t in registry.list_tools()][:80])}\n"
                f"Goal: {g}"
            )
            try:
                resp = client.chat.completions.create(
                    model=getattr(agent.settings, 'llm_model', 'gpt-4o-mini'),
                    messages=[{'role': 'system', 'content': 'Return JSON only.'}, {'role': 'user', 'content': prompt}],
                    temperature=0.2,
                )
                text = (resp.choices[0].message.content or '').strip()
                # extract json array
                start = text.find('[')
                end = text.rfind(']')
                if start >= 0 and end > start:
                    data = json.loads(text[start:end+1])
                    out = []
                    for item in data if isinstance(data, list) else []:
                        if not isinstance(item, dict):
                            continue
                        tn = str(item.get('tool_name') or '').strip()
                        if tn and registry.get(tn) is None:
                            continue
                        out.append({
                            'title': str(item.get('title') or tn or 'Step')[:120],
                            'tool_name': tn,
                            'tool_args': item.get('tool_args') if isinstance(item.get('tool_args'), dict) else {}
                        })
                    return out[:5]
            except Exception:
                return []
            return []
        mission = await manager.plan_and_start(goal, planner=planner)
        return {'ok': True, 'mission': mission}

    async def list_missions(limit: int = 20) -> dict[str, Any]:
        return {'missions': manager.store.list_missions(limit=limit)}

    async def pause_mission(mission_id: str) -> dict[str, Any]:
        m = await manager.pause_mission(mission_id)
        return {'ok': m is not None, 'mission': m}

    async def resume_mission(mission_id: str) -> dict[str, Any]:
        m = await manager.resume_mission(mission_id)
        return {'ok': m is not None, 'mission': m}

    async def cancel_mission(mission_id: str) -> dict[str, Any]:
        m = await manager.cancel_mission(mission_id)
        return {'ok': m is not None, 'mission': m}

    registry.register(Tool(
        name='plan_and_start_mission',
        description='Break a complex goal into ordered background mission steps and start executing them asynchronously.',
        parameters={'type': 'object', 'properties': {'goal': {'type': 'string', 'description': 'The mission goal'}}, 'required': ['goal'], 'additionalProperties': False},
        handler=plan_and_start_mission,
        tier=1,
    ))
    registry.register(Tool(
        name='list_missions',
        description='List recent missions and their step statuses.',
        parameters={'type': 'object', 'properties': {'limit': {'type': 'integer', 'default': 20}}, 'additionalProperties': False},
        handler=list_missions,
        tier=1,
    ))
    registry.register(Tool(
        name='pause_mission',
        description='Pause a running mission.',
        parameters={'type': 'object', 'properties': {'mission_id': {'type': 'string'}}, 'required': ['mission_id'], 'additionalProperties': False},
        handler=pause_mission,
        tier=1,
    ))
    registry.register(Tool(
        name='resume_mission',
        description='Resume a paused or interrupted mission.',
        parameters={'type': 'object', 'properties': {'mission_id': {'type': 'string'}}, 'required': ['mission_id'], 'additionalProperties': False},
        handler=resume_mission,
        tier=1,
    ))
    registry.register(Tool(
        name='cancel_mission',
        description='Cancel a mission.',
        parameters={'type': 'object', 'properties': {'mission_id': {'type': 'string'}}, 'required': ['mission_id'], 'additionalProperties': False},
        handler=cancel_mission,
        tier=1,
    ))
