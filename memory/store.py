from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class MemoryStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute('''
                CREATE TABLE IF NOT EXISTS facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            ''')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    meta TEXT,
                    created_at TEXT NOT NULL
                )
            ''')
            cur.execute('''
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            ''')
            self._conn.commit()

    def remember_fact(self, key: str, value: str) -> dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                'INSERT INTO facts(key, value, updated_at) VALUES(?,?,?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                (key.strip().lower(), value.strip(), now),
            )
            self._conn.commit()
        return {'key': key.strip().lower(), 'value': value.strip(), 'updated_at': now}

    def recall_facts(self, query: str = '', limit: int = 20) -> list[dict[str, Any]]:
        q = (query or '').strip().lower()
        with self._lock:
            if q:
                like = f'%{q}%'
                rows = self._conn.execute(
                    'SELECT key, value, updated_at FROM facts WHERE key LIKE ? OR value LIKE ? ORDER BY updated_at DESC LIMIT ?',
                    (like, like, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    'SELECT key, value, updated_at FROM facts ORDER BY updated_at DESC LIMIT ?',
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def forget_fact(self, key: str) -> bool:
        k = key.strip().lower()
        with self._lock:
            cur = self._conn.execute('DELETE FROM facts WHERE key = ?', (k,))
            self._conn.commit()
            return cur.rowcount > 0

    def log_turn(self, role: str, content: str, meta: dict[str, Any] | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                'INSERT INTO conversation_turns(role, content, meta, created_at) VALUES(?,?,?,?)',
                (role, content, json.dumps(meta or {}, ensure_ascii=False), now),
            )
            self._conn.commit()

    def recent_turns(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                'SELECT role, content, meta, created_at FROM conversation_turns ORDER BY id DESC LIMIT ?',
                (limit,),
            ).fetchall()
        out = [dict(r) for r in rows]
        out.reverse()
        return out

    def close(self) -> None:
        with self._lock:
            self._conn.close()
