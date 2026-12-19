from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from core.event_bus import EventBus

logger = logging.getLogger(__name__)

DEFAULT_CALL_PROCESSES = {
    'zoom', 'zoom.exe', 'teams', 'ms-teams.exe', 'teams.exe',
    'discord', 'discord.exe', 'slack', 'slack.exe',
    'obs64.exe', 'obs32.exe', 'obs.exe',
    'webex', 'webex.exe', 'skype', 'skype.exe',
}


def _foreground_fullscreen() -> bool:
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        # ignore desktop/shell windows
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        sm_x = user32.GetSystemMetrics(0)
        sm_y = user32.GetSystemMetrics(1)
        # fullscreen-ish (allow small border variance)
        return w >= sm_x - 20 and h >= sm_y - 20
    except Exception:
        return False


def _call_process_running(configured: set[str]) -> str | None:
    try:
        import psutil
        names = {n.lower() for n in configured}
        for p in psutil.process_iter(['name']):
            n = (p.info.get('name') or '').lower()
            if n in names:
                return n
    except Exception:
        return None
    return None


class FocusShield:
    def __init__(self, bus: EventBus | None = None, enabled: bool = True, call_processes: list[str] | None = None,
                 on_digest: Callable[[dict[str, Any]], Any] | None = None):
        self.bus = bus
        self.enabled = bool(enabled)
        self.call_processes = {p.lower() for p in (call_processes or DEFAULT_CALL_PROCESSES)}
        self.on_digest = on_digest
        self._manual_dnd = False
        self._auto_active = False
        self._auto_reason = ''
        self._lock = threading.Lock()
        self._queue: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_active = False

    @property
    def manual_dnd(self) -> bool:
        with self._lock:
            return self._manual_dnd

    def is_active(self) -> bool:
        with self._lock:
            return bool(self.enabled and (self._manual_dnd or self._auto_active))

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                'enabled': self.enabled,
                'active': bool(self.enabled and (self._manual_dnd or self._auto_active)),
                'manual_dnd': self._manual_dnd,
                'auto_active': self._auto_active,
                'reason': ('manual_dnd' if self._manual_dnd else self._auto_reason) if (self._manual_dnd or self._auto_active) else '',
                'queued': len(self._queue),
            }

    def _emit_changed(self, extra: dict[str, Any] | None = None) -> None:
        if not self.bus:
            return
        payload = self.status()
        if extra:
            payload.update(extra)
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish('focus_shield_changed', payload))
        except RuntimeError:
            try:
                asyncio.run(self.bus.publish('focus_shield_changed', payload))
            except Exception:
                pass

    def set_manual_dnd(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._manual_dnd = bool(enabled)
        self._emit_changed()
        if not self.is_active():
            self._drain_and_emit()
        return self.status()

    def toggle_manual_dnd(self) -> dict[str, Any]:
        return self.set_manual_dnd(not self.manual_dnd)

    def hold_alert(self, kind: str, payload: dict[str, Any]) -> bool:
        """Return True if alert was held/queued."""
        if not self.is_active():
            return False
        item = {'kind': kind, 'payload': payload, 'ts': time.time()}
        with self._lock:
            self._queue.append(item)
            # cap
            if len(self._queue) > 50:
                self._queue = self._queue[-50:]
        self._emit_changed()
        return True

    def _drain_and_emit(self) -> None:
        with self._lock:
            items = list(self._queue)
            self._queue.clear()
        if not items:
            return
        digest = self._build_digest(items)
        if self.bus:
            try:
                import asyncio
                loop = asyncio.get_running_loop()
                loop.create_task(self.bus.publish('catch_up_digest', digest))
                loop.create_task(self.bus.publish('assistant_text', {'text': digest['summary'], 'fast_lane': True, 'proactive': True, 'digest': True}))
            except RuntimeError:
                try:
                    asyncio.run(self.bus.publish('catch_up_digest', digest))
                except Exception:
                    pass
        if self.on_digest:
            try:
                self.on_digest(digest)
            except Exception:
                pass

    def _build_digest(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        counts: dict[str, int] = {}
        lines: list[str] = []
        for it in items[-8:]:
            kind = it.get('kind', 'alert')
            counts[kind] = counts.get(kind, 0) + 1
            p = it.get('payload') or {}
            text = p.get('text') or p.get('message') or p.get('goal') or kind
            lines.append(f"- {text}")
        parts = [f"{v} {k.replace('_',' ')}" for k, v in counts.items()]
        summary = f"Catch-up: {'; '.join(parts)}." if parts else "Catch-up: no queued alerts."
        return {'summary': summary, 'count': len(items), 'items': items[-20:], 'lines': lines[:8], 'text': summary + ("\n" + "\n".join(lines[:5]) if lines else '')}

    def start(self) -> None:
        if not self.enabled:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name='ultron-focus-shield')
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                reason = ''
                active = False
                proc = _call_process_running(self.call_processes)
                if proc:
                    active = True
                    reason = f'call/app:{proc}'
                elif _foreground_fullscreen():
                    active = True
                    reason = 'fullscreen'
                changed = False
                was_active = False
                with self._lock:
                    was_active = bool(self._manual_dnd or self._auto_active)
                    if self._auto_active != active or self._auto_reason != reason:
                        self._auto_active = active
                        self._auto_reason = reason
                        changed = True
                    now_active = bool(self._manual_dnd or self._auto_active)
                if changed:
                    self._emit_changed()
                    if was_active and not now_active:
                        self._drain_and_emit()
            except Exception as e:
                logger.warning('Focus shield check failed: %s', e)
            self._stop.wait(5.0)
