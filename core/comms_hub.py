from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class CommsHub:
    def __init__(self, *, email_hub=None, telephony=None, instagram=None, whatsapp=None, contacts=None, bus=None, settings=None):
        self.email_hub = email_hub
        self.telephony = telephony
        self.instagram = instagram
        self.whatsapp = whatsapp
        self.contacts = contacts
        self.bus = bus
        self.settings = settings

    def get_comms_digest(self, hours: int = 12) -> dict[str, Any]:
        hours = max(1, min(int(hours or 12), 168))
        digest: dict[str, Any] = {"ok": True, "hours": hours, "channels": {}, "summary_parts": []}

        # Email
        email_part = {"configured": bool(self.email_hub and self.email_hub.configured_imap()), "unread": 0, "items": []}
        if email_part["configured"]:
            try:
                res = self.email_hub.list_emails(unread_only=True, limit=10)
                if res.get("ok"):
                    email_part["unread"] = res.get("count", 0)
                    email_part["items"] = res.get("emails", [])
                    if email_part["unread"]:
                        digest["summary_parts"].append(f"{email_part['unread']} unread email{'s' if email_part['unread']!=1 else ''}.")
            except Exception as e:
                email_part["error"] = str(e)[:120]
        digest["channels"]["email"] = email_part

        # Calls
        calls_part = {"configured": bool(self.telephony and (self.telephony.configured() or getattr(self.settings,'comms_dry_run',False))), "recent": [], "missed": 0}
        try:
            if self.telephony:
                recent = self.telephony.list_recent_calls(limit=10).get("calls", [])
                calls_part["recent"] = recent
                missed = [c for c in recent if str(c.get("status","" )).lower() in {"no-answer","busy","failed","canceled"} or (c.get("direction")=="inbound" and str(c.get("status","" )).lower() not in {"completed","in_progress","answered"})]
                calls_part["missed"] = len(missed)
                if calls_part["missed"]:
                    digest["summary_parts"].append(f"{calls_part['missed']} missed/recent call issue{'s' if calls_part['missed']!=1 else ''}.")
                elif recent:
                    digest["summary_parts"].append(f"{len(recent)} recent call{'s' if len(recent)!=1 else ''} logged.")
        except Exception as e:
            calls_part["error"] = str(e)[:120]
        digest["channels"]["calls"] = calls_part

        # Instagram
        ig_part = {"configured": bool(self.instagram and self.instagram.configured()), "comments": [], "messages": []}
        if ig_part["configured"]:
            try:
                posts = self.instagram.list_recent_posts_and_comments(limit=5)
                if posts.get("ok"):
                    for p in posts.get("items", []):
                        for c in ((p.get("comments") or {}).get("data") or []):
                            ig_part["comments"].append({"post_id": p.get("id"), **c})
                msgs = self.instagram.list_messages(limit=5)
                if msgs.get("ok"):
                    ig_part["messages"] = msgs.get("conversations", [])
                if ig_part["comments"]:
                    digest["summary_parts"].append(f"{len(ig_part['comments'])} recent Instagram comment{'s' if len(ig_part['comments'])!=1 else ''}.")
                if ig_part["messages"]:
                    digest["summary_parts"].append(f"{len(ig_part['messages'])} Instagram conversation{'s' if len(ig_part['messages'])!=1 else ''}.")
            except Exception as e:
                ig_part["error"] = str(e)[:120]
        digest["channels"]["instagram"] = ig_part

        # WhatsApp (no local inbox store; report config state)
        wa_part = {"configured": bool(self.whatsapp and self.whatsapp.configured())}
        digest["channels"]["whatsapp"] = wa_part

        spoken = " ".join(digest["summary_parts"]) if digest["summary_parts"] else "No new messages across configured channels."
        digest["spoken"] = spoken
        digest["artifact"] = {"kind": "comms_digest", "title": "Comms Digest", "hours": hours, "channels": digest["channels"], "spoken": spoken}
        if self.bus:
            try:
                import asyncio
                loop = asyncio.get_running_loop()
                loop.create_task(self.bus.publish("artifact", digest["artifact"]))
            except RuntimeError:
                try:
                    import asyncio
                    asyncio.run(self.bus.publish("artifact", digest["artifact"]))
                except Exception:
                    pass
        return digest

    def send_message_smart(self, recipient: str, message: str, preferred_channel: str = "auto") -> dict[str, Any]:
        recipient = (recipient or "").strip()
        message = (message or "").strip()
        if not recipient or not message:
            return {"ok": False, "error": "recipient and message are required"}
        preferred = (preferred_channel or "auto").strip().lower()
        contact = None
        if self.contacts:
            r = self.contacts.resolve_recipient(recipient, channel="auto")
            contact = (r or {}).get("contact")
        # choose channel
        channel = preferred
        if preferred == "auto":
            # priority: whatsapp -> email -> instagram -> telegram
            if contact and (contact.get("whatsapp_id") or contact.get("phone_e164")) and self.whatsapp:
                channel = "whatsapp"
            elif contact and contact.get("email") and self.email_hub:
                channel = "email"
            elif contact and contact.get("instagram_handle") and self.instagram:
                channel = "instagram"
            elif contact:
                channel = "email" if contact.get("email") else "whatsapp"
            else:
                # raw address heuristic
                if "@" in recipient:
                    channel = "email"
                else:
                    channel = "whatsapp"
        # dispatch via existing tool-style handlers (safety/confirmation handled by tool layer when called as tools; direct call returns preview/action)
        if channel == "email" and self.email_hub:
            return {"ok": True, "channel": "email", "result": self.email_hub.send_email(recipient, "Message from Ultron", message)}
        if channel == "whatsapp" and self.whatsapp:
            return {"ok": True, "channel": "whatsapp", "result": self.whatsapp.send_message(recipient, message)}
        if channel == "instagram" and self.instagram:
            return {"ok": True, "channel": "instagram", "result": self.instagram.send_dm(recipient, message)}
        if channel == "telegram":
            return {"ok": False, "error": "Telegram smart-send not wired as a direct tool here; use Telegram bridge/chat."}
        return {"ok": False, "error": f"No configured handler for channel '{channel}'"}
