from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

import requests

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


class ConnectivityMonitor:
    def __init__(self, bus: EventBus | None = None, check_url: str = 'https://www.gstatic.com/generate_204', timeout_seconds: float = 2.0):
        self.bus = bus
        self.check_url = check_url
        self.timeout_seconds = timeout_seconds
        self.mode = 'ONLINE'  # ONLINE | OFFLINE CORE
        self.last_reason = 'startup'
        self.last_check_ts = 0.0
        self._lock = asyncio.Lock()

    async def set_mode(self, mode: str, reason: str = '') -> None:
        mode = 'OFFLINE CORE' if mode == 'OFFLINE CORE' else 'ONLINE'
        changed = mode != self.mode
        self.mode = mode
        self.last_reason = reason or self.last_reason
        if changed and self.bus:
            await self.bus.publish('connectivity_changed', {'mode': self.mode, 'reason': self.last_reason, 'ts': time.time()})
            logger.info('Connectivity mode changed: %s (%s)', self.mode, self.last_reason)

    async def mark_offline(self, reason: str = 'error') -> None:
        await self.set_mode('OFFLINE CORE', reason)

    async def mark_online(self, reason: str = 'recovered') -> None:
        await self.set_mode('ONLINE', reason)

    def check_sync(self) -> bool:
        try:
            r = requests.get(self.check_url, timeout=self.timeout_seconds)
            return 200 <= r.status_code < 500
        except Exception:
            return False

    async def check(self) -> bool:
        ok = await asyncio.to_thread(self.check_sync)
        self.last_check_ts = time.time()
        if ok:
            await self.mark_online('healthcheck')
        else:
            await self.mark_offline('healthcheck')
        return ok

    def is_offline(self) -> bool:
        return self.mode == 'OFFLINE CORE'
