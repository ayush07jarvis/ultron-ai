from __future__ import annotations

import asyncio
import logging
import smtplib
import threading
import time
import uuid
from email.message import EmailMessage
from typing import Any

from config import Settings
from core.event_bus import EventBus
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class ProductivityManager:
    def __init__(self, settings: Settings, bus: EventBus | None = None, focus_shield=None):
        self.settings = settings
        self.bus = bus
        self.focus_shield = focus_shield
        self._timers: dict[str, threading.Timer] = {}
        self._reminders: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def _publish(self, event_type: str, payload: dict[str, Any]):
        if not self.bus:
            return
        # Focus shield: hold non-urgent proactive alerts
        if self.focus_shield and event_type == 'assistant_text' and payload.get('proactive', True):
            try:
                if self.focus_shield.hold_alert('timer' if 'Timer' in str(payload.get('text','')) else 'reminder', payload):
                    # still emit a silent artifact/state for HUD, but skip spoken alert text
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(self.bus.publish('proactive_held', {'kind': 'productivity', 'payload': payload}))
                    except RuntimeError:
                        pass
                    return
            except Exception:
                pass
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish(event_type, payload))
        except RuntimeError:
            try:
                asyncio.run(self.bus.publish(event_type, payload))
            except Exception:
                pass

    def set_timer(self, seconds: int, label: str = 'Timer') -> dict[str, Any]:
        seconds = max(1, int(seconds))
        timer_id = str(uuid.uuid4())[:8]
        def fire():
            with self._lock:
                self._timers.pop(timer_id, None)
            payload = {'id': timer_id, 'label': label, 'seconds': seconds, 'message': f'Timer done: {label}'}
            self._publish('timer_done', payload)
            self._publish('assistant_text', {'text': f'Timer done: {label}.', 'fast_lane': True})
            logger.info('Timer fired: %s', label)
        t = threading.Timer(seconds, fire)
        t.daemon = True
        with self._lock:
            self._timers[timer_id] = t
        t.start()
        return {'ok': True, 'id': timer_id, 'seconds': seconds, 'label': label}

    def cancel_all_timers(self) -> dict[str, Any]:
        with self._lock:
            count = len(self._timers)
            for t in self._timers.values():
                t.cancel()
            self._timers.clear()
        return {'ok': True, 'cancelled': count}

    def add_reminder(self, text: str, when: str = '') -> dict[str, Any]:
        item = {'id': str(uuid.uuid4())[:8], 'text': text, 'when': when, 'created_at': time.strftime('%Y-%m-%d %H:%M:%S')}
        with self._lock:
            self._reminders.append(item)
        return {'ok': True, 'reminder': item}

    def list_reminders(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._reminders)

    def send_email(self, to: str, subject: str, body: str) -> dict[str, Any]:
        s = self.settings
        if not (s.smtp_host and s.smtp_user and s.smtp_password and s.smtp_from):
            return {'ok': False, 'error': 'SMTP not configured in .env'}
        msg = EmailMessage()
        msg['From'] = s.smtp_from
        msg['To'] = to
        msg['Subject'] = subject
        msg.set_content(body)
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(s.smtp_user, s.smtp_password)
            smtp.send_message(msg)
        return {'ok': True, 'to': to, 'subject': subject}


def register_productivity_tools(registry: ToolRegistry, settings: Settings, bus: EventBus | None = None, focus_shield=None, register_send_email: bool = True) -> ProductivityManager:
    pm = ProductivityManager(settings, bus, focus_shield=focus_shield)

    registry.register(Tool(name='set_timer', description='Set a background timer in seconds.', parameters={'type':'object','properties':{'seconds':{'type':'integer','minimum':1},'label':{'type':'string','default':'Timer'}},'required':['seconds'],'additionalProperties':False}, handler=pm.set_timer, tier=1))
    registry.register(Tool(name='cancel_all_timers', description='Cancel all active timers.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=pm.cancel_all_timers, tier=1))
    registry.register(Tool(name='add_reminder', description='Add a reminder note.', parameters={'type':'object','properties':{'text':{'type':'string'},'when':{'type':'string','default':''}},'required':['text'],'additionalProperties':False}, handler=pm.add_reminder, tier=1))
    registry.register(Tool(name='list_reminders', description='List reminders.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=pm.list_reminders, tier=1))
    if register_send_email:
        registry.register(Tool(name='send_email', description='Send an email via configured SMTP (Tier 2 confirmation required).', parameters={'type':'object','properties':{'to':{'type':'string'},'subject':{'type':'string'},'body':{'type':'string'}},'required':['to','subject','body'],'additionalProperties':False}, handler=pm.send_email, tier=2))
    return pm
