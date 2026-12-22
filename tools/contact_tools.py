from __future__ import annotations

from typing import Any

from memory.contacts import ContactStore
from tools.registry import Tool, ToolRegistry


def register_contact_tools(registry: ToolRegistry, contacts: ContactStore) -> None:
    def add_contact(name: str, aliases: str = "", phone_e164: str = "", email: str = "", instagram_handle: str = "", whatsapp_id: str = "", is_vip: bool = False, notes: str = "") -> dict[str, Any]:
        return {"ok": True, "contact": contacts.add_contact(name=name, aliases=aliases, phone_e164=phone_e164, email=email, instagram_handle=instagram_handle, whatsapp_id=whatsapp_id, is_vip=is_vip, notes=notes)}

    def update_contact(contact_id: int, name: str = "", aliases: str = "", phone_e164: str = "", email: str = "", instagram_handle: str = "", whatsapp_id: str = "", is_vip: bool | None = None, notes: str = "") -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for k, v in {"name": name, "aliases": aliases, "phone_e164": phone_e164, "email": email, "instagram_handle": instagram_handle, "whatsapp_id": whatsapp_id, "notes": notes}.items():
            if v != "":
                fields[k] = v
        if is_vip is not None:
            fields["is_vip"] = is_vip
        return {"ok": True, "contact": contacts.update_contact(int(contact_id), **fields)}

    def find_contact(query: str, limit: int = 10) -> dict[str, Any]:
        return {"ok": True, "query": query, "results": contacts.find_contact(query, limit=limit)}

    def list_contacts(limit: int = 100) -> dict[str, Any]:
        return {"ok": True, "contacts": contacts.list_contacts(limit=limit)}

    def delete_contact(contact_id: int) -> dict[str, Any]:
        return {"ok": contacts.delete_contact(int(contact_id)), "id": int(contact_id)}

    def resolve_recipient(name_or_handle: str, channel: str = "") -> dict[str, Any]:
        r = contacts.resolve_recipient(name_or_handle, channel=channel)
        return {"ok": bool(r and r.get("address")), "resolution": r}

    registry.register(Tool(name="add_contact", description="Add a contact to ULTRON's local contacts directory (name/aliases/phone/email/instagram/whatsapp/VIP/notes).", parameters={"type":"object","properties":{"name":{"type":"string"},"aliases":{"type":"string","default":""},"phone_e164":{"type":"string","default":""},"email":{"type":"string","default":""},"instagram_handle":{"type":"string","default":""},"whatsapp_id":{"type":"string","default":""},"is_vip":{"type":"boolean","default":False},"notes":{"type":"string","default":""}},"required":["name"],"additionalProperties":False}, handler=add_contact, tier=2))
    registry.register(Tool(name="update_contact", description="Update an existing contact by id.", parameters={"type":"object","properties":{"contact_id":{"type":"integer"},"name":{"type":"string","default":""},"aliases":{"type":"string","default":""},"phone_e164":{"type":"string","default":""},"email":{"type":"string","default":""},"instagram_handle":{"type":"string","default":""},"whatsapp_id":{"type":"string","default":""},"is_vip":{"type":["boolean","null"],"default":None},"notes":{"type":"string","default":""}},"required":["contact_id"],"additionalProperties":False}, handler=update_contact, tier=2))
    registry.register(Tool(name="find_contact", description="Find contacts by name/alias/handle/email/phone (fuzzy).", parameters={"type":"object","properties":{"query":{"type":"string"},"limit":{"type":"integer","default":10}},"required":["query"],"additionalProperties":False}, handler=find_contact, tier=1))
    registry.register(Tool(name="list_contacts", description="List saved contacts.", parameters={"type":"object","properties":{"limit":{"type":"integer","default":100}},"additionalProperties":False}, handler=list_contacts, tier=1))
    registry.register(Tool(name="delete_contact", description="Delete a contact by id (Tier 2 confirmation).", parameters={"type":"object","properties":{"contact_id":{"type":"integer"}},"required":["contact_id"],"additionalProperties":False}, handler=delete_contact, tier=2))
    registry.register(Tool(name="resolve_recipient", description="Resolve a name/handle to a contact address for a channel (email/phone/whatsapp/instagram/telegram/auto).", parameters={"type":"object","properties":{"name_or_handle":{"type":"string"},"channel":{"type":"string","default":""}},"required":["name_or_handle"],"additionalProperties":False}, handler=resolve_recipient, tier=1))
