from __future__ import annotations

import email
import imaplib
import logging
import os
import re
import smtplib
import threading
import time
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

from config import Settings
from core.event_bus import EventBus
from memory.contacts import ContactStore
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


def _dec(v: Any) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:
        return str(v or "")


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
    html = re.sub(r"(?s)<br\s*/?>", "\n", html)
    html = re.sub(r"(?s)</p>", "\n", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    html = re.sub(r"&nbsp;", " ", html)
    html = re.sub(r"&amp;", "&", html)
    html = re.sub(r"&lt;", "<", html)
    html = re.sub(r"&gt;", ">", html)
    html = re.sub(r"[ \t]+", " ", html)
    html = re.sub(r"\n\s*\n+", "\n\n", html)
    return html.strip()


def _body_from_msg(msg: email.message.Message, max_chars: int = 8000) -> str:
    text_plain = []
    text_html = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                s = payload.decode(charset, errors="replace")
            except Exception:
                s = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                text_plain.append(s)
            elif ctype == "text/html":
                text_html.append(s)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            try:
                s = payload.decode(charset, errors="replace")
            except Exception:
                s = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                text_html.append(s)
            else:
                text_plain.append(s)
        else:
            raw = msg.get_payload()
            if isinstance(raw, str):
                text_plain.append(raw)
    out = "\n".join([t for t in text_plain if t.strip()]).strip()
    if not out and text_html:
        out = _strip_html("\n".join(text_html))
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if len(out) > max_chars:
        out = out[:max_chars] + "\n...[truncated]"
    return out


class EmailHub:
    def __init__(self, settings: Settings, contacts: ContactStore | None = None, bus: EventBus | None = None):
        self.settings = settings
        self.contacts = contacts
        self.bus = bus
        self._lock = threading.Lock()

    def _get_imap_password(self) -> str:
        from core import secrets
        val = secrets.get_secret("imap_password", env_fallback="IMAP_PASSWORD")
        if val:
            return val
        return str(getattr(self.settings, "imap_password", "") or "")

    def _get_smtp_password(self) -> str:
        from core import secrets
        val = secrets.get_secret("smtp_password", env_fallback="SMTP_PASSWORD")
        if val:
            return val
        return str(getattr(self.settings, "smtp_password", "") or "")

    def configured_imap(self) -> bool:
        s = self.settings
        host = str(getattr(s, "imap_host", "") or "").strip()
        user = str(getattr(s, "imap_user", "") or "").strip()
        return bool(host and user and self._get_imap_password())

    def configured_smtp(self) -> bool:
        s = self.settings
        host = str(getattr(s, "smtp_host", "") or "").strip()
        user = str(getattr(s, "smtp_user", "") or "").strip()
        frm = str(getattr(s, "smtp_from", "") or user).strip()
        return bool(host and user and self._get_smtp_password() and frm)

    def status(self) -> dict[str, Any]:
        return {
            "imap_configured": self.configured_imap(),
            "smtp_configured": self.configured_smtp(),
            "dry_run": bool(getattr(self.settings, "comms_dry_run", False)),
            "poll_interval_sec": int(getattr(self.settings, "email_poll_interval_sec", 0) or 0),
        }

    def _imap_connect(self):
        s = self.settings
        host = str(getattr(s, "imap_host", ""))
        port = int(getattr(s, "imap_port", 993) or 993)
        use_ssl = bool(getattr(s, "imap_use_ssl", True))
        if use_ssl:
            m = imaplib.IMAP4_SSL(host, port)
        else:
            m = imaplib.IMAP4(host, port)
        m.login(str(getattr(s, "imap_user", "")), self._get_imap_password())
        return m

    def _resolve_to_address(self, to: str) -> dict[str, Any]:
        raw = (to or "").strip()
        if not raw:
            return {"ok": False, "error": "recipient is required"}
        if self.contacts:
            r = self.contacts.resolve_recipient(raw, channel="email")
            if r and r.get("address"):
                return {"ok": True, "to": r["address"], "resolution": r}
            # if contact found but no email
            if r and r.get("contact") and not r.get("address"):
                return {"ok": False, "error": f"Contact '{raw}' has no email address", "resolution": r}
        # raw email pass-through
        if "@" in raw:
            return {"ok": True, "to": raw, "resolution": {"match": "raw", "address": raw}}
        return {"ok": False, "error": f"Could not resolve recipient '{raw}' to an email address"}

    def _publish_artifact(self, payload: dict[str, Any]) -> None:
        if not self.bus:
            return
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish("artifact", payload))
        except RuntimeError:
            try:
                import asyncio
                asyncio.run(self.bus.publish("artifact", payload))
            except Exception:
                pass

    def list_emails(self, folder: str = "INBOX", unread_only: bool = True, limit: int = 10) -> dict[str, Any]:
        is_demo = os.environ.get("ULTRON_DEMO_MODE") == "1" or bool(getattr(self.settings, "demo_mode", False))
        if not self.configured_imap():
            if is_demo:
                demo_items = [
                    {
                        "id": "demo-1",
                        "from": "Alex Rivera <alex.demo@example.com>",
                        "from_email": "alex.demo@example.com",
                        "subject": "[VIP] Squad session tonight at 9 PM",
                        "date": "2026-12-24 10:00",
                        "unread": True,
                        "vip": True,
                    },
                    {
                        "id": "demo-2",
                        "from": "Samira Chen <samira.demo@example.com>",
                        "from_email": "samira.demo@example.com",
                        "subject": "HUD layout review & feedback",
                        "date": "2026-12-24 09:15",
                        "unread": True,
                        "vip": False,
                    },
                    {
                        "id": "demo-3",
                        "from": "ULTRON Demo <noreply@example.com>",
                        "from_email": "noreply@example.com",
                        "subject": "Welcome to ULTRON Safe Demo Mode",
                        "date": "2026-12-24 08:30",
                        "unread": False,
                        "vip": False,
                    },
                ]
                filtered = [x for x in demo_items if (not unread_only or x["unread"])][:max(1, int(limit or 10))]
                card = {
                    "kind": "email_inbox",
                    "title": f"Demo Email Inbox ({folder})",
                    "folder": folder,
                    "unread_only": unread_only,
                    "count": len(filtered),
                    "items": filtered,
                    "demo": True,
                }
                self._publish_artifact(card)
                return {"ok": True, "demo": True, "dry_run": True, "folder": folder, "unread_only": unread_only, "count": len(filtered), "emails": filtered, "artifact": card}
            return {"ok": False, "error": "IMAP not configured (set IMAP_HOST/IMAP_USER/IMAP_PASSWORD)"}
        limit = max(1, min(int(limit or 10), 50))
        folder = (folder or "INBOX").strip() or "INBOX"
        with self._lock:
            m = self._imap_connect()
            try:
                status, _ = m.select(f'"{folder}"' if " " in folder else folder, readonly=True)
                if status != "OK":
                    return {"ok": False, "error": f"Could not open folder {folder}"}
                criteria = "(UNSEEN)" if unread_only else "ALL"
                status, data = m.search(None, criteria)
                if status != "OK":
                    return {"ok": False, "error": "IMAP search failed"}
                ids = (data[0] or b"").split()
                ids = ids[-limit:]
                items = []
                for msg_id in reversed(ids):
                    status, msg_data = m.fetch(msg_id, "(RFC822.HEADER FLAGS)")
                    if status != "OK" or not msg_data:
                        continue
                    raw = None
                    flags = b""
                    for part in msg_data:
                        if isinstance(part, tuple):
                            meta = part[0] if isinstance(part[0], (bytes, bytearray)) else b""
                            flags += bytes(meta)
                            raw = part[1]
                    if not raw:
                        continue
                    msg = email.message_from_bytes(raw)
                    frm = _dec(msg.get("From", ""))
                    frm_addr = parseaddr(frm)[1] or frm
                    subject = _dec(msg.get("Subject", "(no subject)"))
                    date = _dec(msg.get("Date", ""))
                    is_vip = False
                    if self.contacts:
                        try:
                            matches = self.contacts.find_contact(frm_addr, limit=1)
                            if matches and (matches[0].get("email", "").lower() == frm_addr.lower() or frm_addr.lower() in str(matches[0].get("aliases","" )).lower()):
                                is_vip = bool(matches[0].get("is_vip"))
                        except Exception:
                            is_vip = False
                    items.append({
                        "id": msg_id.decode(errors="ignore"),
                        "from": frm,
                        "from_email": frm_addr,
                        "subject": subject,
                        "date": date,
                        "unread": b"\\Seen" not in flags,
                        "vip": is_vip,
                    })
            finally:
                try: m.logout()
                except Exception: pass
        card = {
            "kind": "email_inbox",
            "title": f"Email Inbox ({folder})",
            "folder": folder,
            "unread_only": unread_only,
            "count": len(items),
            "items": items,
        }
        self._publish_artifact(card)
        return {"ok": True, "folder": folder, "unread_only": unread_only, "count": len(items), "emails": items, "artifact": card}

    def search_emails(self, query: str, limit: int = 10, folder: str = "INBOX") -> dict[str, Any]:
        if not self.configured_imap():
            return {"ok": False, "error": "IMAP not configured (set IMAP_HOST/IMAP_USER/IMAP_PASSWORD)"}
        query = (query or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}
        limit = max(1, min(int(limit or 10), 50))
        folder = (folder or "INBOX").strip() or "INBOX"
        # IMAP SEARCH is limited; use simple OR over SUBJECT/FROM and also fallback to scanning recent headers.
        safe = query.replace('"', " ").replace("\\", " ").strip()[:80]
        with self._lock:
            m = self._imap_connect()
            try:
                status, _ = m.select(f'"{folder}"' if " " in folder else folder, readonly=True)
                if status != "OK":
                    return {"ok": False, "error": f"Could not open folder {folder}"}
                ids: list[bytes] = []
                for criteria in [f'(OR SUBJECT "{safe}" FROM "{safe}")', f'(SUBJECT "{safe}")', f'(FROM "{safe}")']:
                    try:
                        status, data = m.search(None, criteria)
                        if status == "OK" and data and data[0]:
                            ids = (data[0] or b"").split()
                            if ids:
                                break
                    except Exception:
                        continue
                # fallback: scan recent N headers for query in subject/from/body-preview-unavailable
                if not ids:
                    status, data = m.search(None, "ALL")
                    ids = (data[0] or b"").split()[-100:] if status == "OK" else []
                ids = ids[-max(limit, 20):]
                items = []
                ql = query.lower()
                for msg_id in reversed(ids):
                    status, msg_data = m.fetch(msg_id, "(RFC822.HEADER FLAGS)")
                    if status != "OK" or not msg_data:
                        continue
                    raw = None
                    for part in msg_data:
                        if isinstance(part, tuple):
                            raw = part[1]
                    if not raw:
                        continue
                    msg = email.message_from_bytes(raw)
                    frm = _dec(msg.get("From", ""))
                    subject = _dec(msg.get("Subject", ""))
                    date = _dec(msg.get("Date", ""))
                    hay = f"{frm} {subject}".lower()
                    if ql not in hay and len(items) >= limit:
                        continue
                    if ql in hay or not safe:
                        items.append({"id": msg_id.decode(errors="ignore"), "from": frm, "from_email": parseaddr(frm)[1], "subject": subject, "date": date})
                    if len(items) >= limit:
                        break
            finally:
                try: m.logout()
                except Exception: pass
        return {"ok": True, "query": query, "count": len(items), "emails": items}

    def read_email(self, email_id: str, folder: str = "INBOX") -> dict[str, Any]:
        if not self.configured_imap():
            return {"ok": False, "error": "IMAP not configured (set IMAP_HOST/IMAP_USER/IMAP_PASSWORD)"}
        email_id = str(email_id or "").strip()
        if not email_id:
            return {"ok": False, "error": "email_id is required"}
        folder = (folder or "INBOX").strip() or "INBOX"
        with self._lock:
            m = self._imap_connect()
            try:
                status, _ = m.select(f'"{folder}"' if " " in folder else folder, readonly=True)
                if status != "OK":
                    return {"ok": False, "error": f"Could not open folder {folder}"}
                status, msg_data = m.fetch(email_id.encode(), "(RFC822)")
                if status != "OK" or not msg_data or msg_data[0] is None:
                    return {"ok": False, "error": f"Email not found: {email_id}"}
                raw = None
                for part in msg_data:
                    if isinstance(part, tuple):
                        raw = part[1]
                if not raw:
                    return {"ok": False, "error": "Could not fetch email body"}
                msg = email.message_from_bytes(raw)
                frm = _dec(msg.get("From", ""))
                to = _dec(msg.get("To", ""))
                subject = _dec(msg.get("Subject", "(no subject)"))
                date = _dec(msg.get("Date", ""))
                body = _body_from_msg(msg)
                return {"ok": True, "email": {"id": email_id, "folder": folder, "from": frm, "from_email": parseaddr(frm)[1], "to": to, "subject": subject, "date": date, "body": body}}
            finally:
                try: m.logout()
                except Exception: pass

    def summarize_inbox(self, unread_only: bool = True, limit: int = 10, folder: str = "INBOX") -> dict[str, Any]:
        res = self.list_emails(folder=folder, unread_only=unread_only, limit=limit)
        if not res.get("ok"):
            return res
        items = res.get("emails", [])
        vip = [e for e in items if e.get("vip")]
        normal = [e for e in items if not e.get("vip")]
        def _line(e):
            return f"- {e.get('from_email') or e.get('from')}: {e.get('subject')}"
        lines = []
        if vip:
            lines.append("VIP:")
            lines.extend(_line(e) for e in vip[:10])
        if normal:
            lines.append("Other:")
            lines.extend(_line(e) for e in normal[:10])
        summary = "\n".join(lines) if lines else "No matching emails."
        spoken = f"You have {len(items)} {'unread ' if unread_only else ''}emails." + (f" {len(vip)} from VIP contacts." if vip else "")
        card = {"kind": "email_digest", "title": "Inbox Digest", "unread_only": unread_only, "count": len(items), "vip_count": len(vip), "summary": summary, "items": items}
        self._publish_artifact(card)
        return {"ok": True, "spoken": spoken, "summary": summary, "count": len(items), "vip_count": len(vip), "emails": items, "artifact": card}

    def reply_to_email(self, email_id: str, body: str, folder: str = "INBOX", reply_all: bool = False) -> dict[str, Any]:
        if not self.configured_smtp():
            return {"ok": False, "error": "SMTP not configured (set SMTP_HOST/SMTP_USER/SMTP_PASSWORD/SMTP_FROM)"}
        original = self.read_email(email_id=email_id, folder=folder)
        if not original.get("ok"):
            return original
        o = original["email"]
        to_addr = o.get("from_email") or parseaddr(o.get("from", ""))[1]
        if not to_addr:
            return {"ok": False, "error": "Original sender address not found"}
        subject = o.get("subject", "")
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        msg = EmailMessage()
        msg["From"] = str(self.settings.smtp_from)
        msg["To"] = to_addr
        msg["Subject"] = subject
        if o.get("date"):
            msg["In-Reply-To"] = o.get("id", "")
        msg.set_content(body or "")
        preview = {"to": to_addr, "subject": subject, "body": body, "reply_to_email_id": email_id}
        if getattr(self.settings, "comms_dry_run", False):
            return {"ok": True, "dry_run": True, "sent": False, "preview": preview}
        with smtplib.SMTP(self.settings.smtp_host, int(self.settings.smtp_port), timeout=20) as smtp:
            smtp.starttls()
            smtp.login(self.settings.smtp_user, self.settings.smtp_password)
            smtp.send_message(msg)
        return {"ok": True, "dry_run": False, "sent": True, "to": to_addr, "subject": subject}

    def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        if not self.configured_smtp():
            return {"ok": False, "error": "SMTP not configured in .env"}
        resolved = self._resolve_to_address(to)
        if not resolved.get("ok"):
            return {"ok": False, "error": resolved.get("error", "recipient resolution failed"), "resolution": resolved.get("resolution")}
        to_addr = resolved["to"]
        msg = EmailMessage()
        msg["From"] = str(self.settings.smtp_from)
        msg["To"] = to_addr
        msg["Subject"] = subject or ""
        msg.set_content(body or "")
        preview = {"to": to_addr, "subject": subject, "body": body, "resolved_from": to, "resolution": resolved.get("resolution")}
        if getattr(self.settings, "comms_dry_run", False):
            return {"ok": True, "dry_run": True, "sent": False, "preview": preview}
        with smtplib.SMTP(self.settings.smtp_host, int(self.settings.smtp_port), timeout=20) as smtp:
            smtp.starttls()
            smtp.login(self.settings.smtp_user, self.settings.smtp_password)
            smtp.send_message(msg)
        return {"ok": True, "dry_run": False, "sent": True, "to": to_addr, "subject": subject, "resolution": resolved.get("resolution")}

    def archive_or_mark_email(self, email_id: str, action: str = "mark_read", folder: str = "INBOX") -> dict[str, Any]:
        if not self.configured_imap():
            return {"ok": False, "error": "IMAP not configured (set IMAP_HOST/IMAP_USER/IMAP_PASSWORD)"}
        email_id = str(email_id or "").strip()
        action = (action or "mark_read").strip().lower()
        folder = (folder or "INBOX").strip() or "INBOX"
        if action not in {"mark_read", "mark_unread", "archive", "delete"}:
            return {"ok": False, "error": "action must be mark_read|mark_unread|archive|delete"}
        if getattr(self.settings, "comms_dry_run", False):
            return {"ok": True, "dry_run": True, "id": email_id, "action": action}
        with self._lock:
            m = self._imap_connect()
            try:
                status, _ = m.select(f'"{folder}"' if " " in folder else folder)
                if status != "OK":
                    return {"ok": False, "error": f"Could not open folder {folder}"}
                if action == "mark_read":
                    m.store(email_id.encode(), "+FLAGS", "\\Seen")
                elif action == "mark_unread":
                    m.store(email_id.encode(), "-FLAGS", "\\Seen")
                elif action == "archive":
                    # Gmail-style: move to [Gmail]/All Mail when available, else copy+delete
                    res = m.copy(email_id.encode(), '"[Gmail]/All Mail"')
                    if res[0] == "OK":
                        m.store(email_id.encode(), "+FLAGS", "\\Deleted")
                        m.expunge()
                    else:
                        # fallback: just mark read
                        m.store(email_id.encode(), "+FLAGS", "\\Seen")
                        return {"ok": True, "id": email_id, "action": action, "note": "Archive folder unavailable; marked read instead"}
                elif action == "delete":
                    m.store(email_id.encode(), "+FLAGS", "\\Deleted")
                    m.expunge()
                return {"ok": True, "dry_run": False, "id": email_id, "action": action}
            finally:
                try: m.logout()
                except Exception: pass


