from __future__ import annotations

from typing import Any

from core.telephony import TelephonyManager
from memory.contacts import ContactStore
from tools.registry import Tool, ToolRegistry


def register_call_tools(registry: ToolRegistry, telephony: TelephonyManager, contacts: ContactStore | None = None, settings=None) -> None:
    def make_phone_call(recipient: str, purpose: str = "", script_or_instructions: str = "") -> dict[str, Any]:
        # Resolve recipient to number. Tier 2 path: saved contacts only.
        to = (recipient or "").strip()
        contact_name = ""
        resolved = None
        if contacts:
            resolved = contacts.resolve_recipient(to, channel="phone")
            if resolved and resolved.get("address"):
                to = resolved["address"]
                c = resolved.get("contact") or {}
                contact_name = c.get("name", "")
                # if it was a raw pass-through (unsaved), block on this Tier 2 tool
                if resolved.get("match") == "raw" or not resolved.get("contact"):
                    return {"ok": False, "error": "Unsaved number detected. Use make_phone_call_unsaved (Tier 3) for unsaved numbers."}
            else:
                # maybe raw number but no contact
                if any(ch.isdigit() for ch in to):
                    return {"ok": False, "error": "Unsaved number detected. Use make_phone_call_unsaved (Tier 3) for unsaved numbers."}
                return {"ok": False, "error": f"Could not resolve '{recipient}' to a saved contact phone number"}
        else:
            if any(ch.isdigit() for ch in to):
                return {"ok": False, "error": "Contacts unavailable; use make_phone_call_unsaved (Tier 3) for raw numbers."}
            return {"ok": False, "error": "Contacts store unavailable"}
        return telephony.make_phone_call(to, purpose=purpose, script_or_instructions=script_or_instructions, contact_name=contact_name)

    def list_recent_calls(limit: int = 20) -> dict[str, Any]:
        return telephony.list_recent_calls(limit=limit)

    def get_call_transcript(call_id: str) -> dict[str, Any]:
        return telephony.get_call_transcript(call_id)

    def set_call_answer_mode(mode: str) -> dict[str, Any]:
        mode = (mode or "").strip().lower()
        if mode not in {"screen", "assistant", "voicemail_only"}:
            return {"ok": False, "error": "mode must be screen|assistant|voicemail_only"}
        if settings is not None:
            settings.call_answer_mode = mode
        return {"ok": True, "mode": mode}

    # Tier 2 for saved contacts is enforced by instruction/usage; tool itself is Tier 2 by default.
    # For unsaved numbers, agent should use caution; we expose as Tier 2 but safety preview shows number.
    def make_phone_call_unsaved(recipient: str, purpose: str = "", script_or_instructions: str = "") -> dict[str, Any]:
        # explicit Tier 3 path for unsaved numbers
        return make_phone_call(recipient=recipient, purpose=purpose, script_or_instructions=script_or_instructions)

    registry.register(Tool(name="make_phone_call", description="Place an outbound phone call via Twilio to a SAVED contact (Tier 2). Resolves contact name to phone number. For unsaved numbers use make_phone_call_unsaved (Tier 3). In dry-run mode no real call is placed.", parameters={"type":"object","properties":{"recipient":{"type":"string","description":"Saved contact name or phone number"},"purpose":{"type":"string","default":""},"script_or_instructions":{"type":"string","default":""}},"required":["recipient"],"additionalProperties":False}, handler=make_phone_call, tier=2))
    registry.register(Tool(name="make_phone_call_unsaved", description="Place an outbound phone call to an UNSAVED number (Tier 3 confirmation). Use only when recipient is not in contacts.", parameters={"type":"object","properties":{"recipient":{"type":"string","description":"Phone number (unsaved)"},"purpose":{"type":"string","default":""},"script_or_instructions":{"type":"string","default":""}},"required":["recipient"],"additionalProperties":False}, handler=make_phone_call_unsaved, tier=3))
    registry.register(Tool(name="list_recent_calls", description="List recent inbound/outbound calls.", parameters={"type":"object","properties":{"limit":{"type":"integer","default":20}},"additionalProperties":False}, handler=list_recent_calls, tier=1))
    registry.register(Tool(name="get_call_transcript", description="Get full transcript/summary for a call.", parameters={"type":"object","properties":{"call_id":{"type":"string"}},"required":["call_id"],"additionalProperties":False}, handler=get_call_transcript, tier=1))
    registry.register(Tool(name="set_call_answer_mode", description="Set inbound call answer mode (screen/assistant/voicemail_only).", parameters={"type":"object","properties":{"mode":{"type":"string","enum":["screen","assistant","voicemail_only"]}},"required":["mode"],"additionalProperties":False}, handler=set_call_answer_mode, tier=2))
