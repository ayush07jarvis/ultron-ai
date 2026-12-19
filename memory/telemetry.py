from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


class TelemetryStore:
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
                '''
                CREATE TABLE IF NOT EXISTS telemetry_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    user_text TEXT,
                    route TEXT,
                    stt_ms REAL DEFAULT 0,
                    llm_ttft_ms REAL DEFAULT 0,
                    tool_exec_ms REAL DEFAULT 0,
                    tts_first_audio_ms REAL DEFAULT 0,
                    total_ms REAL DEFAULT 0,
                    tool_ok INTEGER DEFAULT 1,
                    tool_errors INTEGER DEFAULT 0,
                    meta_json TEXT
                )
                '''
            )

    def record_turn(self, *, user_text: str = '', route: str = '', stt_ms: float = 0, llm_ttft_ms: float = 0,
                    tool_exec_ms: float = 0, tts_first_audio_ms: float = 0, total_ms: float = 0,
                    tool_ok: bool = True, tool_errors: int = 0, meta: dict[str, Any] | None = None) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                '''INSERT INTO telemetry_turns
                   (ts, user_text, route, stt_ms, llm_ttft_ms, tool_exec_ms, tts_first_audio_ms, total_ms, tool_ok, tool_errors, meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (time.time(), user_text, route, float(stt_ms or 0), float(llm_ttft_ms or 0), float(tool_exec_ms or 0),
                 float(tts_first_audio_ms or 0), float(total_ms or 0), 1 if tool_ok else 0, int(tool_errors or 0),
                 json.dumps(meta or {}, ensure_ascii=False))
            )
            return int(cur.lastrowid)

    def update_turn(self, turn_id: int, **fields: Any) -> None:
        if not turn_id:
            return
        allowed = {'stt_ms','llm_ttft_ms','tool_exec_ms','tts_first_audio_ms','total_ms','tool_ok','tool_errors','route','meta_json'}
        sets = []
        vals = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == 'tool_ok':
                v = 1 if v else 0
            sets.append(f"{k}=?")
            vals.append(v)
        if not sets:
            return
        vals.append(int(turn_id))
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE telemetry_turns SET {', '.join(sets)} WHERE id=?", vals)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                '''SELECT id, ts, user_text, route, stt_ms, llm_ttft_ms, tool_exec_ms, tts_first_audio_ms, total_ms, tool_ok, tool_errors, meta_json
                   FROM telemetry_turns ORDER BY id DESC LIMIT ?''',
                (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d['meta'] = json.loads(d.pop('meta_json') or '{}')
            except Exception:
                d['meta'] = {}
            d['tool_ok'] = bool(d.get('tool_ok'))
            out.append(d)
        return out

    def summary(self, limit: int = 20) -> dict[str, Any]:
        rows = self.recent(limit=limit)
        if not rows:
            return {'count': 0, 'avg_total_ms': 0, 'avg_llm_ttft_ms': 0, 'avg_tool_exec_ms': 0}
        n = len(rows)
        return {
            'count': n,
            'avg_total_ms': round(sum(float(r.get('total_ms') or 0) for r in rows) / n, 2),
            'avg_llm_ttft_ms': round(sum(float(r.get('llm_ttft_ms') or 0) for r in rows) / n, 2),
            'avg_tool_exec_ms': round(sum(float(r.get('tool_exec_ms') or 0) for r in rows) / n, 2),
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
