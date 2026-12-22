from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


class EmailWatcher:
    def __init__(self, email_hub, bus: EventBus | None = None, focus_shield=None, poll_interval_sec: int = 0):
        self.email_hub = email_hub
        self.bus = bus
        self.focus_shield = focus_shield
        self.poll_interval_sec = max(0, int(poll_interval_sec or 0))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: set[str] = set()

    def start(self) -> None:
        if self.poll_interval_sec <= 0:
            logger.info('Email watcher disabled (EMAIL_POLL_INTERVAL_SEC=0)')
            return
        if not self.email_hub or not self.email_hub.configured_imap():
            logger.info('Email watcher disabled (IMAP not configured)')
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='ultron-email-watcher', daemon=True)
        self._thread.start()
        logger.info('Email watcher started (interval=%ss)', self.poll_interval_sec)

    def stop(self) -> None:
        self._stop.set()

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

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception as e:
                logger.warning('Email watcher poll failed: %s', e)
            self._stop.wait(self.poll_interval_sec)

    def _poll_once(self) -> None:
        res = self.email_hub.list_emails(folder='INBOX', unread_only=True, limit=10)
        if not res.get('ok'):
            return
        for item in res.get('emails', []):
            msg_id = str(item.get('id') or '')
            if not msg_id or msg_id in self._seen:
                continue
            self._seen.add(msg_id)
            # keep seen bounded
            if len(self._seen) > 500:
                self._seen = set(list(self._seen)[-250:])
            is_vip = bool(item.get('vip'))
            sender = item.get('from_email') or item.get('from') or 'unknown sender'
            subject = item.get('subject') or '(no subject)'
            text = f"New {'VIP ' if is_vip else ''}email from {sender}: {subject}"
            payload = {'text': text, 'kind': 'email', 'vip': is_vip, 'email': item, 'proactive': True}
            if self.focus_shield and not is_vip:
                try:
                    if self.focus_shield.hold_alert('email', payload):
                        self._publish('proactive_held', {'kind': 'email', 'payload': payload})
                        continue
                except Exception:
                    pass
            self._publish('assistant_text', payload)
            self._publish('artifact', {'kind': 'email_alert', 'title': 'New Email', 'vip': is_vip, 'item': item})
