from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from config import Settings
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from core.safety import SafetyGate, RiskTier
from core.offline import ConnectivityMonitor
from memory.telemetry import TelemetryStore

logger = logging.getLogger(__name__)


@dataclass
class AgentResponse:
    text: str
    tool_calls: list[dict[str, Any]]
    fast_lane: bool = False
    route: str = 'cloud'


class Agent:
    def __init__(self, settings: Settings, bus: EventBus, state: StateMachine, registry: ToolRegistry, memory: MemoryStore, safety: SafetyGate | None = None):
        self.settings = settings
        self.bus = bus
        self.state = state
        self.registry = registry
        self.memory = memory
        self.safety = safety
        self._client = None
        self._ollama_client = None
        self.telemetry = TelemetryStore(getattr(settings, 'memory_db_path', 'data/ultron.db'))
        self.connectivity = ConnectivityMonitor(
            bus=bus,
            check_url=getattr(settings, 'offline_check_url', 'https://www.gstatic.com/generate_204'),
            timeout_seconds=float(getattr(settings, 'offline_check_timeout_seconds', 2.0)),
        )
        self._last_recovery_check = 0.0
        self.last_telemetry_id: int | None = None
        self.last_stt_ms: float = 0.0

    def _llm_timeout(self) -> float:
        try:
            return max(5.0, float(getattr(self.settings, 'llm_timeout_seconds', 15.0) or 15.0))
        except Exception:
            return 15.0

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        if not self.settings.llm_api_key:
            return None
        try:
            from openai import OpenAI
            kwargs = {
                'api_key': self.settings.llm_api_key,
                'timeout': self._llm_timeout(),
                'max_retries': 0,
            }
            if self.settings.llm_base_url:
                kwargs['base_url'] = self.settings.llm_base_url
            self._client = OpenAI(**kwargs)
            return self._client
        except Exception as e:
            logger.warning('LLM client unavailable: %s', e)
            return None

    def _ensure_ollama_client(self):
        if self._ollama_client is not None:
            return self._ollama_client
        try:
            from openai import OpenAI
            base = (getattr(self.settings, 'ollama_base_url', '') or 'http://127.0.0.1:11434').rstrip('/')
            # Ollama OpenAI-compatible endpoint
            kwargs = {'api_key': 'ollama', 'base_url': base + '/v1', 'timeout': self._llm_timeout(), 'max_retries': 0}
            self._ollama_client = OpenAI(**kwargs)
            return self._ollama_client
        except Exception as e:
            logger.warning('Ollama client unavailable: %s', e)
            return None

    async def _maybe_recover_connectivity(self) -> None:
        if not self.connectivity.is_offline():
            return
        now = time.time()
        if now - self._last_recovery_check < 20:
            return
        self._last_recovery_check = now
        await self.connectivity.check()

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> Any:
        tool = self.registry.get(name)
        if not tool:
            return {'error': f'Unknown tool: {name}'}
        # Pre-validate protocol forge steps before confirmation so bad protocols don't get approved/saved.
        if name in {'create_protocol', 'update_protocol'} and isinstance(args, dict):
            steps = args.get('steps')
            if steps is not None:
                pm = getattr(self, 'protocol_manager', None)
                if pm and hasattr(pm, 'validate_steps'):
                    v = pm.validate_steps(steps)
                    if not v.get('ok'):
                        return {'ok': False, 'error': v.get('error', 'Invalid protocol steps'), 'unknown_tools': v.get('unknown_tools', [])}
        tier = self.safety.classify(name, tool.tier) if self.safety else RiskTier(tool.tier)
        if self.safety and self.safety.requires_confirmation(tier):
            preview = {'tool': name, 'args': args, 'tier': int(tier)}
            if name in {'create_protocol', 'update_protocol', 'delete_protocol'}:
                preview['protocol_json'] = args
            approved = await self.safety.request_confirmation(
                action=name,
                tier=tier,
                preview=preview,
                reason=f'Tool {name} requires Tier {int(tier)} confirmation.',
            )
            if not approved:
                return {'cancelled': True, 'tool': name}
        result = self.registry.execute(name, args)
        if hasattr(result, '__await__'):
            result = await result
        return result

    # ---------------- fast lane ----------------
    def fast_lane(self, text: str) -> AgentResponse | None:
        import re as _re
        raw = (text or '').strip().lower()
        t = _re.sub(r'[^a-z0-9\s]', ' ', raw).strip()
        t = _re.sub(r'\s+', ' ', t)
        if not t:
            return None

        if t in {'standby', 'go to standby', 'go stand by', 'sleep', 'stop listening', 'go to sleep'}:
            return AgentResponse(text='Standing by.', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'do not disturb', 'dnd on', 'enable do not disturb', 'focus shield on', 'enable focus shield'}:
            fs = getattr(self, 'focus_shield', None)
            if fs:
                st = fs.set_manual_dnd(True)
                return AgentResponse(text='Focus shield enabled. Non-urgent alerts will be held.', tool_calls=[], fast_lane=True, route='fast_local')
            return AgentResponse(text='Focus shield is not available.', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'dnd off', 'disable do not disturb', 'focus shield off', 'disable focus shield', 'turn off do not disturb'}:
            fs = getattr(self, 'focus_shield', None)
            if fs:
                st = fs.set_manual_dnd(False)
                return AgentResponse(text='Focus shield disabled. Held alerts will be delivered.', tool_calls=[], fast_lane=True, route='fast_local')
            return AgentResponse(text='Focus shield is not available.', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'daily briefing', 'give me my daily briefing', 'morning briefing', 'briefing'}:
            briefing = getattr(self, 'briefing', None)
            if briefing:
                try:
                    import asyncio as _a
                    # schedule delivery; return immediate placeholder (actual text spoken via event/tool in UI/voice)
                    # but fast lane expects sync return; we'll build synchronously
                    b = briefing.build_briefing()
                    try:
                        # mark delivered and publish
                        briefing._set_last_date(briefing._today())
                        if self.bus:
                            _a.create_task(self.bus.publish('daily_briefing', {**b, 'reason':'manual'}))
                    except Exception:
                        pass
                    return AgentResponse(text=b.get('text','Briefing unavailable.'), tool_calls=[{'name':'daily_briefing','args':{},'result':b}], fast_lane=True, route='fast_local')
                except Exception:
                    pass
            return AgentResponse(text='Daily briefing is not available.', tool_calls=[], fast_lane=True, route='fast_local')

        import re as _re
        if t in {'privacy mode', 'enable privacy mode', 'privacy on'} or ('privacy mode' in t and any(w in t for w in ['on','enable','use','start','turn'])):
            pc = getattr(self, 'privacy_controller', None)
            if pc:
                try:
                    import asyncio as _a
                    try:
                        _a.get_running_loop()
                        _a.create_task(pc.set_privacy_mode(True, reason='voice_command'))
                    except RuntimeError:
                        _a.run(pc.set_privacy_mode(True, reason='voice_command'))
                except Exception:
                    pass
            return AgentResponse(text='Privacy mode enabled. Timeline and screen capture are paused.', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'resume tracking', 'disable privacy mode', 'privacy off'} or ('privacy mode' in t and any(w in t for w in ['off','disable','stop'])) or t.startswith('resume tracking'):
            pc = getattr(self, 'privacy_controller', None)
            if pc:
                try:
                    import asyncio as _a
                    try:
                        _a.get_running_loop()
                        _a.create_task(pc.set_privacy_mode(False, reason='voice_command'))
                    except RuntimeError:
                        _a.run(pc.set_privacy_mode(False, reason='voice_command'))
                except Exception:
                    pass
            return AgentResponse(text='Privacy mode disabled. Tracking resumed.', tool_calls=[], fast_lane=True, route='fast_local')

        t_clean = _re.sub(r'[^a-z0-9\s]', ' ', t).strip()
        t_clean = _re.sub(r'\s+', ' ', t_clean)
        m = _re.match(r'^(?:show\s+)?focus report(?:\s+for\s+(\d+)\s*(?:hours|hour|hrs|h))?$', t_clean)
        if m:
            hours = int(m.group(1) or 8)
            try:
                ts = getattr(self, 'timeline_store', None)
                if ts:
                    report = ts.focus_report(hours=hours)
                    top = report.get('top_apps', [])[:3]
                    if top:
                        parts = ', '.join([f"{x['name']} {x['human']}" for x in top])
                        msg = f"Focus report for last {hours} hours. Total {report.get('total_human','0m')}. Top apps: {parts}."
                    else:
                        msg = f"No activity recorded in the last {hours} hours."
                    return AgentResponse(text=msg, tool_calls=[{'name':'focus_report','args':{'hours':hours},'result':{'report':report}}], fast_lane=True, route='fast_local')
            except Exception:
                pass
            return AgentResponse(text='Focus report is not available right now.', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'time', 'what time is it', 'what s the time', 'whats the time', 'what is the time', 'current time', 'time now', 'what time is it now', 'tell me the time', 'date', 'what s the date', 'whats the date', 'what is the date', 'what day is it', 'what day is today', "today's date", 'todays date'}:
            res = self.registry.execute('get_current_time')
            if 'time' in t and 'date' not in t:
                msg = f"It is {res['time']} on {res['day']}, {res['date']}."
            elif 'date' in t or 'day' in t:
                msg = f"Today is {res['day']}, {res['date']}."
            else:
                msg = f"It is {res['time']} on {res['day']}, {res['date']}."
            return AgentResponse(text=msg, tool_calls=[{'name':'get_current_time','args':{},'result':res}], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})%?$', t)
        if m:
            level = max(0, min(100, int(m.group(1))))
            try:
                res = self.registry.execute('set_volume', {'level': level})
                return AgentResponse(text=f'Volume set to {level} percent.', tool_calls=[{'name':'set_volume','args':{'level':level},'result':res}], fast_lane=True, route='fast_local')
            except Exception:
                return AgentResponse(text=f'Volume set to {level}% (local control not available).', tool_calls=[], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})%?$', t)
        if m:
            level = max(0, min(100, int(m.group(1))))
            try:
                res = self.registry.execute('set_brightness', {'level': level})
                return AgentResponse(text=f'Brightness set to {level} percent.', tool_calls=[{'name':'set_brightness','args':{'level':level},'result':res}], fast_lane=True, route='fast_local')
            except Exception:
                return AgentResponse(text=f'Brightness set to {level}% (local control not available).', tool_calls=[], fast_lane=True, route='fast_local')

        if t in {'cancel timer', 'cancel timers', 'cancel all timers'}:
            try:
                res = self.registry.execute('cancel_all_timers')
                return AgentResponse(text='All timers cancelled.', tool_calls=[{'name':'cancel_all_timers','args':{},'result':res}], fast_lane=True, route='fast_local')
            except Exception:
                return AgentResponse(text='No timers to cancel.', tool_calls=[], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^(?:open|launch|start)\s+([a-z0-9 ._-]+)$', t)
        if m:
            app = m.group(1).strip()
            try:
                res = self.registry.execute('open_application', {'name': app})
                return AgentResponse(text=f"Opening {app}.", tool_calls=[{'name':'open_application','args':{'name':app},'result':res}], fast_lane=True, route='fast_local')
            except Exception:
                return AgentResponse(text=f'App launch for "{app}" is not available.', tool_calls=[], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^remember\s+([a-z0-9_\- ]+)\s+is\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            key, value = m.group(1).strip(), m.group(2).strip()
            res = self.registry.execute('remember_fact', {'key': key, 'value': value})
            return AgentResponse(text=f"Remembered {res['key']}.", tool_calls=[{'name':'remember_fact','args':{'key':key,'value':value},'result':res}], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^(?:recall|what do you remember about)\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            query = m.group(1).strip()
            res = self.registry.execute('recall_facts', {'query': query, 'limit': 10})
            if not res:
                msg = f"I don't have any facts matching '{query}'."
            else:
                parts = [f"{r['key']}: {r['value']}" for r in res[:5]]
                msg = 'Here is what I remember: ' + '; '.join(parts)
            return AgentResponse(text=msg, tool_calls=[{'name':'recall_facts','args':{'query':query,'limit':10},'result':res}], fast_lane=True, route='fast_local')

        m = __import__('re').match(r'^(?:forget|delete fact)\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            key = m.group(1).strip()
            res = self.registry.execute('forget_fact', {'key': key})
            msg = f"Forgot {key}." if res.get('deleted') else f"I couldn't find a fact named '{key}'."
            return AgentResponse(text=msg, tool_calls=[{'name':'forget_fact','args':{'key':key},'result':res}], fast_lane=True, route='fast_local')

        if t in {'system stats', 'stats', 'system status'}:
            res = self.registry.execute('get_system_stats')
            msg = f"CPU {res['cpu_percent']}%. RAM {res['ram_percent']}%. Disk {res['disk_percent']}%."
            return AgentResponse(text=msg, tool_calls=[{'name':'get_system_stats','args':{},'result':res}], fast_lane=True, route='fast_local')

        return None

    # ---------------- LLM loop ----------------
    def _system_prompt(self) -> str:
        facts = self.memory.recall_facts('', limit=6)
        facts_text = '\n'.join([f"- {f['key']}: {f['value']}" for f in facts]) or '- none'
        return (
            f"You are {self.settings.assistant_name}, a concise JARVIS-style desktop assistant. "
            "Reply in 1-3 short spoken-style sentences. Use tools when needed. "
            "If a request is destructive or unclear, ask for confirmation.\n\n"
            f"Known facts:\n{facts_text}"
        )

    def _record_telemetry(self, **kwargs) -> None:
        try:
            # attach last STT measurement if present
            if 'stt_ms' not in kwargs:
                kwargs['stt_ms'] = float(getattr(self, 'last_stt_ms', 0.0) or 0.0)
            self.last_telemetry_id = self.telemetry.record_turn(**kwargs)
            self.last_stt_ms = 0.0
        except Exception as e:
            logger.warning('Telemetry record failed: %s', e)

    def _llm_max_tokens(self) -> int:
        try:
            return max(128, int(getattr(self.settings, 'llm_max_tokens', 384) or 384))
        except Exception:
            return 384

    async def _run_llm_loop(self, *, client, model: str, messages: list[dict[str, Any]], route: str) -> tuple[str, list[dict[str, Any]], float, float, int, bool]:
        tool_calls_made: list[dict[str, Any]] = []
        tool_exec_ms = 0.0
        llm_ttft_ms = 0.0
        tool_errors = 0
        max_tokens = self._llm_max_tokens()
        for i in range(5):
            t0 = time.perf_counter()
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=self.registry.schemas(),
                tool_choice='auto',
                temperature=0.3,
                max_tokens=max_tokens,
            )
            if i == 0:
                llm_ttft_ms = (time.perf_counter() - t0) * 1000
            msg = resp.choices[0].message
            if msg.tool_calls:
                messages.append({'role': 'assistant', 'content': msg.content or '', 'tool_calls': [tc.model_dump() for tc in msg.tool_calls]})
                for tc in msg.tool_calls:
                    name = tc.function.name
                    args = json.loads(tc.function.arguments or '{}')
                    await self.bus.publish('tool_started', {'name': name, 'args': args})
                    t_tool = time.perf_counter()
                    try:
                        result = await self._execute_tool(name, args)
                    except Exception as e:
                        result = {'error': str(e)}
                    tool_exec_ms += (time.perf_counter() - t_tool) * 1000
                    if isinstance(result, dict) and (result.get('error') or result.get('cancelled')):
                        tool_errors += 1
                    tool_calls_made.append({'name': name, 'args': args, 'result': result})
                    await self.bus.publish('tool_finished', {'name': name, 'args': args, 'result': result})
                    messages.append({'role': 'tool', 'tool_call_id': tc.id, 'content': json.dumps(result, ensure_ascii=False)})
                continue
            content = (msg.content or '').strip()
            finish_reason = getattr(resp.choices[0], 'finish_reason', None)
            if not content:
                # Some Gemini-compatible models occasionally return empty content (e.g. reasoning/token budgeting).
                # Retry once with a plain nudge before failing.
                if i < 4:
                    messages.append({'role': 'assistant', 'content': ''})
                    messages.append({'role': 'user', 'content': 'Reply with a short plain-text answer only.'})
                    continue
                raise RuntimeError(f'LLM returned empty content (finish_reason={finish_reason})')
            return content, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, True
        return 'I hit the tool-call limit. Please try a simpler request.', tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, False

    async def handle_text(self, text: str) -> AgentResponse:
        started = time.perf_counter()
        text = (text or '').strip()
        if not text:
            return AgentResponse(text='I did not catch that.', tool_calls=[], route='fast_local')
        await self.bus.publish('partial_transcript', {'text': text, 'final': True})
        await self.state.set_state(AssistantState.THINKING, reason='user_input')

        fast = self.fast_lane(text)
        if fast:
            self.memory.log_turn('user', text, {'fast_lane': True})
            self.memory.log_turn('assistant', fast.text, {'fast_lane': True})
            await self.bus.publish('assistant_text', {'text': fast.text, 'fast_lane': True})
            await self.state.set_state(AssistantState.IDLE, reason='fast_lane_done')
            total_ms = (time.perf_counter() - started) * 1000
            self._record_telemetry(user_text=text, route='fast_local', total_ms=total_ms, tool_ok=True, tool_errors=0,
                                   meta={'fast_lane': True, 'tool_count': len(fast.tool_calls)})
            return fast

        messages: list[dict[str, Any]] = [
            {'role': 'system', 'content': self._system_prompt()},
        ]
        for turn in self.memory.recent_turns(limit=4):
            messages.append({'role': turn['role'], 'content': turn['content']})
        messages.append({'role': 'user', 'content': text})

        tool_calls_made: list[dict[str, Any]] = []
        route = 'cloud'
        llm_ttft_ms = 0.0
        tool_exec_ms = 0.0
        tool_errors = 0
        cloud_err = None

        await self._maybe_recover_connectivity()
        client = None if self.connectivity.is_offline() else self._ensure_client()

        if client is not None:
            try:
                final, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, ok = await self._run_llm_loop(
                    client=client, model=self.settings.llm_model, messages=list(messages), route='cloud')
                route = 'cloud'
                await self.connectivity.mark_online('cloud_ok')
                self.memory.log_turn('user', text)
                self.memory.log_turn('assistant', final)
                await self.bus.publish('assistant_text', {'text': final, 'fast_lane': False, 'route': route})
                await self.state.set_state(AssistantState.IDLE, reason='llm_done')
                total_ms = (time.perf_counter() - started) * 1000
                self._record_telemetry(user_text=text, route=route, llm_ttft_ms=llm_ttft_ms, tool_exec_ms=tool_exec_ms,
                                       total_ms=total_ms, tool_ok=(tool_errors == 0 and ok), tool_errors=tool_errors,
                                       meta={'tool_count': len(tool_calls_made)})
                return AgentResponse(text=final, tool_calls=tool_calls_made, fast_lane=False, route=route)
            except Exception as e:
                cloud_err = e
                logger.warning('Cloud LLM failed, attempting offline failover: %s', e)
                await self.connectivity.mark_offline('cloud_error')

        # Offline/local failover (only when cloud was attempted/failed or we are in offline mode)
        should_try_ollama = self.connectivity.is_offline() or cloud_err is not None
        if should_try_ollama:
            ollama = self._ensure_ollama_client()
            if ollama is not None:
                try:
                    final, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, ok = await self._run_llm_loop(
                        client=ollama, model=getattr(self.settings, 'ollama_model', 'llama3.2') or 'llama3.2', messages=list(messages), route='offline_ollama')
                    route = 'offline_ollama'
                    self.memory.log_turn('user', text)
                    self.memory.log_turn('assistant', final)
                    await self.bus.publish('assistant_text', {'text': final, 'fast_lane': False, 'route': route})
                    await self.state.set_state(AssistantState.IDLE, reason='ollama_done')
                    total_ms = (time.perf_counter() - started) * 1000
                    self._record_telemetry(user_text=text, route=route, llm_ttft_ms=llm_ttft_ms, tool_exec_ms=tool_exec_ms,
                                           total_ms=total_ms, tool_ok=(tool_errors == 0 and ok), tool_errors=tool_errors,
                                           meta={'tool_count': len(tool_calls_made), 'cloud_error': str(cloud_err) if cloud_err else ''})
                    return AgentResponse(text=final, tool_calls=tool_calls_made, fast_lane=False, route=route)
                except Exception as e:
                    logger.warning('Ollama failover failed: %s', e)
                    cloud_err = cloud_err or e

        if cloud_err is not None:
            msg = f'LLM unavailable (cloud offline and local Ollama not reachable). {cloud_err}'
        else:
            msg = 'LLM is not configured. Set LLM_API_KEY in .env, or use fast commands like time, system stats, remember/recall/forget.'
        self.memory.log_turn('user', text)
        self.memory.log_turn('assistant', msg)
        await self.bus.publish('error', {'message': msg})
        await self.state.set_state(AssistantState.IDLE, reason='no_llm')
        total_ms = (time.perf_counter() - started) * 1000
        self._record_telemetry(user_text=text, route='offline_ollama' if self.connectivity.is_offline() else 'cloud',
                               llm_ttft_ms=llm_ttft_ms, tool_exec_ms=tool_exec_ms, total_ms=total_ms,
                               tool_ok=False, tool_errors=tool_errors, meta={'error': str(cloud_err) if cloud_err else 'no_llm'})
        return AgentResponse(text=msg, tool_calls=tool_calls_made, route='offline_ollama' if self.connectivity.is_offline() else 'cloud')
