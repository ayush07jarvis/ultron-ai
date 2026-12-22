from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from typing import Any, Callable

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


def get_idle_seconds() -> float:
    # Windows GetLastInputInfo; fallback 0 on other platforms/errors.
    try:
        import ctypes
        from ctypes import Structure, byref, wintypes

        class LASTINPUTINFO(Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(byref(lii)):
            millis = ctypes.windll.kernel32.GetTickCount() - lii.dwTime
            if millis < 0:
                millis = 0
            return float(millis) / 1000.0
    except Exception:
        return 0.0
    return 0.0


class CallEscalationManager:
    def __init__(self, settings, bus: EventBus | None = None, telephony=None, safety=None):
        self.settings = settings
        self.bus = bus
        self.telephony = telephony
        self.safety = safety
        self._pending: dict[str, dict[str, Any]] = {}  # confirm_id -> verification session
        self._lock = threading.Lock()

    def configured(self) -> bool:
        return bool(getattr(self.settings, "call_verify_enabled", False) and getattr(self.settings, "owner_phone_number", ""))

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self.bus:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish(event_type, payload))
        except RuntimeError:
            try:
                asyncio.run(self.bus.publish(event_type, payload))
            except Exception:
                pass

    def should_escalate_now(self) -> bool:
        try:
            idle = get_idle_seconds()
            return idle >= float(getattr(self.settings, "away_idle_sec", 120) or 120)
        except Exception:
            return False

    def schedule_for_confirmation(self, *, confirm_id: str, action: str, tier: int, preview: dict[str, Any], reason: str = "") -> None:
        if not self.configured():
            return
        delay = float(getattr(self.settings, "call_verify_delay_sec", 25) or 25)
        if self.should_escalate_now():
            delay = min(delay, 3.0)

        def worker():
            # wait for delay; escalate only if still pending
            time.sleep(max(0.5, delay))
            try:
                if not self.safety or not self.safety.is_pending(confirm_id):
                    return
                # if not away at initial check, still escalate after timeout (per spec)
                self.escalate_confirmation(confirm_id=confirm_id, action=action, tier=tier, preview=preview, reason=reason)
            except Exception as e:
                logger.warning("Call escalation failed for %s: %s", confirm_id, e)

        t = threading.Thread(target=worker, daemon=True, name=f"ultron-call-verify-{confirm_id}")
        t.start()

    def escalate_confirmation(self, *, confirm_id: str, action: str, tier: int, preview: dict[str, Any], reason: str = "") -> dict[str, Any]:
        if not self.telephony:
            return {"ok": False, "error": "telephony unavailable"}
        if not self.safety or not self.safety.is_pending(confirm_id):
            return {"ok": False, "error": "confirmation not pending"}
        owner = str(getattr(self.settings, "owner_phone_number", "") or "").strip()
        if not owner:
            return {"ok": False, "error": "OWNER_PHONE_NUMBER not configured"}
        summary = self._summary(action=action, tier=tier, preview=preview, reason=reason)
        session = {
            "confirm_id": confirm_id,
            "action": action,
            "tier": tier,
            "preview": preview,
            "reason": reason,
            "summary": summary,
            "attempts": 0,
            "created_at": time.time(),
            "status": "calling",
        }
        with self._lock:
            self._pending[confirm_id] = session
        self._publish("confirmation_escalated", {"id": confirm_id, "channel": "phone_call", "summary": summary})
        # place call to owner; webhook /webhooks/twilio/verify/{confirm_id}
        base = str(getattr(self.settings, "public_webhook_base_url", "") or "").rstrip("/")
        if getattr(self.settings, "comms_dry_run", False) or not self.telephony.configured():
            # dry-run: do not auto-resolve; just record
            session["status"] = "dry_run"
            return {"ok": True, "dry_run": True, "confirm_id": confirm_id, "summary": summary}
        if not base:
            session["status"] = "error"
            return {"ok": False, "error": "PUBLIC_WEBHOOK_BASE_URL required for live call verification"}
        # use telephony's twilio call primitive
        try:
            url = f"https://api.twilio.com/2010-04-01/Accounts/{self.settings.twilio_account_sid}/Calls.json"
            import requests
            data = {
                "To": owner,
                "From": self.settings.twilio_phone_number,
                "Url": f"{base}/webhooks/twilio/verify/{confirm_id}",
                "Method": "POST",
                "MachineDetection": "Enable",
                "MachineDetectionTimeout": "5",
                "StatusCallback": f"{base}/webhooks/twilio/verify-status/{confirm_id}",
                "StatusCallbackEvent": ["completed"],
                "StatusCallbackMethod": "POST",
            }
            r = requests.post(url, data=data, auth=(self.settings.twilio_account_sid, self.settings.twilio_auth_token), timeout=15)
            if r.status_code >= 300:
                session["status"] = "error"
                return {"ok": False, "error": f"Twilio verify call failed ({r.status_code})"}
            sid = (r.json() or {}).get("sid", "") if r.content else ""
            session["twilio_sid"] = sid
            return {"ok": True, "dry_run": False, "confirm_id": confirm_id, "call_sid": sid}
        except Exception as e:
            session["status"] = "error"
            return {"ok": False, "error": str(e)[:200]}

    def _summary(self, *, action: str, tier: int, preview: dict[str, Any], reason: str = "") -> str:
        # concise, no secrets
        parts = [f"Tier {tier} action {action}."]
        tool = preview.get("tool") or action
        args = preview.get("args") or {}
        if isinstance(args, dict):
            # include safe concise fields
            for k in ["to", "recipient", "subject", "contact_name", "purpose", "number", "email_id", "comment_id", "text", "body", "message"]:
                if k in args and args[k]:
                    v = str(args[k])
                    if len(v) > 80:
                        v = v[:77] + "..."
                    parts.append(f"{k}: {v}.")
                    if len(parts) >= 5:
                        break
        if reason:
            parts.append(f"Reason: {str(reason)[:120]}.")
        return " ".join(parts)[:500]

    def get_session(self, confirm_id: str) -> dict[str, Any] | None:
        with self._lock:
            s = self._pending.get(confirm_id)
            return dict(s) if s else None

    def _set_status(self, confirm_id: str, status: str) -> None:
        with self._lock:
            if confirm_id in self._pending:
                self._pending[confirm_id]["status"] = status

    def build_verify_twiml(self, confirm_id: str, form: dict[str, Any] | None = None) -> str:
        form = form or {}
        # AMD: if machine, hang up and never approve
        amd = (form.get("AnsweredBy") or "").strip().lower()
        if amd.startswith("machine"):
            self._set_status(confirm_id, "machine_rejected")
            return self._twiml("<Say>Verification call ended.</Say><Hangup/>")
        session = self.get_session(confirm_id)
        if not session and self.safety and self.safety.is_pending(confirm_id):
            # create a minimal session if escalation metadata exists on safety side
            meta = self.safety.get_pending_meta(confirm_id) or {}
            session = {
                "confirm_id": confirm_id,
                "action": meta.get("action", ""),
                "tier": meta.get("tier", 2),
                "preview": meta.get("preview", {}),
                "reason": meta.get("reason", ""),
                "summary": self._summary(action=meta.get("action", ""), tier=int(meta.get("tier", 2) or 2), preview=meta.get("preview") or {}, reason=meta.get("reason", "")),
                "attempts": 0,
                "status": "calling",
            }
            with self._lock:
                self._pending[confirm_id] = session
        if not session or not self.safety or not self.safety.is_pending(confirm_id):
            return self._twiml("<Say>No pending Ultron confirmation. Goodbye.</Say><Hangup/>")
        summary = session.get("summary") or "A confirmation is pending."
        prompt = (
            f"Ultron verification. {summary} "
            "Press 1 then enter your PIN to approve. Press 2 to deny. "
            "Or say approve followed by your PIN, or say deny."
        )
        action = f"{str(getattr(self.settings,'public_webhook_base_url','')).rstrip('/')}/webhooks/twilio/verify/{confirm_id}/gather"
        gather = f'<Gather action="{_xml_escape(action)}" input="dtmf speech" timeout="6" numDigits="8" actionOnEmptyResult="true"><Say>{_xml_escape(prompt)}</Say></Gather>'
        return self._twiml(gather + "<Say>No response received. Denying for safety.</Say><Hangup/>")

    def _twiml(self, inner: str) -> str:
        return f"<?xml version=\"1.0\" encoding=\"UTF-8\"?><Response>{inner}</Response>"

    def handle_verify_gather(self, confirm_id: str, form: dict[str, Any]) -> str:
        session = self.get_session(confirm_id)
        if not session and self.safety and self.safety.is_pending(confirm_id):
            self.build_verify_twiml(confirm_id, {})  # ensures session exists
            session = self.get_session(confirm_id)
        if not session or not self.safety or not self.safety.is_pending(confirm_id):
            return self._twiml("<Say>This confirmation is no longer pending. Goodbye.</Say><Hangup/>")
        speech = (form.get("SpeechResult") or "").strip().lower()
        digits = (form.get("Digits") or "").strip()
        pin = str(getattr(self.settings, "ultron_verify_pin", "") or "").strip()
        # deny
        if digits == "2" or "deny" in speech or "cancel" in speech or "no" == speech:
            self.safety.resolve(confirm_id, False, resolved_via="phone_call")
            self._set_status(confirm_id, "denied")
            self._publish("confirmation_resolved", {"id": confirm_id, "approved": False, "resolved_via": "phone_call"})
            return self._twiml("<Say>Denied. Goodbye.</Say><Hangup/>")
        # approve
        approved = False
        if digits.startswith("1") and pin:
            entered = digits[1:]
            approved = (entered == pin)
        elif "approve" in speech and pin:
            # extract digits from speech
            spoken_digits = "".join(ch for ch in speech if ch.isdigit())
            approved = (spoken_digits == pin)
        if approved:
            ok = self.safety.resolve(confirm_id, True, resolved_via="phone_call")
            self._set_status(confirm_id, "approved" if ok else "already_resolved")
            self._publish("confirmation_resolved", {"id": confirm_id, "approved": True, "resolved_via": "phone_call"})
            return self._twiml("<Say>Approved. Ultron will continue.</Say><Hangup/>")
        # wrong pin / unclear
        with self._lock:
            if confirm_id in self._pending:
                self._pending[confirm_id]["attempts"] = int(self._pending[confirm_id].get("attempts", 0)) + 1
                attempts = self._pending[confirm_id]["attempts"]
            else:
                attempts = 2
        if attempts >= 2:
            self.safety.resolve(confirm_id, False, resolved_via="phone_call")
            self._set_status(confirm_id, "denied_bad_pin")
            self._publish("confirmation_resolved", {"id": confirm_id, "approved": False, "resolved_via": "phone_call", "reason": "bad_pin_or_timeout"})
            return self._twiml("<Say>Incorrect verification. Denying for safety. Goodbye.</Say><Hangup/>")
        action = f"{str(getattr(self.settings,'public_webhook_base_url','')).rstrip('/')}/webhooks/twilio/verify/{confirm_id}/gather"
        gather = f'<Gather action="{_xml_escape(action)}" input="dtmf speech" timeout="6" numDigits="8" actionOnEmptyResult="true"><Say>That code was not accepted. Press 1 then your PIN to approve, or press 2 to deny.</Say></Gather>'
        return self._twiml(gather + "<Say>No response. Denying for safety.</Say><Hangup/>")

    def handle_verify_status(self, confirm_id: str, form: dict[str, Any]) -> None:
        # if call completed and still pending (timeout/no input), deny for safety
        status = (form.get("CallStatus") or "").lower()
        if status in {"completed", "busy", "failed", "no-answer", "canceled"}:
            if self.safety and self.safety.is_pending(confirm_id):
                # don't auto-deny if dry-run never called; but live call ended -> deny
                self.safety.resolve(confirm_id, False, resolved_via="phone_call_timeout")
                self._set_status(confirm_id, "timeout_denied")
                self._publish("confirmation_resolved", {"id": confirm_id, "approved": False, "resolved_via": "phone_call_timeout"})


def _xml_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&apos;")
