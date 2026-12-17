from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any]], Any]


@dataclass
class Event:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class EventBus:
    """Simple thread/async-safe pub/sub event bus."""

    def __init__(self) -> None:
        self._subs: dict[str, list[EventHandler]] = defaultdict(list)
        self._lock = asyncio.Lock()

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        self._subs[event_type].append(handler)

    def unsubscribe(self, event_type: str, handler: EventHandler) -> None:
        try:
            self._subs[event_type].remove(handler)
        except ValueError:
            pass

    async def publish(self, event_type: str, payload: dict[str, Any] | None = None) -> Event:
        event = Event(type=event_type, payload=payload or {})
        handlers = list(self._subs.get(event_type, [])) + list(self._subs.get('*', []))
        for h in handlers:
            try:
                res = h({'type': event.type, 'payload': event.payload, 'ts': event.ts})
                if asyncio.iscoroutine(res):
                    await res
            except Exception as e:
                logger.exception('Event handler error for %s: %s', event_type, e)
        return event

    def publish_sync(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        """Best-effort sync publish (schedules on running loop if available)."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.publish(event_type, payload))
        except RuntimeError:
            # No running loop; run handlers directly in a temp loop
            asyncio.run(self.publish(event_type, payload))
