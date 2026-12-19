from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from core.event_bus import EventBus

logger = logging.getLogger(__name__)

SENSITIVE_PROCESSES = {
    '1password', '1password.exe', 'bitwarden', 'bitwarden.exe', 'keepass', 'keepass.exe', 'keepassxc', 'keepassxc.exe',
    'lastpass', 'lastpass.exe', 'dashlane', 'dashlane.exe', 'enpass', 'enpass.exe'
}
SENSITIVE_TITLE_PATTERNS = [
    r'\bincognito\b', r'\binprivate\b', r'\bprivate browsing\b', r'\bpassword\b', r'\bsign[\s-]?in\b', r'\blog[\s-]?in\b',
    r'\bauth\b', r'\b2fa\b', r'\bone[- ]time\b', r'\bbank\b', r'\bbanking\b', r'\bcredit card\b', r'\bcheckout\b', r'\bvault\b'
]
_SENSITIVE_RE = re.compile('|'.join(SENSITIVE_TITLE_PATTERNS), re.IGNORECASE)


def is_sensitive_window(process_name: str = '', title: str = '') -> bool:
    proc = (process_name or '').strip().lower()
    if proc in SENSITIVE_PROCESSES:
        return True
    t = (title or '').strip()
    if not t:
        return False
    return bool(_SENSITIVE_RE.search(t))


def get_active_window_info() -> dict[str, Any]:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value or ''
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ''
        try:
            import psutil
            proc_name = psutil.Process(pid.value).name() or ''
        except Exception:
            proc_name = ''
        return {'title': title, 'process': proc_name, 'pid': int(pid.value)}
    except Exception:
        return {'title': '', 'process': '', 'pid': None}


def sanitize_title(title: str, max_len: int = 120) -> str:
    t = (title or '').strip()
    t = re.sub(r'\s+', ' ', t)
    return t[:max_len]


class PrivacyController:
    def __init__(self, bus: EventBus | None = None):
        self.bus = bus
        self.enabled = False  # False = tracking allowed (normal), True = privacy mode ON
        self._lock = threading.Lock()

    def is_private(self) -> bool:
        with self._lock:
            return bool(self.enabled)

    async def set_privacy_mode(self, enabled: bool, reason: str = '') -> dict[str, Any]:
        with self._lock:
            self.enabled = bool(enabled)
            payload = {'enabled': self.enabled, 'reason': reason}
        if self.bus:
            await self.bus.publish('privacy_mode_changed', payload)
        return payload


class TimelineStore:
    def __init__(self, db_path: str | Path = 'data/ultron.db'):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()

    def _init(self) -> None:
        with self._conn:
            self._conn.execute(
                '''CREATE TABLE IF NOT EXISTS activity_timeline (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    process_name TEXT,
                    window_title TEXT,
                    duration_seconds INTEGER NOT NULL
                )'''
            )

    def record_activity(self, process_name: str, window_title: str, duration_seconds: int, ts: float | None = None) -> None:
        ts = float(ts if ts is not None else time.time())
        with self._lock, self._conn:
            self._conn.execute(
                'INSERT INTO activity_timeline(ts, process_name, window_title, duration_seconds) VALUES (?,?,?,?)',
                (ts, (process_name or '')[:120], sanitize_title(window_title), max(1, int(duration_seconds)))
            )

    def query_recent(self, query_or_minutes: str | int = 60, limit: int = 100) -> list[dict[str, Any]]:
        minutes = 60
        text = ''
        if isinstance(query_or_minutes, int):
            minutes = query_or_minutes
        else:
            s = str(query_or_minutes or '').strip()
            if s.isdigit():
                minutes = int(s)
            else:
                text = s.lower()
                # try extract minutes
                m = re.search(r'(\d+)\s*(m|min|mins|minute|minutes)\b', s)
                h = re.search(r'(\d+)\s*(h|hr|hrs|hour|hours)\b', s)
                if h:
                    minutes = int(h.group(1)) * 60
                elif m:
                    minutes = int(m.group(1))
                else:
                    minutes = 120
        minutes = max(1, min(minutes, 24 * 60))
        cutoff = time.time() - minutes * 60
        with self._lock:
            rows = self._conn.execute(
                'SELECT * FROM activity_timeline WHERE ts >= ? ORDER BY ts DESC LIMIT ?',
                (cutoff, max(1, min(limit, 500)))
            ).fetchall()
        out = [dict(r) for r in rows]
        if text:
            words = [w for w in re.findall(r'[a-z0-9]+', text) if len(w) > 2]
            if words:
                out = [r for r in out if any(w in ((r.get('process_name') or '').lower() + ' ' + (r.get('window_title') or '').lower()) for w in words)]
        return out

    def focus_report(self, hours: int = 8) -> dict[str, Any]:
        hours = max(1, min(int(hours), 24))
        cutoff = time.time() - hours * 3600
        with self._lock:
            rows = self._conn.execute(
                'SELECT process_name, window_title, duration_seconds FROM activity_timeline WHERE ts >= ?',
                (cutoff,)
            ).fetchall()
        by_app: dict[str, int] = {}
        by_title: dict[str, int] = {}
        total = 0
        for r in rows:
            dur = int(r['duration_seconds'] or 0)
            total += dur
            app = (r['process_name'] or 'Unknown')
            title = (r['window_title'] or '(no title)')
            by_app[app] = by_app.get(app, 0) + dur
            by_title[f"{app} — {title}"] = by_title.get(f"{app} — {title}", 0) + dur
        top_apps = sorted(by_app.items(), key=lambda x: x[1], reverse=True)[:10]
        top_windows = sorted(by_title.items(), key=lambda x: x[1], reverse=True)[:10]
        def fmt(secs: int) -> str:
            m, s = divmod(max(0, int(secs)), 60)
            h, m = divmod(m, 60)
            return f"{h}h {m}m" if h else f"{m}m {s}s"
        return {
            'hours': hours,
            'total_seconds': total,
            'total_human': fmt(total),
            'top_apps': [{'name': k, 'seconds': v, 'human': fmt(v)} for k, v in top_apps],
            'top_windows': [{'name': k, 'seconds': v, 'human': fmt(v)} for k, v in top_windows],
        }

    def clear(self) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute('DELETE FROM activity_timeline')
            return int(cur.rowcount or 0)

    def prune(self, retention_hours: int = 24) -> int:
        cutoff = time.time() - max(1, int(retention_hours)) * 3600
        with self._lock, self._conn:
            cur = self._conn.execute('DELETE FROM activity_timeline WHERE ts < ?', (cutoff,))
            return int(cur.rowcount or 0)

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class TimelineSampler:
    def __init__(self, store: TimelineStore, privacy: PrivacyController, interval_seconds: int = 7, retention_hours: int = 24):
        self.store = store
        self.privacy = privacy
        self.interval_seconds = max(3, min(int(interval_seconds), 60))
        self.retention_hours = max(1, int(retention_hours))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name='ultron-timeline')
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.store.prune(self.retention_hours)
                if not self.privacy.is_private():
                    info = get_active_window_info()
                    proc = info.get('process') or ''
                    title = info.get('title') or ''
                    if not is_sensitive_window(proc, title):
                        self.store.record_activity(proc, title, self.interval_seconds)
                    # if sensitive, record nothing
            except Exception as e:
                logger.warning('Timeline sampler error: %s', e)
            self._stop.wait(self.interval_seconds)
