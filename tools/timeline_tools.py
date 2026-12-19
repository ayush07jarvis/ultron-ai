from __future__ import annotations

from typing import Any

from core.state import AssistantState
from memory.episodic import EpisodicMemory
from memory.timeline import PrivacyController, TimelineStore
from tools.registry import Tool, ToolRegistry


def register_timeline_tools(registry: ToolRegistry, timeline: TimelineStore, privacy: PrivacyController, episodic: EpisodicMemory, memory_store) -> None:
    def query_recent_activity(query_or_minutes: str | int = 60, limit: int = 100) -> dict[str, Any]:
        return {'items': timeline.query_recent(query_or_minutes=query_or_minutes, limit=limit), 'privacy_mode': privacy.is_private()}

    def focus_report(hours: int = 8) -> dict[str, Any]:
        report = timeline.focus_report(hours=hours)
        # return structured data for HUD artifact card
        return {'report': report, 'privacy_mode': privacy.is_private()}

    def clear_activity_timeline() -> dict[str, Any]:
        deleted = timeline.clear()
        return {'ok': True, 'deleted_rows': deleted}

    def recall_past_sessions(query: str, limit: int = 5) -> dict[str, Any]:
        return {'results': episodic.recall(query=query, limit=limit)}

    async def privacy_mode(action: str = 'on') -> dict[str, Any]:
        a = (action or '').strip().lower()
        enable = a in {'on', 'enable', 'enabled', 'true', '1', 'privacy', 'private'}
        if a in {'off', 'disable', 'disabled', 'false', '0', 'resume', 'resume_tracking'}:
            enable = False
        res = await privacy.set_privacy_mode(enable, reason='tool')
        return {'ok': True, **res}

    registry.register(Tool(
        name='query_recent_activity',
        description='Query recent local activity timeline by minutes or text query (process/window title).',
        parameters={'type':'object','properties':{'query_or_minutes':{'type':['string','integer'],'default':60},'limit':{'type':'integer','default':100}},'additionalProperties':False},
        handler=query_recent_activity,
        tier=1,
    ))
    registry.register(Tool(
        name='focus_report',
        description='Generate a local focus/time-breakdown report for recent activity.',
        parameters={'type':'object','properties':{'hours':{'type':'integer','default':8}},'additionalProperties':False},
        handler=focus_report,
        tier=1,
    ))
    registry.register(Tool(
        name='clear_activity_timeline',
        description='Clear the local activity timeline history.',
        parameters={'type':'object','properties':{},'additionalProperties':False},
        handler=clear_activity_timeline,
        tier=2,
    ))
    registry.register(Tool(
        name='recall_past_sessions',
        description='Recall past episodic session summaries/preferences by query.',
        parameters={'type':'object','properties':{'query':{'type':'string'},'limit':{'type':'integer','default':5}},'required':['query'],'additionalProperties':False},
        handler=recall_past_sessions,
        tier=1,
    ))
    registry.register(Tool(
        name='set_privacy_mode',
        description='Enable or disable privacy mode (halts timeline sampling and blocks screen capture).',
        parameters={'type':'object','properties':{'action':{'type':'string','enum':['on','off','resume_tracking']}},'required':['action'],'additionalProperties':False},
        handler=privacy_mode,
        tier=1,
    ))
