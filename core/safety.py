from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable

from core.event_bus import EventBus


class RiskTier(IntEnum):
    TIER_1 = 1  # auto
    TIER_2 = 2  # voice/HUD confirmation
    TIER_3 = 3  # HUD only


@dataclass
class ConfirmationRequest:
    id: str
    action: str
    tier: RiskTier
    preview: dict[str, Any]
    reason: str = ''


class ConfirmationDenied(Exception):
    pass


class SafetyGate:
    def __init__(self, bus: EventBus | None = None):
        self.bus = bus
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._counter = 0

    def classify(self, tool_name: str, tier: int = 1) -> RiskTier:
        return RiskTier(tier)

    def requires_confirmation(self, tier: RiskTier) -> bool:
        return tier != RiskTier.TIER_1

    def can_voice_approve(self, tier: RiskTier) -> bool:
        return tier == RiskTier.TIER_2

    async def request_confirmation(self, action: str, tier: RiskTier, preview: dict[str, Any], reason: str = '') -> bool:
        if tier == RiskTier.TIER_1:
            return True
        self._counter += 1
        req_id = f'confirm_{self._counter}'
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[req_id] = fut
        payload = {
            'id': req_id,
            'action': action,
            'tier': int(tier),
            'preview': preview,
            'reason': reason,
            'voice_allowed': self.can_voice_approve(tier),
        }
        if self.bus:
            await self.bus.publish('confirmation_request', payload)
        try:
            return await fut
        finally:
            self._pending.pop(req_id, None)

    def resolve(self, req_id: str, approved: bool) -> bool:
        fut = self._pending.get(req_id)
        if not fut or fut.done():
            return False
        try:
            loop = fut.get_loop()
            if loop.is_running():
                loop.call_soon_threadsafe(fut.set_result, bool(approved))
            else:
                fut.set_result(bool(approved))
        except Exception:
            if not fut.done():
                fut.set_result(bool(approved))
        return True

    def resolve_by_voice(self, text: str) -> bool:
        # resolves oldest pending Tier 2 request
        t = (text or '').strip().lower()
        if t in {'sure', 'yes', 'confirm', 'approve', 'do it'}:
            for req_id, fut in list(self._pending.items()):
                if not fut.done():
                    fut.set_result(True)
                    return True
        if t in {'no', 'cancel', 'deny', 'stop', 'dont'}:
            for req_id, fut in list(self._pending.items()):
                if not fut.done():
                    fut.set_result(False)
                    return True
        return False
