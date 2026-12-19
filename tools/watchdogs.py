from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

import psutil

from core.event_bus import EventBus
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class WatchdogManager:
    def __init__(self, bus: EventBus | None = None, focus_shield=None):
        self.bus = bus
        self.focus_shield = focus_shield
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _publish(self, event_type: str, payload: dict[str, Any]):
        if not self.bus:
            logger.info('Watchdog event %s: %s', event_type, payload)
            return
        # Focus shield: hold non-urgent proactive alerts (watchdogs)
        if self.focus_shield and event_type == 'assistant_text' and payload.get('proactive', True):
            try:
                if self.focus_shield.hold_alert('watchdog', payload):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(self.bus.publish('proactive_held', {'kind': 'watchdog', 'payload': payload}))
                    except RuntimeError:
                        try:
                            asyncio.run(self.bus.publish('proactive_held', {'kind': 'watchdog', 'payload': payload}))
                        except Exception:
                            pass
                    return
            except Exception:
                pass
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish(event_type, payload))
        except RuntimeError:
            # try thread-safe publish via new loop if no loop
            try:
                asyncio.run(self.bus.publish(event_type, payload))
            except Exception:
                pass

    def watch_process_exit(self, process_name: str, poll_seconds: float = 2.0) -> dict[str, Any]:
        name = process_name.strip()
        def run():
            seen = False
            while not self._stop.is_set():
                running = any((p.info.get('name') or '').lower() in {name.lower(), f'{name.lower()}.exe'} for p in psutil.process_iter(['name']))
                if running:
                    seen = True
                elif seen:
                    msg = f'Process exited: {name}'
                    self._publish('assistant_text', {'text': msg, 'fast_lane': True, 'proactive': True})
                    self._publish('artifact', {'kind':'watchdog','watch':'process_exit','process':name,'message':msg})
                    return
                time.sleep(max(0.5, poll_seconds))
        t = threading.Thread(target=run, daemon=True, name=f'watch-proc-{name}')
        t.start()
        self._threads.append(t)
        return {'ok': True, 'watching': name, 'type': 'process_exit'}

    def watch_system_threshold(self, metric: str = 'ram', threshold_percent: int = 85, poll_seconds: float = 5.0) -> dict[str, Any]:
        metric = metric.lower().strip()
        threshold = int(threshold_percent)
        def run():
            while not self._stop.is_set():
                try:
                    value = None
                    if metric == 'ram':
                        value = psutil.virtual_memory().percent
                    elif metric == 'cpu':
                        value = psutil.cpu_percent(interval=0.2)
                    elif metric == 'disk':
                        value = psutil.disk_usage('/').percent
                    if value is not None and value >= threshold:
                        msg = f'Warning: {metric.upper()} usage is {value}%, above {threshold}%.'
                        self._publish('assistant_text', {'text': msg, 'fast_lane': True, 'proactive': True})
                        self._publish('artifact', {'kind':'watchdog','watch':'system_threshold','metric':metric,'value':value,'threshold':threshold,'message':msg})
                        return
                except Exception as e:
                    logger.warning('Watchdog error: %s', e)
                    return
                time.sleep(max(1.0, poll_seconds))
        t = threading.Thread(target=run, daemon=True, name=f'watch-{metric}')
        t.start()
        self._threads.append(t)
        return {'ok': True, 'watching': metric, 'threshold_percent': threshold, 'type': 'system_threshold'}

    def stop_all(self):
        self._stop.set()


def register_watchdog_tools(registry: ToolRegistry, bus: EventBus | None = None, focus_shield=None) -> WatchdogManager:
    wm = WatchdogManager(bus, focus_shield=focus_shield)
    registry.register(Tool(name='watch_process_exit', description='Watch a process and alert when it exits.', parameters={'type':'object','properties':{'process_name':{'type':'string'},'poll_seconds':{'type':'number','default':2.0}},'required':['process_name'],'additionalProperties':False}, handler=wm.watch_process_exit, tier=1))
    registry.register(Tool(name='watch_system_threshold', description='Watch CPU/RAM/Disk and alert when threshold is crossed.', parameters={'type':'object','properties':{'metric':{'type':'string','enum':['cpu','ram','disk'],'default':'ram'},'threshold_percent':{'type':'integer','default':85},'poll_seconds':{'type':'number','default':5.0}},'additionalProperties':False}, handler=wm.watch_system_threshold, tier=1))
    return wm
