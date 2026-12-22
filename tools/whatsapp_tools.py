from __future__ import annotations

import logging
from typing import Any

import requests

from config import Settings
from core.event_bus import EventBus
from memory.contacts import ContactStore
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class WhatsAppClient:
    def __init__(self, settings: Settings, bus: EventBus | None = None, contacts: ContactStore | None = None, agent=None):
        self.settings = settings
        self.bus = bus
        self.contacts = contacts
        self.agent = agent

    def configured(self) -> bool:
        return bool(getattr(self.settings, 'whatsapp_access_token', '') and getattr(self.settings, 'whatsapp_phone_number_id', ''))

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

    def _resolve_recipient(self, recipient: str) -> dict[str, Any]:
        raw = (recipient or '').strip()
        if not raw:
            return {'ok': False, 'error': 'recipient is required'}
        if self.contacts:
            r = self.contacts.resolve_recipient(raw, channel='whatsapp')
            if r and r.get('address'):
                return {'ok': True, 'to': str(r['address']), 'resolution': r}
            if r and r.get('contact') and not r.get('address'):
                return {'ok': False, 'error': f"Contact '{raw}' has no WhatsApp/phone number", 'resolution': r}
        # raw phone pass-through
        cleaned = raw.replace(' ', '').replace('-', '')
        if cleaned.startswith('+') or cleaned.isdigit():
            return {'ok': True, 'to': cleaned.lstrip('+'), 'resolution': {'match': 'raw', 'address': cleaned}}
        return {'ok': False, 'error': f"Could not resolve '{raw}' to a WhatsApp number"}

    def send_message(self, recipient: str, text: str) -> dict[str, Any]:
        if not (text or '').strip():
            return {'ok': False, 'error': 'text is required'}
        resolved = self._resolve_recipient(recipient)
        if not resolved.get('ok'):
            return resolved
        to = resolved['to']
        preview = {'to': to, 'text': text, 'recipient': recipient, 'resolution': resolved.get('resolution')}
        if getattr(self.settings, 'comms_dry_run', False) or not self.configured():
            return {'ok': True, 'dry_run': True, 'sent': False, 'preview': preview, 'note': 'Dry-run or WhatsApp not configured'}
        url = f"https://graph.facebook.com/v21.0/{self.settings.whatsapp_phone_number_id}/messages"
        headers = {'Authorization': f"Bearer {self.settings.whatsapp_access_token}", 'Content-Type': 'application/json'}
        payload = {'messaging_product': 'whatsapp', 'to': to, 'type': 'text', 'text': {'body': text}}
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=15)
            data = r.json() if r.content else {}
            if r.status_code >= 300:
                return {'ok': False, 'error': f'WhatsApp API error {r.status_code}', 'detail': data}
            return {'ok': True, 'dry_run': False, 'sent': True, 'to': to, 'response': data}
        except Exception as e:
            return {'ok': False, 'error': str(e)[:200]}

    def verify_webhook(self, params: dict[str, Any]) -> tuple[bool, str]:
        mode = params.get('hub.mode')
        token = params.get('hub.verify_token')
        challenge = params.get('hub.challenge', '')
        expected = getattr(self.settings, 'whatsapp_verify_token', '')
        if mode == 'subscribe' and expected and token == expected:
            return True, str(challenge)
        return False, 'forbidden'

    def handle_webhook(self, payload: dict[str, Any]) -> dict[str, Any]:
        # log incoming messages; only OWNER_PHONE_NUMBER may chat with ULTRON
        out = {'ok': True, 'received': 0, 'replied': False}
        try:
            entries = payload.get('entry') or []
            for entry in entries:
                for change in (entry.get('changes') or []):
                    value = change.get('value') or {}
                    messages = value.get('messages') or []
                    for msg in messages:
                        out['received'] += 1
                        frm = str(msg.get('from') or '').strip()
                        body = ''
                        if msg.get('type') == 'text':
                            body = ((msg.get('text') or {}).get('body') or '').strip()
                        self._publish('artifact', {'kind': 'whatsapp_message', 'title': 'WhatsApp Message', 'from': frm, 'body': body})
                        owner = str(getattr(self.settings, 'owner_phone_number', '') or '').replace('+', '').replace(' ', '').replace('-', '')
                        if not owner or frm.replace('+','') != owner:
                            continue
                        if not body or not self.agent:
                            continue
                        # owner-only chat path (like Telegram)
                        try:
                            import asyncio
                            # run agent and reply
                            async def _reply():
                                resp = await self.agent.handle_text(body)
                                text = getattr(resp, 'text', None) or (resp.get('text') if isinstance(resp, dict) else str(resp))
                                self.send_message(frm, str(text)[:1000])
                            try:
                                loop = asyncio.get_running_loop()
                                loop.create_task(_reply())
                            except RuntimeError:
                                asyncio.run(_reply())
                            out['replied'] = True
                        except Exception as e:
                            logger.warning('WhatsApp owner reply failed: %s', e)
        except Exception as e:
            logger.warning('WhatsApp webhook handling failed: %s', e)
            return {'ok': False, 'error': str(e)[:200]}
        return out


def register_whatsapp_tools(registry: ToolRegistry, settings: Settings, bus: EventBus | None = None, contacts: ContactStore | None = None, agent=None) -> WhatsAppClient:
    wa = WhatsAppClient(settings, bus=bus, contacts=contacts, agent=agent)
    registry.register(Tool(name='whatsapp_send_message', description='Send a WhatsApp message via official Meta WhatsApp Cloud API (Tier 2 confirmation required).', parameters={'type':'object','properties':{'recipient':{'type':'string'},'text':{'type':'string'}},'required':['recipient','text'],'additionalProperties':False}, handler=wa.send_message, tier=2))
    return wa
