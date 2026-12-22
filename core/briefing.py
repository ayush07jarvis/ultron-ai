from __future__ import annotations

import logging
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


class BriefingManager:
    def __init__(self, db_path: str | Path, bus: EventBus | None = None, enabled: bool = True,
                 reminder_provider=None, mission_store=None, comms_provider=None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.bus = bus
        self.enabled = bool(enabled)
        self.reminder_provider = reminder_provider  # callable -> list[dict]
        self.mission_store = mission_store
        self.comms_provider = comms_provider  # callable -> dict
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        with self._conn:
            self._conn.execute('''CREATE TABLE IF NOT EXISTS briefing_state (
                key TEXT PRIMARY KEY,
                value TEXT
            )''')

    def _today(self) -> str:
        return datetime.now().strftime('%Y-%m-%d')

    def _get_last_date(self) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM briefing_state WHERE key='last_briefing_date'").fetchone()
            return row['value'] if row else None

    def _set_last_date(self, day: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT INTO briefing_state(key,value) VALUES('last_briefing_date',?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (day,))

    def _system_health(self) -> dict[str, Any]:
        try:
            import psutil
            cpu = psutil.cpu_percent(interval=0.05)
            mem = psutil.virtual_memory()
            batt = None
            try:
                b = psutil.sensors_battery()
                if b:
                    batt = {'percent': b.percent, 'plugged': b.power_plugged}
            except Exception:
                batt = None
            return {
                'cpu_percent': cpu,
                'memory_percent': mem.percent,
                'memory_used_gb': round(mem.used / (1024**3), 1),
                'memory_total_gb': round(mem.total / (1024**3), 1),
                'battery': batt,
            }
        except Exception as e:
            return {'error': str(e)}

    def _mission_summary(self) -> dict[str, Any]:
        out = {'paused': [], 'completed_overnight': [], 'pending': []}
        if not self.mission_store:
            return out
        try:
            missions = self.mission_store.list_missions(limit=20)
        except Exception:
            return out
        now = time.time()
        overnight_cut = now - 12 * 3600
        for m in missions:
            st = (m.get('status') or '').lower()
            item = {'id': m.get('id'), 'goal': m.get('goal'), 'status': st}
            if st in {'paused', 'awaiting_approval'}:
                out['paused'].append(item)
            elif st == 'pending':
                out['pending'].append(item)
            elif st == 'completed':
                updated = m.get('updated_at')
                # updated_at is sqlite datetime string; best-effort parse
                try:
                    ts = datetime.strptime(str(updated), '%Y-%m-%d %H:%M:%S').timestamp()
                except Exception:
                    ts = now
                if ts >= overnight_cut:
                    out['completed_overnight'].append(item)
        return out

    def _reminders(self) -> list[dict[str, Any]]:
        if not self.reminder_provider:
            return []
        try:
            items = self.reminder_provider() or []
            return list(items)[:10]
        except Exception:
            return []

    def build_briefing(self) -> dict[str, Any]:
        health = self._system_health()
        missions = self._mission_summary()
        reminders = self._reminders()
        comms = {}
        if self.comms_provider:
            try:
                comms = self.comms_provider() or {}
            except Exception:
                comms = {}
        parts = []
        # greeting/time
        now = datetime.now()
        parts.append(f"Good {self._greeting(now.hour)}. Here is your briefing.")
        # reminders
        if reminders:
            parts.append(f"You have {len(reminders)} reminder{'s' if len(reminders)!=1 else ''}.")
            for r in reminders[:3]:
                parts.append(str(r.get('text') or '').strip()[:80])
        else:
            parts.append("No reminders pending.")
        # missions
        paused = missions.get('paused', [])
        done = missions.get('completed_overnight', [])
        if paused:
            parts.append(f"{len(paused)} mission{'s' if len(paused)!=1 else ''} paused or awaiting approval.")
        if done:
            parts.append(f"{len(done)} mission{'s' if len(done)!=1 else ''} completed recently.")
        if not paused and not done:
            parts.append("No mission updates.")
        # comms highlights (M18)
        comms_spoken = (comms or {}).get('spoken') if isinstance(comms, dict) else None
        if comms_spoken and comms_spoken != 'No new messages across configured channels.':
            parts.append(f"Comms: {comms_spoken}")
        # health
        if 'error' not in health:
            cpu = health.get('cpu_percent')
            mem = health.get('memory_percent')
            batt = health.get('battery')
            health_txt = f"System health: CPU {cpu:.0f} percent, memory {mem:.0f} percent."
            if batt:
                health_txt += f" Battery {int(batt.get('percent', 0))} percent."
            parts.append(health_txt)
        # keep it crisp (~15s)
        text = ' '.join([p for p in parts if p]).strip()
        # hard cap
        if len(text) > 520:
            text = text[:517] + '...'
        return {
            'ok': True,
            'date': self._today(),
            'text': text,
            'reminders': reminders,
            'missions': missions,
            'system_health': health,
            'comms': comms,
        }

    def _greeting(self, hour: int) -> str:
        if hour < 12: return 'morning'
        if hour < 18: return 'afternoon'
        return 'evening'

    async def deliver(self, reason: str = 'manual', mark_date: bool = False) -> dict[str, Any]:
        briefing = self.build_briefing()
        briefing['reason'] = reason
        if mark_date:
            self._set_last_date(self._today())
        if self.bus:
            await self.bus.publish('daily_briefing', briefing)
        return briefing

    async def maybe_deliver_first_wake(self) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        today = self._today()
        if self._get_last_date() == today:
            return None
        return await self.deliver(reason='first_wake', mark_date=True)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
