from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Awaitable

from core.event_bus import EventBus

logger = logging.getLogger(__name__)


class MissionStore:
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
                '''CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    result_text TEXT DEFAULT ''
                )'''
            )
            self._conn.execute(
                '''CREATE TABLE IF NOT EXISTS mission_steps (
                    id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    step_index INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    tool_name TEXT DEFAULT '',
                    tool_args_json TEXT DEFAULT '{}',
                    status TEXT NOT NULL,
                    result_json TEXT DEFAULT '{}',
                    error TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                )'''
            )

    def create_mission(self, goal: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        mission_id = str(uuid.uuid4())[:8]
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                'INSERT INTO missions(id, goal, status, created_at, updated_at, result_text) VALUES (?,?,?,?,?,?)',
                (mission_id, goal, 'pending', now, now, '')
            )
            for i, s in enumerate(steps):
                sid = f"{mission_id}-{i+1}"
                self._conn.execute(
                    '''INSERT INTO mission_steps(id, mission_id, step_index, title, tool_name, tool_args_json, status, result_json, error, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?)''',
                    (sid, mission_id, i, s.get('title') or f'Step {i+1}', s.get('tool_name') or '', json.dumps(s.get('tool_args') or {}, ensure_ascii=False),
                     'pending', '{}', '', now)
                )
        return self.get_mission(mission_id) or {'id': mission_id, 'goal': goal, 'status': 'pending', 'steps': []}

    def update_mission(self, mission_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields['updated_at'] = time.time()
        sets = ', '.join([f"{k}=?" for k in fields.keys()])
        vals = list(fields.values()) + [mission_id]
        with self._lock, self._conn:
            self._conn.execute(f'UPDATE missions SET {sets} WHERE id=?', vals)

    def update_step(self, step_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields['updated_at'] = time.time()
        sets = ', '.join([f"{k}=?" for k in fields.keys()])
        vals = list(fields.values()) + [step_id]
        with self._lock, self._conn:
            self._conn.execute(f'UPDATE mission_steps SET {sets} WHERE id=?', vals)

    def get_mission(self, mission_id: str) -> dict[str, Any] | None:
        with self._lock:
            m = self._conn.execute('SELECT * FROM missions WHERE id=?', (mission_id,)).fetchone()
            if not m:
                return None
            steps = self._conn.execute('SELECT * FROM mission_steps WHERE mission_id=? ORDER BY step_index ASC', (mission_id,)).fetchall()
        md = dict(m)
        md['steps'] = []
        for s in steps:
            sd = dict(s)
            try:
                sd['tool_args'] = json.loads(sd.pop('tool_args_json') or '{}')
            except Exception:
                sd['tool_args'] = {}
            try:
                sd['result'] = json.loads(sd.pop('result_json') or '{}')
            except Exception:
                sd['result'] = {'raw': sd.pop('result_json', '')}
            md['steps'].append(sd)
        return md

    def list_missions(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute('SELECT id FROM missions ORDER BY created_at DESC LIMIT ?', (max(1, min(limit, 100)),)).fetchall()
        return [self.get_mission(r['id']) for r in rows if r['id']]

    def list_unfinished(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM missions WHERE status IN ('pending','running','awaiting_approval') ORDER BY created_at ASC").fetchall()
        return [self.get_mission(r['id']) for r in rows if r['id']]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class MissionManager:
    def __init__(self, store: MissionStore, bus: EventBus, tool_executor: Callable[[str, dict[str, Any]], Awaitable[Any]], tool_tier_lookup: Callable[[str], int], focus_shield=None):
        self.store = store
        self.bus = bus
        self.tool_executor = tool_executor
        self.tool_tier_lookup = tool_tier_lookup
        self.focus_shield = focus_shield
        self._tasks: dict[int, asyncio.Task] = {}
        self._cancel_flags: set[str] = set()
        self._pause_flags: set[str] = set()

    async def _emit(self, mission_id: str) -> dict[str, Any] | None:
        mission = self.store.get_mission(mission_id)
        if mission:
            await self.bus.publish('mission_updated', mission)
            try:
                st = (mission.get('status') or '').lower()
                if st in {'completed', 'failed'} and getattr(self, 'focus_shield', None) and self.focus_shield.is_active():
                    goal = (mission.get('goal') or 'Mission')
                    msg = f"Mission {'completed' if st=='completed' else 'failed'}: {goal}"
                    self.focus_shield.hold_alert('mission_' + st, {'text': msg, 'mission_id': mission_id, 'status': st, 'proactive': True})
                    await self.bus.publish('proactive_held', {'kind': 'mission', 'payload': {'text': msg, 'mission_id': mission_id}})
            except Exception:
                pass
        return mission

    def _plan_steps_fallback(self, goal: str) -> list[dict[str, Any]]:
        g = goal.strip()
        gl = g.lower()
        steps: list[dict[str, Any]] = []
        # simple heuristic planning
        if any(k in gl for k in ['search', 'research', 'find', 'compare', 'look up']):
            query = g
            for prefix in ['research', 'find', 'look up', 'search for', 'search']:
                if gl.startswith(prefix):
                    query = g[len(prefix):].strip(' :') or g
                    break
            steps.append({'title': f'Research: {query[:60]}', 'tool_name': 'web_search', 'tool_args': {'query': query, 'max_results': 5}})
        if any(k in gl for k in ['report', 'write', 'note', 'save', 'summarize', 'summary']):
            # extract filename
            name = 'mission_report.md'
            import re
            m = re.search(r'([\w\- ]+\.md)', g, re.IGNORECASE)
            if m:
                name = m.group(1).strip().replace(' ', '_')
            steps.append({'title': f'Write report {name}', 'tool_name': 'write_note', 'tool_args': {'path': name, 'content': f'# Mission Report\n\nGoal: {g}\n\n(Generated mission report placeholder.)', 'overwrite': True}})
        if not steps:
            # default: gather system context then write note
            steps.append({'title': 'Collect system status', 'tool_name': 'get_system_stats', 'tool_args': {}})
            steps.append({'title': 'Write mission summary note', 'tool_name': 'write_note', 'tool_args': {'path': 'mission_summary.md', 'content': f'# Mission Summary\n\nGoal: {g}\n\nMission completed.', 'overwrite': True}})
        return steps

    async def plan_and_start(self, goal: str, planner: Callable[[str], Awaitable[list[dict[str, Any]]]] | None = None) -> dict[str, Any]:
        steps = []
        if planner:
            try:
                steps = await planner(goal)
            except Exception as e:
                logger.warning('Mission planner failed, using fallback: %s', e)
        if not steps:
            steps = self._plan_steps_fallback(goal)
        # keep only valid dict steps
        cleaned = []
        for s in steps:
            if isinstance(s, dict):
                cleaned.append({
                    'title': str(s.get('title') or 'Step')[:120],
                    'tool_name': str(s.get('tool_name') or ''),
                    'tool_args': s.get('tool_args') if isinstance(s.get('tool_args'), dict) else {}
                })
        if not cleaned:
            cleaned = self._plan_steps_fallback(goal)
        mission = self.store.create_mission(goal, cleaned)
        await self._emit(mission['id'])
        self.start_mission(mission['id'])
        return mission

    def start_mission(self, mission_id: str) -> None:
        if mission_id in self._tasks and not self._tasks[mission_id].done():
            return
        self._cancel_flags.discard(mission_id)
        self._pause_flags.discard(mission_id)
        try:
            loop = asyncio.get_running_loop()
            self._tasks[mission_id] = loop.create_task(self._run_mission(mission_id))
        except RuntimeError:
            # no running loop; run in background thread
            def runner():
                asyncio.run(self._run_mission(mission_id))
            t = threading.Thread(target=runner, daemon=True, name=f'ultron-mission-{mission_id}')
            t.start()

    async def pause_mission(self, mission_id: str) -> dict[str, Any] | None:
        self._pause_flags.add(mission_id)
        self.store.update_mission(mission_id, status='paused')
        return await self._emit(mission_id)

    async def resume_mission(self, mission_id: str) -> dict[str, Any] | None:
        self._pause_flags.discard(mission_id)
        mission = self.store.get_mission(mission_id)
        if not mission:
            return None
        if mission.get('status') in {'completed', 'cancelled'}:
            return mission
        self.store.update_mission(mission_id, status='pending')
        await self._emit(mission_id)
        self.start_mission(mission_id)
        return self.store.get_mission(mission_id)

    async def cancel_mission(self, mission_id: str) -> dict[str, Any] | None:
        self._cancel_flags.add(mission_id)
        self.store.update_mission(mission_id, status='cancelled')
        return await self._emit(mission_id)

    async def _run_mission(self, mission_id: str) -> None:
        try:
            mission = self.store.get_mission(mission_id)
            if not mission:
                return
            self.store.update_mission(mission_id, status='running')
            await self._emit(mission_id)
            for step in mission.get('steps', []):
                mission = self.store.get_mission(mission_id) or {}
                if mission_id in self._cancel_flags or mission.get('status') == 'cancelled':
                    self.store.update_mission(mission_id, status='cancelled')
                    await self._emit(mission_id)
                    return
                if mission_id in self._pause_flags or mission.get('status') == 'paused':
                    return
                if step.get('status') == 'completed':
                    continue
                # refresh step
                cur = self.store.get_mission(mission_id)
                cur_step = next((s for s in (cur or {}).get('steps', []) if s['id'] == step['id']), step)
                if cur_step.get('status') == 'completed':
                    continue
                tool_name = cur_step.get('tool_name') or ''
                tool_args = cur_step.get('tool_args') or {}
                tier = self.tool_tier_lookup(tool_name) if tool_name else 1
                if tier >= 2:
                    self.store.update_step(cur_step['id'], status='awaiting_approval')
                    self.store.update_mission(mission_id, status='awaiting_approval')
                    await self._emit(mission_id)
                else:
                    self.store.update_step(cur_step['id'], status='running')
                    self.store.update_mission(mission_id, status='running')
                    await self._emit(mission_id)

                try:
                    if not tool_name:
                        result = {'ok': True, 'note': 'No tool for step; marked complete.'}
                    else:
                        result = await self.tool_executor(tool_name, tool_args)
                except Exception as e:
                    result = {'error': str(e)}

                # cancelled/paused while waiting
                mission = self.store.get_mission(mission_id) or {}
                if mission_id in self._cancel_flags or mission.get('status') == 'cancelled':
                    self.store.update_step(cur_step['id'], status='cancelled', result_json=json.dumps(result, ensure_ascii=False))
                    self.store.update_mission(mission_id, status='cancelled')
                    await self._emit(mission_id)
                    return
                if mission_id in self._pause_flags or mission.get('status') == 'paused':
                    self.store.update_step(cur_step['id'], status='pending', result_json=json.dumps(result, ensure_ascii=False))
                    await self._emit(mission_id)
                    return

                if isinstance(result, dict) and result.get('cancelled'):
                    self.store.update_step(cur_step['id'], status='cancelled', result_json=json.dumps(result, ensure_ascii=False))
                    self.store.update_mission(mission_id, status='cancelled', result_text='Cancelled by user during confirmation.')
                    await self._emit(mission_id)
                    return

                if isinstance(result, dict) and result.get('error'):
                    self.store.update_step(cur_step['id'], status='failed', result_json=json.dumps(result, ensure_ascii=False), error=str(result.get('error')))
                    self.store.update_mission(mission_id, status='failed', result_text=str(result.get('error')))
                    await self._emit(mission_id)
                    return

                self.store.update_step(cur_step['id'], status='completed', result_json=json.dumps(result, ensure_ascii=False), error='')
                self.store.update_mission(mission_id, status='running')
                await self._emit(mission_id)

            # all done
            mission = self.store.get_mission(mission_id) or {}
            if mission.get('status') not in {'cancelled', 'failed', 'paused'}:
                # summarize
                lines = []
                for s in (mission.get('steps') or []):
                    lines.append(f"- {s.get('title')}: {s.get('status')}")
                self.store.update_mission(mission_id, status='completed', result_text='Mission completed.\n' + '\n'.join(lines))
                await self._emit(mission_id)
        except Exception as e:
            logger.exception('Mission %s failed: %s', mission_id, e)
            try:
                self.store.update_mission(mission_id, status='failed', result_text=str(e))
                await self._emit(mission_id)
            except Exception:
                pass

    async def resume_unfinished(self) -> None:
        for mission in self.store.list_unfinished():
            mid = mission['id']
            status = mission.get('status')
            # interrupted running/awaiting_approval steps should be resumable
            if status in {'running', 'awaiting_approval', 'pending'}:
                self.store.update_mission(mid, status='pending')
                # reset interrupted running step to pending
                for s in mission.get('steps', []):
                    if s.get('status') in {'running', 'awaiting_approval'}:
                        self.store.update_step(s['id'], status='pending')
                await self._emit(mid)
                self.start_mission(mid)
