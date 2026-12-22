from __future__ import annotations

from tools.registry import Tool, ToolRegistry
from core.comms_hub import CommsHub


def register_comms_tools(registry: ToolRegistry, hub: CommsHub) -> None:
    registry.register(Tool(
        name='get_comms_digest',
        description='Aggregate missed/answered calls, unread emails, Instagram DMs/comments, and WhatsApp status into one digest + HUD artifact.',
        parameters={'type':'object','properties':{'hours':{'type':'integer','default':12}},'additionalProperties':False},
        handler=hub.get_comms_digest,
        tier=1,
    ))
    registry.register(Tool(
        name='send_message_smart',
        description='Send a message via the best configured channel for a contact (email/whatsapp/instagram). Tier 2 confirmation required.',
        parameters={'type':'object','properties':{'recipient':{'type':'string'},'message':{'type':'string'},'preferred_channel':{'type':'string','default':'auto','enum':['auto','email','whatsapp','instagram','telegram']}},'required':['recipient','message'],'additionalProperties':False},
        handler=hub.send_message_smart,
        tier=2,
    ))
