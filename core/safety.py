from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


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
    def __init__(self, bus: EventBus | None = None, escalation=None):
        self.bus = bus
        self.escalation = escalation
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def set_escalation(self, escalation) -> None:
        self.escalation = escalation

    def classify(self, tool_name: str, tier: int = 1) -> RiskTier:
        return RiskTier(tier)

    def requires_confirmation(self, tier: RiskTier) -> bool:
        return tier != RiskTier.TIER_1

    def can_voice_approve(self, tier: RiskTier) -> bool:
        return tier == RiskTier.TIER_2

    def is_pending(self, req_id: str) -> bool:
        fut = self._pending.get(req_id)
        return bool(fut and not fut.done())

    def pending_ids(self) -> list[str]:
        return [k for k, v in self._pending.items() if not v.done()]

    async def request_confirmation(self, action: str, tier: RiskTier, preview: dict[str, Any], reason: str = '') -> bool:
        if tier == RiskTier.TIER_1:
            return True
        self._counter += 1
        req_id = f'confirm_{self._counter}'
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending[req_id] = fut
        self._meta[req_id] = {'action': action, 'tier': int(tier), 'preview': preview, 'reason': reason, 'resolved_via': None}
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
        # Milestone 16: optional phone-call escalation (HUD+Telegram already see confirmation_request)
        if self.escalation is not None:
            try:
                self.escalation.schedule_for_confirmation(confirm_id=req_id, action=action, tier=int(tier), preview=preview, reason=reason)
            except Exception as e:
                logger.warning('Failed to schedule call escalation: %s', e)
        try:
            return await fut
        finally:
            self._pending.pop(req_id, None)
            # keep meta briefly? remove to avoid leak
            self._meta.pop(req_id, None)

    def resolve(self, req_id: str, approved: bool, resolved_via: str = 'hud') -> bool:
        fut = self._pending.get(req_id)
        if not fut or fut.done():
            return False
        meta = self._meta.get(req_id)
        # atomic claim to prevent double-resolve races across threads/loop callbacks
        if meta is not None:
            if meta.get('_claimed'):
                return False
            meta['_claimed'] = True
            meta['resolved_via'] = resolved_via
            meta['approved'] = bool(approved)
        def _set():
            if not fut.done():
                try:
                    fut.set_result(bool(approved))
                except Exception:
                    pass
        try:
            loop = fut.get_loop()
            if loop.is_running():
                loop.call_soon_threadsafe(_set)
            else:
                _set()
        except Exception:
            _set()
        # publish resolution event (best-effort)
        if self.bus:
            try:
                payload = {'id': req_id, 'approved': bool(approved), 'resolved_via': resolved_via}
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self.bus.publish('confirmation_resolved', payload))
                except RuntimeError:
                    asyncio.run(self.bus.publish('confirmation_resolved', payload))
            except Exception:
                pass
        return True

    def resolve_by_voice(self, text: str, resolved_via: str = 'voice') -> bool:
        # resolves oldest pending Tier 2 request
        t = (text or '').strip().lower()
        if t in {'sure', 'yes', 'confirm', 'approve', 'do it'}:
            for req_id, fut in list(self._pending.items()):
                if not fut.done() and self._meta.get(req_id, {}).get('tier') == 2:
                    return self.resolve(req_id, True, resolved_via=resolved_via)
            # fallback any pending
            for req_id, fut in list(self._pending.items()):
                if not fut.done():
                    return self.resolve(req_id, True, resolved_via=resolved_via)
        if t in {'no', 'cancel', 'deny', 'stop', 'dont'}:
            for req_id, fut in list(self._pending.items()):
                if not fut.done():
                    return self.resolve(req_id, False, resolved_via=resolved_via)
        return False

    def get_pending_meta(self, req_id: str) -> dict[str, Any] | None:
        m = self._meta.get(req_id)
        return dict(m) if m else None