def register_email_tools(registry: ToolRegistry, settings: Settings, contacts: ContactStore | None = None, bus: EventBus | None = None) -> EmailHub:
    hub = EmailHub(settings, contacts=contacts, bus=bus)

    registry.register(Tool(name="list_emails", description="List inbox emails (IMAP). Emits an Email Inbox artifact card in HUD.", parameters={"type":"object","properties":{"folder":{"type":"string","default":"INBOX"},"unread_only":{"type":"boolean","default":True},"limit":{"type":"integer","default":10}},"additionalProperties":False}, handler=hub.list_emails, tier=1))
    registry.register(Tool(name="search_emails", description="Search emails by sender/subject query (IMAP).", parameters={"type":"object","properties":{"query":{"type":"string"},"limit":{"type":"integer","default":10},"folder":{"type":"string","default":"INBOX"}},"required":["query"],"additionalProperties":False}, handler=hub.search_emails, tier=1))
    registry.register(Tool(name="read_email", description="Read one email by IMAP id (plain text extracted).", parameters={"type":"object","properties":{"email_id":{"type":"string"},"folder":{"type":"string","default":"INBOX"}},"required":["email_id"],"additionalProperties":False}, handler=hub.read_email, tier=1))
    registry.register(Tool(name="summarize_inbox", description="Summarize inbox (VIP vs normal) and emit HUD digest card.", parameters={"type":"object","properties":{"unread_only":{"type":"boolean","default":True},"limit":{"type":"integer","default":10},"folder":{"type":"string","default":"INBOX"}},"additionalProperties":False}, handler=hub.summarize_inbox, tier=1))
    registry.register(Tool(name="reply_to_email", description="Reply to an email by id (Tier 2 confirmation required). Shows recipient/subject/body preview.", parameters={"type":"object","properties":{"email_id":{"type":"string"},"body":{"type":"string"},"folder":{"type":"string","default":"INBOX"},"reply_all":{"type":"boolean","default":False}},"required":["email_id","body"],"additionalProperties":False}, handler=hub.reply_to_email, tier=2))
    registry.register(Tool(name="archive_or_mark_email", description="Archive/mark read/unread/delete an email (Tier 2 confirmation).", parameters={"type":"object","properties":{"email_id":{"type":"string"},"action":{"type":"string","enum":["mark_read","mark_unread","archive","delete"],"default":"mark_read"},"folder":{"type":"string","default":"INBOX"}},"required":["email_id"],"additionalProperties":False}, handler=hub.archive_or_mark_email, tier=2))

    # Backward-compatible send_email (keeps name, resolves contacts, supports dry-run)
    registry.register(Tool(name="send_email", description="Send an email via configured SMTP (Tier 2 confirmation required). Resolves contact name/email.", parameters={"type":"object","properties":{"to":{"type":"string"},"subject":{"type":"string"},"body":{"type":"string"}},"required":["to","subject","body"],"additionalProperties":False}, handler=hub.send_email, tier=2))
    return hub
