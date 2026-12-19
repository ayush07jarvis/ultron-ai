from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9']+", (text or '').lower()) if len(t) > 1]


def _vec(text: str) -> Counter:
    return Counter(_tokenize(text))


def _cosine(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


class EpisodicMemory:
    def __init__(self, db_path: str | Path = 'data/ultron.db', bus: EventBus | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.bus = bus
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._last_summarized_turn_id = 0
        self._init()

    def _init(self) -> None:
        with self._conn:
            self._conn.execute(
                '''CREATE TABLE IF NOT EXISTS episodic_summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    summary TEXT NOT NULL,
                    preferences_json TEXT DEFAULT '[]',
                    keywords TEXT DEFAULT '',
                    source_turn_ids TEXT DEFAULT '[]'
                )'''
            )

    def _recent_turns(self, memory_store, limit: int = 20) -> list[dict[str, Any]]:
        try:
            return memory_store.recent_turns(limit=limit)
        except Exception:
            return []

    def _extract_preferences(self, texts: list[str]) -> list[str]:
        prefs = []
        for t in texts:
            tl = t.lower().strip()
            m = re.search(r'\b(?:i prefer|i like|my favorite|i want you to|please always|always)\b(.{0,120})', tl)
            if m:
                pref = (m.group(0)).strip(' .,:;')
                if pref and pref not in prefs:
                    prefs.append(pref[:140])
            # remember-style explicit facts are handled elsewhere; keep this light
        return prefs[:5]

    def _make_summary(self, turns: list[dict[str, Any]]) -> str:
        user_msgs = [str(t.get('content') or '').strip() for t in turns if t.get('role') == 'user' and str(t.get('content') or '').strip()]
        asst_msgs = [str(t.get('content') or '').strip() for t in turns if t.get('role') == 'assistant' and str(t.get('content') or '').strip()]
        if not user_msgs:
            return ''
        # Keep concise 2-3 sentences
        first = user_msgs[0]
        last = user_msgs[-1]
        outcome = asst_msgs[-1] if asst_msgs else 'No assistant response recorded.'
        def clip(s: str, n: int = 140) -> str:
            s = re.sub(r'\s+', ' ', s).strip()
            return s if len(s) <= n else s[:n-3] + '...'
        if len(user_msgs) == 1:
            summary = f"User asked: {clip(first)}. ULTRON responded: {clip(outcome)}."
        else:
            summary = f"User started with: {clip(first)}. Then asked: {clip(last)}. ULTRON last responded: {clip(outcome)}."
        # ensure 2-3 sentences max
        parts = [p.strip() for p in re.split(r'(?<=[.!?])\s+', summary) if p.strip()]
        return ' '.join(parts[:3])

    def summarize_and_store(self, memory_store, min_turns: int = 2) -> dict[str, Any] | None:
        turns = self._recent_turns(memory_store, limit=30)
        # use only meaningful turns (ignore empty)
        meaningful = [t for t in turns if str(t.get('content') or '').strip()]
        user_turns = [t for t in meaningful if t.get('role') == 'user']
        if len(user_turns) < min_turns:
            return None
        # avoid re-summarizing same tail
        tail_ids = [str(t.get('created_at','')) + '|' + str(t.get('role','')) + '|' + str(t.get('content',''))[:40] for t in meaningful[-6:]]
        fingerprint = json.dumps(tail_ids, ensure_ascii=False)
        with self._lock:
            row = self._conn.execute('SELECT source_turn_ids FROM episodic_summaries ORDER BY id DESC LIMIT 1').fetchone()
            if row and (row['source_turn_ids'] or '') == fingerprint:
                return None
        summary = self._make_summary(meaningful[-10:])
        if not summary:
            return None
        prefs = self._extract_preferences([str(t.get('content') or '') for t in user_turns])
        keywords = ' '.join(_tokenize(summary))[:1000]
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                'INSERT INTO episodic_summaries(ts, summary, preferences_json, keywords, source_turn_ids) VALUES (?,?,?,?,?)',
                (now, summary, json.dumps(prefs, ensure_ascii=False), keywords, fingerprint)
            )
            eid = int(cur.lastrowid)
        return {'id': eid, 'ts': now, 'summary': summary, 'preferences': prefs}

    def recall(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = (query or '').strip()
        limit = max(1, min(int(limit), 20))
        with self._lock:
            rows = self._conn.execute('SELECT id, ts, summary, preferences_json, keywords FROM episodic_summaries ORDER BY id DESC LIMIT 200').fetchall()
        items = []
        qv = _vec(q)
        qwords = set(_tokenize(q))
        for r in rows:
            d = dict(r)
            try:
                d['preferences'] = json.loads(d.pop('preferences_json') or '[]')
            except Exception:
                d['preferences'] = []
            text = (d.get('summary') or '') + ' ' + (d.get('keywords') or '')
            kw_score = sum(1 for w in qwords if w in set(_tokenize(text))) if qwords else 0
            vec_score = _cosine(qv, _vec(text)) if qwords else 0.0
            d['score'] = round(kw_score * 1.5 + vec_score, 4)
            items.append(d)
        if qwords:
            items = [i for i in items if i['score'] > 0]
            items.sort(key=lambda x: (x['score'], x['ts']), reverse=True)
        else:
            items.sort(key=lambda x: x['ts'], reverse=True)
        return items[:limit]

    async def on_state_changed(self, event: dict[str, Any], memory_store) -> None:
        payload = event.get('payload') or {}
        to = (payload.get('to') or '').upper()
        reason = (payload.get('reason') or '').lower()
        if to != 'IDLE':
            return
        # summarize on standby/timeout/shutdown or normal completion
        if reason not in {'standby', 'window_timeout', 'shutdown', 'fast_lane_done', 'llm_done', 'no_llm', 'error'}:
            return
        try:
            result = self.summarize_and_store(memory_store, min_turns=2)
            if result and self.bus:
                await self.bus.publish('episode_saved', result)
        except Exception as e:
            logger.warning('Episodic summarization failed: %s', e)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
