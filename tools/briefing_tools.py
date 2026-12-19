from __future__ import annotations

from typing import Any

from core.briefing import BriefingManager
from tools.registry import Tool, ToolRegistry


def register_briefing_tools(registry: ToolRegistry, briefing: BriefingManager) -> None:
    async def daily_briefing() -> dict[str, Any]:
        return await briefing.deliver(reason='manual', mark_date=True)

    registry.register(Tool(
        name='daily_briefing',
        description='Generate and deliver the daily briefing (reminders, missions, system health).',
        parameters={'type': 'object', 'properties': {}, 'additionalProperties': False},
        handler=daily_briefing,
        tier=1,
    ))
