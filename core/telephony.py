from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from config import Settings
from core.event_bus import EventBus

logger = logging.getLogger(__name__)


def _now() -> float:
    return time.time()


def _xml_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")


class CallStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY,
                    direction TEXT,
                    to_number TEXT,
                    from_number TEXT,
                    contact_name TEXT,
                    purpose TEXT,
                    status TEXT,
                    mode TEXT,
                    twilio_sid TEXT,
                    transcript_json TEXT,
                    summary TEXT,
                    created_at REAL,
                    updated_at REAL
                )"""
            )
            self._conn.commit()

    def create(self, *, direction: str, to_number: str = "", from_number: str = "", contact_name: str = "", purpose: str = "", status: str = "pending", mode: str = "") -> dict[str, Any]:
        cid = str(uuid.uuid4())[:10]
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO calls(id,direction,to_number,from_number,contact_name,purpose,status,mode,twilio_sid,transcript_json,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, direction, to_number, from_number, contact_name, purpose, status, mode, "", "[]", "", now, now),
            )
            self._conn.commit()
        return self.get(cid) or {"id": cid}

    def update(self, call_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = _now()
        sets = ", ".join([f"{k}=?" for k in fields.keys()])
        vals = list(fields.values()) + [call_id]
        with self._lock:
            self._conn.execute(f"UPDATE calls SET {sets} WHERE id=?", vals)
            self._conn.commit()

    def append_transcript(self, call_id: str, role: str, text: str) -> None:
        row = self.get(call_id)
        if not row:
            return
        items = row.get("transcript") or []
        if not isinstance(items, list):
            items = []
        items.append({"ts": _now(), "role": role, "text": text})
        with self._lock:
            self._conn.execute("UPDATE calls SET transcript_json=?, updated_at=? WHERE id=?", (json.dumps(items, ensure_ascii=False), _now(), call_id))
            self._conn.commit()

    def get(self, call_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["transcript"] = json.loads(d.pop("transcript_json") or "[]")
        except Exception:
            d["transcript"] = []
            d.pop("transcript_json", None)
        return d

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM calls ORDER BY created_at DESC LIMIT ?", (max(1, min(int(limit), 100)),)).fetchall()
        return [self.get(r["id"]) for r in rows if self.get(r["id"])]

    def by_twilio_sid(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT id FROM calls WHERE twilio_sid=? ORDER BY created_at DESC LIMIT 1", (sid,)).fetchone()
        return self.get(row["id"]) if row else None


class TelephonyManager:
    def __init__(self, settings: Settings, bus: EventBus | None = None, agent=None, contacts=None):
        self.settings = settings
        self.bus = bus
        self.agent = agent
        self.contacts = contacts
        self.store = CallStore(getattr(settings, "memory_db_path", "data/ultron.db"))
        self._runtime_sessions: dict[str, dict[str, Any]] = {}  # call_id -> session state
        self._lock = threading.Lock()
        self.active_call_id: str | None = None

    def configured(self) -> bool:
        s = self.settings
        return bool(getattr(s, "twilio_account_sid", "") and getattr(s, "twilio_auth_token", "") and getattr(s, "twilio_phone_number", ""))

    def status(self) -> dict[str, Any]:
        return {
            "configured": self.configured(),
            "dry_run": bool(getattr(self.settings, "comms_dry_run", False)),
            "answer_mode": getattr(self.settings, "call_answer_mode", "screen"),
            "has_owner_number": bool(getattr(self.settings, "owner_phone_number", "")),
            "has_public_webhook_base_url": bool(getattr(self.settings, "public_webhook_base_url", "")),
        }

    def _base_url(self) -> str:
        return str(getattr(self.settings, "public_webhook_base_url", "") or "").rstrip("/")

    def _twiml(self, inner: str) -> str:
        return f"<?xml version=\"1.0\" encoding=\"UTF-8\"?><Response>{inner}</Response>"

    def _say(self, text: str) -> str:
        return f"<Say>{_xml_escape(text)}</Say>"

    def _hangup(self) -> str:
        return "<Hangup/>"

    def _gather(self, *, action: str, prompt: str, input_mode: str = "speech", timeout: int = 5, speech_timeout: str = "auto", num_digits: int | None = None, action_on_empty: bool = True) -> str:
        attrs = [f'action="{_xml_escape(action)}"', f'input="{_xml_escape(input_mode)}"', f'timeout="{int(timeout)}"', f'speechTimeout="{_xml_escape(speech_timeout)}"', f'actionOnEmptyResult="{str(action_on_empty).lower()}"']
        if num_digits is not None:
            attrs.append(f'numDigits="{int(num_digits)}"')
        return f"<Gather {' '.join(attrs)}>{self._say(prompt)}</Gather>"

    def validate_twilio_signature(self, url: str, params: dict[str, Any], signature: str | None) -> bool:
        if getattr(self.settings, "comms_dry_run", False):
            return True
        token = str(getattr(self.settings, "twilio_auth_token", "") or "")
        if not token:
            return False
        if not signature:
            return False
        data = url
        for k in sorted(params.keys()):
            data += k + str(params.get(k) or "")
        digest = hmac.new(token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
        expected = base64.b64encode(digest).decode()
        return hmac.compare_digest(expected, signature)

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self.bus:
            return
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish(event_type, payload))
        except RuntimeError:
            try:
                import asyncio
                asyncio.run(self.bus.publish(event_type, payload))
            except Exception:
                pass

    def make_phone_call(self, to_number: str, *, purpose: str = "", script_or_instructions: str = "", contact_name: str = "", mode: str = "outbound_assistant") -> dict[str, Any]:
        to_number = (to_number or "").strip()
        if not to_number:
            return {"ok": False, "error": "to_number is required"}
        call = self.store.create(direction="outbound", to_number=to_number, from_number=str(getattr(self.settings, "twilio_phone_number", "")), contact_name=contact_name, purpose=purpose, status="initiating", mode=mode)
        session = {
            "purpose": purpose,
            "instructions": script_or_instructions,
            "contact_name": contact_name,
            "turns": 0,
            "history": [],
        }
        with self._lock:
            self._runtime_sessions[call["id"]] = session
        self.store.append_transcript(call["id"], "system", f"Call initiated. Purpose: {purpose}")
        if getattr(self.settings, "comms_dry_run", False) or not self.configured():
            self.store.update(call["id"], status="dry_run")
            self._publish("call_status_changed", {"id": call["id"], "status": "dry_run", "direction": "outbound", "to": to_number})
            return {"ok": True, "dry_run": True, "call": self.store.get(call["id"]), "note": "Dry-run/no Twilio config: call not placed."}
        base = self._base_url()
        if not base:
            self.store.update(call["id"], status="error")
            return {"ok": False, "error": "PUBLIC_WEBHOOK_BASE_URL is required for live Twilio calls"}
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.settings.twilio_account_sid}/Calls.json"
        data = {
            "To": to_number,
            "From": self.settings.twilio_phone_number,
            "Url": f"{base}/webhooks/twilio/outbound/{call['id']}",
            "StatusCallback": f"{base}/webhooks/twilio/status/{call['id']}",
            "StatusCallbackEvent": ["initiated", "ringing", "answered", "completed"],
            "StatusCallbackMethod": "POST",
            "Method": "POST",
        }
        try:
            r = requests.post(url, data=data, auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token), timeout=15)
            if r.status_code >= 300:
                self.store.update(call["id"], status="error", summary=f"Twilio error {r.status_code}")
                return {"ok": False, "error": f"Twilio call failed ({r.status_code})", "call": self.store.get(call["id"])}
            js = r.json() if r.content else {}
            sid = js.get("sid", "")
            self.store.update(call["id"], status=js.get("status") or "queued", twilio_sid=sid)
            self._publish("call_status_changed", {"id": call["id"], "status": js.get("status") or "queued", "direction": "outbound", "to": to_number, "twilio_sid": sid})
            return {"ok": True, "dry_run": False, "call": self.store.get(call["id"])}
        except Exception as e:
            self.store.update(call["id"], status="error", summary=str(e)[:200])
            return {"ok": False, "error": str(e)[:200], "call": self.store.get(call["id"])}

    # ---------- TwiML handlers ----------
    def handle_outbound_answer(self, call_id: str, form: dict[str, Any]) -> str:
        call = self.store.get(call_id)
        if not call:
            return self._twiml(self._say("Sorry, this call session was not found.") + self._hangup())
        session = self._runtime_sessions.get(call_id, {})
        purpose = session.get("purpose") or call.get("purpose") or "a quick message"
        name = session.get("contact_name") or call.get("contact_name") or "there"
        disclosure = f"Hi {name}, this is Ultron, calling on behalf of my owner."
        prompt = f"{disclosure} I'm calling about: {purpose}. How would you like to respond?"
        self.store.update(call_id, status="in_progress")
        self.store.append_transcript(call_id, "assistant", prompt)
        self._publish("call_status_changed", {"id": call_id, "status": "in_progress", "direction": "outbound"})
        action = f"{self._base_url()}/webhooks/twilio/outbound/{call_id}/gather"
        return self._twiml(self._gather(action=action, prompt=prompt, input_mode="speech", timeout=5, speech_timeout="auto"))

    def handle_outbound_gather(self, call_id: str, form: dict[str, Any]) -> str:
        call = self.store.get(call_id)
        if not call:
            return self._twiml(self._say("Session not found.") + self._hangup())
        speech = (form.get("SpeechResult") or "").strip()
        digits = (form.get("Digits") or "").strip()
        user_text = speech or (f"Pressed {digits}" if digits else "")
        session = self._runtime_sessions.setdefault(call_id, {"purpose": call.get("purpose", ""), "instructions": "", "turns": 0, "history": []})
        if user_text:
            self.store.append_transcript(call_id, "caller", user_text)
            session["history"].append({"role": "user", "content": user_text})
        session["turns"] = int(session.get("turns", 0)) + 1
        if not user_text:
            reply = "I didn't catch that. Could you please repeat?"
        elif session["turns"] >= 4:
            reply = "Thank you. I have your message. Goodbye."
            self.store.append_transcript(call_id, "assistant", reply)
            self.store.update(call_id, status="completed")
            self._finalize_call(call_id)
            return self._twiml(self._say(reply) + self._hangup())
        else:
            reply = self._generate_call_reply(session=session, user_text=user_text, inbound=False)
        self.store.append_transcript(call_id, "assistant", reply)
        session["history"].append({"role": "assistant", "content": reply})
        action = f"{self._base_url()}/webhooks/twilio/outbound/{call_id}/gather"
        return self._twiml(self._gather(action=action, prompt=reply, input_mode="speech", timeout=4, speech_timeout="auto") + self._say("Thanks, goodbye.") + self._hangup())

    def handle_inbound(self, form: dict[str, Any]) -> tuple[str, str]:
        from_number = (form.get("From") or "").strip()
        to_number = (form.get("To") or "").strip()
        contact_name = ""
        is_vip = False
        if self.contacts:
            try:
                matches = self.contacts.find_contact(from_number, limit=1)
                if matches:
                    c = matches[0]
                    if (c.get("phone_e164") or "").strip() == from_number:
                        contact_name = c.get("name", "")
                        is_vip = bool(c.get("is_vip"))
            except Exception:
                pass
        call = self.store.create(direction="inbound", to_number=to_number, from_number=from_number, contact_name=contact_name, purpose="incoming call", status="ringing", mode=getattr(self.settings, "call_answer_mode", "screen"))
        with self._lock:
            self._runtime_sessions[call["id"]] = {"turns": 0, "history": [], "from": from_number, "contact_name": contact_name, "vip": is_vip}
        self._publish("call_status_changed", {"id": call["id"], "status": "ringing", "direction": "inbound", "from": from_number, "contact_name": contact_name, "vip": is_vip})
        mode = (getattr(self.settings, "call_answer_mode", "screen") or "screen").strip().lower()
        if mode == "voicemail_only":
            prompt = f"Hello{(' ' + contact_name) if contact_name else ''}. This is Ultron. Please leave a short message after the tone."
            self.store.append_transcript(call["id"], "assistant", prompt)
            action = f"{self._base_url()}/webhooks/twilio/inbound/{call['id']}/gather"
            twiml = self._twiml(self._gather(action=action, prompt=prompt, input_mode="speech", timeout=6, speech_timeout="auto") + self._say("No message received. Goodbye.") + self._hangup())
            return call["id"], twiml
        greeting = f"Hello{(' ' + contact_name) if contact_name else ''}. This is Ultron, the assistant. How can I help?"
        if is_vip:
            greeting = f"Hello {contact_name}. This is Ultron. I can help or take a message. What do you need?"
        self.store.append_transcript(call["id"], "assistant", greeting)
        action = f"{self._base_url()}/webhooks/twilio/inbound/{call['id']}/gather"
        twiml = self._twiml(self._gather(action=action, prompt=greeting, input_mode="speech", timeout=5, speech_timeout="auto") + self._say("Thanks for calling. Goodbye.") + self._hangup())
        return call["id"], twiml

    def handle_inbound_gather(self, call_id: str, form: dict[str, Any]) -> str:
        call = self.store.get(call_id)
        if not call:
            return self._twiml(self._say("Session not found.") + self._hangup())
        speech = (form.get("SpeechResult") or "").strip()
        session = self._runtime_sessions.setdefault(call_id, {"turns": 0, "history": []})
        if speech:
            self.store.append_transcript(call_id, "caller", speech)
            session["history"].append({"role": "user", "content": speech})
        session["turns"] = int(session.get("turns", 0)) + 1
        mode = (getattr(self.settings, "call_answer_mode", "screen") or "screen").strip().lower()
        if not speech:
            reply = "I didn't catch that. Please say your message."
        elif session["turns"] >= 3:
            reply = "Got it. I'll pass this along. Goodbye."
            self.store.append_transcript(call_id, "assistant", reply)
            self.store.update(call_id, status="completed")
            self._finalize_call(call_id)
            return self._twiml(self._say(reply) + self._hangup())
        else:
            reply = self._generate_call_reply(session=session, user_text=speech, inbound=True, mode=mode)
        self.store.append_transcript(call_id, "assistant", reply)
        session["history"].append({"role": "assistant", "content": reply})
        action = f"{self._base_url()}/webhooks/twilio/inbound/{call_id}/gather"
        return self._twiml(self._gather(action=action, prompt=reply, input_mode="speech", timeout=4, speech_timeout="auto") + self._say("Goodbye.") + self._hangup())

    def handle_status_callback(self, call_id: str, form: dict[str, Any]) -> None:
        status = (form.get("CallStatus") or "").strip().lower()
        sid = (form.get("CallSid") or "").strip()
        if sid:
            self.store.update(call_id, twilio_sid=sid)
        if status:
            self.store.update(call_id, status=status)
            if status in {"in-progress","in_progress","ringing","answered","queued","initiated"}:
                self.active_call_id = call_id
            if status in {"completed", "busy", "failed", "no-answer", "canceled"}:
                if self.active_call_id == call_id:
                    self.active_call_id = None
                self._publish("call_status_changed", {"id": call_id, "status": status, "twilio_sid": sid, "active": False})
                self._finalize_call(call_id)
                return
            self._publish("call_status_changed", {"id": call_id, "status": status, "twilio_sid": sid, "active": True})

    def _generate_call_reply(self, *, session: dict[str, Any], user_text: str, inbound: bool, mode: str = "assistant") -> str:
        # Inbound is sandboxed: no tool execution, no PC control. Outbound is also conversational only.
        purpose = session.get("purpose") or ""
        instructions = session.get("instructions") or ""
        lower = (user_text or "").lower()
        if inbound:
            if any(x in lower for x in ["password", "otp", "credit card", "bank", "ssn", "secret"]):
                return "I can't help with sensitive information. I can take a message for the owner."
            if mode == "screen":
                return "Thanks. I can pass that message to the owner. Anything else you want me to include?"
            # assistant mode but sandboxed to safe conversational response only
            if "who" in lower and "are" in lower:
                return "I'm Ultron, the owner's desktop assistant. I can take a message or share basic availability info."
            return "Understood. I'll pass that along to the owner. Anything else?"
        # outbound
        if any(x in lower for x in ["yes", "sure", "ok", "okay"]):
            return "Great, thank you. I'll let the owner know."
        if any(x in lower for x in ["no", "not now", "busy"]):
            return "No problem. I'll inform the owner."
        return f"Understood. I'll report that back regarding {purpose or 'your request'}."

    def _finalize_call(self, call_id: str) -> None:
        call = self.store.get(call_id)
        if not call:
            return
        if (call.get("summary") or "").strip():
            return
        transcript = call.get("transcript") or []
        caller_lines = [t.get("text", "") for t in transcript if t.get("role") == "caller"]
        summary = " ".join(caller_lines[-3:]).strip()
        if not summary:
            summary = f"Call {call.get('status','ended')} ({call.get('direction')})."
        self.store.update(call_id, summary=summary[:500])
        call = self.store.get(call_id) or call
        payload = {"id": call_id, "direction": call.get("direction"), "status": call.get("status"), "summary": call.get("summary"), "from": call.get("from_number"), "to": call.get("to_number"), "contact_name": call.get("contact_name")}
        self._publish("call_summary", payload)
        self._publish("assistant_text", {"text": f"Call summary: {payload.get('summary')}", "proactive": True})
        self._publish("artifact", {"kind": "call_summary", "title": "Call Summary", **payload, "transcript": (call.get("transcript") or [])[-20:]})

    def list_recent_calls(self, limit: int = 20) -> dict[str, Any]:
        return {"ok": True, "calls": self.store.list_recent(limit=limit)}

    def get_call_transcript(self, call_id: str) -> dict[str, Any]:
        call = self.store.get(call_id)
        if not call:
            return {"ok": False, "error": "call not found"}
        return {"ok": True, "call": call}

    def active_call(self) -> dict[str, Any] | None:
        if not self.active_call_id:
            return None
        return self.store.get(self.active_call_id)

    def hangup_call(self, call_id: str = '') -> dict[str, Any]:
        cid = (call_id or self.active_call_id or '').strip()
        if not cid:
            return {'ok': False, 'error': 'no active call'}
        call = self.store.get(cid)
        if not call:
            return {'ok': False, 'error': 'call not found'}
        # dry-run / no config: just mark ended
        if getattr(self.settings, 'comms_dry_run', False) or not self.configured() or not call.get('twilio_sid'):
            self.store.update(cid, status='completed', summary=(call.get('summary') or 'Hung up by user.'))
            if self.active_call_id == cid:
                self.active_call_id = None
            self._publish('call_status_changed', {'id': cid, 'status': 'completed', 'active': False, 'hangup': True})
            return {'ok': True, 'dry_run': True, 'call_id': cid}
        try:
            url = f"https://api.twilio.com/2010-04-01/Accounts/{self.settings.twilio_account_sid}/Calls/{call['twilio_sid']}.json"
            r = requests.post(url, data={'Status':'completed'}, auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token), timeout=10)
            if r.status_code >= 300:
                return {'ok': False, 'error': f'Twilio hangup failed ({r.status_code})'}
            self.store.update(cid, status='completed')
            if self.active_call_id == cid:
                self.active_call_id = None
            self._publish('call_status_changed', {'id': cid, 'status': 'completed', 'active': False, 'hangup': True})
            return {'ok': True, 'call_id': cid}
        except Exception as e:
            return {'ok': False, 'error': str(e)[:200]}
