from __future__ import annotations

import asyncio
from enum import Enum
from typing import Any

from core.event_bus import EventBus


class AssistantState(str, Enum):
    IDLE = 'IDLE'
    LISTENING = 'LISTENING'
    THINKING = 'THINKING'
    SPEAKING = 'SPEAKING'
    AWAITING_CONFIRMATION = 'AWAITING_CONFIRMATION'


_ALLOWED = {
    AssistantState.IDLE: {AssistantState.LISTENING, AssistantState.THINKING, AssistantState.IDLE},
    AssistantState.LISTENING: {AssistantState.THINKING, AssistantState.IDLE, AssistantState.LISTENING},
    AssistantState.THINKING: {AssistantState.SPEAKING, AssistantState.IDLE, AssistantState.AWAITING_CONFIRMATION, AssistantState.THINKING},
    AssistantState.SPEAKING: {AssistantState.LISTENING, AssistantState.IDLE, AssistantState.THINKING, AssistantState.SPEAKING},
    AssistantState.AWAITING_CONFIRMATION: {AssistantState.THINKING, AssistantState.IDLE, AssistantState.LISTENING},
}


class StateMachine:
    def __init__(self, bus: EventBus | None = None) -> None:
        self._state = AssistantState.IDLE
        self._bus = bus
        self._lock = asyncio.Lock()

    @property
    def state(self) -> AssistantState:
        return self._state

    async def set_state(self, new_state: AssistantState, reason: str = '') -> AssistantState:
        async with self._lock:
            old = self._state
            if new_state == old:
                return old
            allowed = _ALLOWED.get(old, set())
            if new_state not in allowed:
                # be tolerant but log-worthy; force via idle if needed
                # for robustness we allow reset to IDLE always
                if new_state != AssistantState.IDLE:
                    raise ValueError(f'Invalid transition: {old} -> {new_state}')
            self._state = new_state
        if self._bus:
            await self._bus.publish('state_changed', {'from': old.value, 'to': new_state.value, 'reason': reason})
        return new_state

    async def reset(self, reason: str = 'reset') -> AssistantState:
        async with self._lock:
            old = self._state
            self._state = AssistantState.IDLE
        if self._bus and old != AssistantState.IDLE:
            await self._bus.publish('state_changed', {'from': old.value, 'to': AssistantState.IDLE.value, 'reason': reason})
        return self._state
