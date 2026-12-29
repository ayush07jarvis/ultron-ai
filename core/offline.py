from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from typing import Any

import requests

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


def _extract_models(data: dict[str, Any], source: str) -> list[str]:
    entries = data.get('models') if source == 'ollama' else data.get('data')
    models: list[str] = []
    for item in entries or []:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = item.get('name') or item.get('model') or item.get('id')
        else:
            name = None
        if name:
            models.append(str(name))
    return models


def probe_local_llm(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
    """Probe an Ollama or OpenAI-compatible local LLM endpoint and list models."""
    base = (base_url or '').rstrip('/')
    result: dict[str, Any] = {'ok': False, 'running': False, 'url': base_url, 'source': '', 'models': [], 'status': None}
    if not base:
        return result
    attempts = (
        (base + '/api/tags', 'ollama'),
        (base + '/v1/models', 'openai-compatible'),
        (base + '/models', 'openai-compatible'),
    )
    for url, source in attempts:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                status = int(getattr(resp, 'status', 200) or 200)
                if status != 200:
                    result['status'] = status
                    continue
                raw = resp.read()
                data = json.loads(raw.decode('utf-8')) if raw else {}
        except Exception:
            continue
        if not isinstance(data, dict):
            data = {}
        updated = dict(result)
        updated.update({'ok': True, 'running': True, 'source': source, 'models': _extract_models(data, source), 'status': 200})
        return updated
    return result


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
