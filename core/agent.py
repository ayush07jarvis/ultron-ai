from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from config import Settings
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from core.safety import SafetyGate, RiskTier

logger = logging.getLogger(__name__)


@dataclass
class AgentResponse:
    text: str
    tool_calls: list[dict[str, Any]]
    fast_lane: bool = False


class Agent:
    def __init__(self, settings: Settings, bus: EventBus, state: StateMachine, registry: ToolRegistry, memory: MemoryStore, safety: SafetyGate | None = None):
        self.settings = settings
        self.bus = bus
        self.state = state
        self.registry = registry
        self.memory = memory
        self.safety = safety
        self._client = None

    def _ensure_client(self):
        if self._client is not None:
            return self._client
        if not self.settings.llm_api_key:
            return None
        try:
            from openai import OpenAI
            kwargs = {'api_key': self.settings.llm_api_key}
            if self.settings.llm_base_url:
                kwargs['base_url'] = self.settings.llm_base_url
            self._client = OpenAI(**kwargs)
            return self._client
        except Exception as e:
            logger.warning('LLM client unavailable: %s', e)
            return None

    async def _execute_tool(self, name: str, args: dict[str, Any]) -> Any:
        tool = self.registry.get(name)
        if not tool:
            return {'error': f'Unknown tool: {name}'}
        tier = self.safety.classify(name, tool.tier) if self.safety else RiskTier(tool.tier)
        if self.safety and self.safety.requires_confirmation(tier):
            approved = await self.safety.request_confirmation(
                action=name,
                tier=tier,
                preview={'tool': name, 'args': args, 'tier': int(tier)},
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
        t = text.strip().lower()
        if not t:
            return None

        if t in {'standby', 'go to standby', 'sleep', 'stop listening'}:
            return AgentResponse(text='Standing by.', tool_calls=[], fast_lane=True)

        if t in {'time', 'what time is it', "what's the time", 'current time', 'date', "what's the date", 'what day is it'}:
            res = self.registry.execute('get_current_time')
            if 'time' in t and 'date' not in t:
                msg = f"It is {res['time']} on {res['day']}, {res['date']}."
            elif 'date' in t or 'day' in t:
                msg = f"Today is {res['day']}, {res['date']}."
            else:
                msg = f"It is {res['time']} on {res['day']}, {res['date']}."
            return AgentResponse(text=msg, tool_calls=[{'name':'get_current_time','args':{},'result':res}], fast_lane=True)

        m = __import__('re').match(r'^(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})%?$', t)
        if m:
            level = max(0, min(100, int(m.group(1))))
            try:
                res = self.registry.execute('set_volume', {'level': level})
                return AgentResponse(text=f'Volume set to {level} percent.', tool_calls=[{'name':'set_volume','args':{'level':level},'result':res}], fast_lane=True)
            except Exception:
                return AgentResponse(text=f'Volume set to {level}% (local control not available).', tool_calls=[], fast_lane=True)

        m = __import__('re').match(r'^(?:set\s+)?brightness\s+(?:to\s+)?(\d{1,3})%?$', t)
        if m:
            level = max(0, min(100, int(m.group(1))))
            try:
                res = self.registry.execute('set_brightness', {'level': level})
                return AgentResponse(text=f'Brightness set to {level} percent.', tool_calls=[{'name':'set_brightness','args':{'level':level},'result':res}], fast_lane=True)
            except Exception:
                return AgentResponse(text=f'Brightness set to {level}% (local control not available).', tool_calls=[], fast_lane=True)

        if t in {'cancel timer', 'cancel timers', 'cancel all timers'}:
            try:
                res = self.registry.execute('cancel_all_timers')
                return AgentResponse(text='All timers cancelled.', tool_calls=[{'name':'cancel_all_timers','args':{},'result':res}], fast_lane=True)
            except Exception:
                return AgentResponse(text='No timers to cancel.', tool_calls=[], fast_lane=True)

        m = __import__('re').match(r'^(?:open|launch|start)\s+([a-z0-9 ._-]+)$', t)
        if m:
            app = m.group(1).strip()
            try:
                res = self.registry.execute('open_application', {'name': app})
                return AgentResponse(text=f"Opening {app}.", tool_calls=[{'name':'open_application','args':{'name':app},'result':res}], fast_lane=True)
            except Exception:
                return AgentResponse(text=f'App launch for "{app}" is not available.', tool_calls=[], fast_lane=True)

        m = __import__('re').match(r'^remember\s+([a-z0-9_\- ]+)\s+is\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            key, value = m.group(1).strip(), m.group(2).strip()
            res = self.registry.execute('remember_fact', {'key': key, 'value': value})
            return AgentResponse(text=f"Remembered {res['key']}.", tool_calls=[{'name':'remember_fact','args':{'key':key,'value':value},'result':res}], fast_lane=True)

        m = __import__('re').match(r'^(?:recall|what do you remember about)\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            query = m.group(1).strip()
            res = self.registry.execute('recall_facts', {'query': query, 'limit': 10})
            if not res:
                msg = f"I don't have any facts matching '{query}'."
            else:
                parts = [f"{r['key']}: {r['value']}" for r in res[:5]]
                msg = 'Here is what I remember: ' + '; '.join(parts)
            return AgentResponse(text=msg, tool_calls=[{'name':'recall_facts','args':{'query':query,'limit':10},'result':res}], fast_lane=True)

        m = __import__('re').match(r'^(?:forget|delete fact)\s+(.+)$', t, __import__('re').IGNORECASE)
        if m:
            key = m.group(1).strip()
            res = self.registry.execute('forget_fact', {'key': key})
            msg = f"Forgot {key}." if res.get('deleted') else f"I couldn't find a fact named '{key}'."
            return AgentResponse(text=msg, tool_calls=[{'name':'forget_fact','args':{'key':key},'result':res}], fast_lane=True)

        if t in {'system stats', 'stats', 'system status'}:
            res = self.registry.execute('get_system_stats')
            msg = f"CPU {res['cpu_percent']}%. RAM {res['ram_percent']}%. Disk {res['disk_percent']}%."
            return AgentResponse(text=msg, tool_calls=[{'name':'get_system_stats','args':{},'result':res}], fast_lane=True)

        return None

    # ---------------- LLM loop ----------------
    def _system_prompt(self) -> str:
        facts = self.memory.recall_facts('', limit=10)
        facts_text = '\n'.join([f"- {f['key']}: {f['value']}" for f in facts]) or '- none'
        return (
            f"You are {self.settings.assistant_name}, a concise JARVIS-style desktop assistant. "
            "Reply in 1-3 short spoken-style sentences. Use tools when needed. "
            "If a request is destructive or unclear, ask for confirmation.\n\n"
            f"Known facts:\n{facts_text}"
        )

    async def handle_text(self, text: str) -> AgentResponse:
        text = (text or '').strip()
        if not text:
            return AgentResponse(text='I did not catch that.', tool_calls=[])
        await self.bus.publish('partial_transcript', {'text': text, 'final': True})
        await self.state.set_state(AssistantState.THINKING, reason='user_input')

        fast = self.fast_lane(text)
        if fast:
            self.memory.log_turn('user', text, {'fast_lane': True})
            self.memory.log_turn('assistant', fast.text, {'fast_lane': True})
            await self.bus.publish('assistant_text', {'text': fast.text, 'fast_lane': True})
            await self.state.set_state(AssistantState.IDLE, reason='fast_lane_done')
            return fast

        client = self._ensure_client()
        if client is None:
            msg = 'LLM is not configured. Set LLM_API_KEY in .env, or use fast commands like time, system stats, remember/recall/forget.'
            self.memory.log_turn('user', text)
            self.memory.log_turn('assistant', msg)
            await self.bus.publish('assistant_text', {'text': msg, 'fast_lane': False})
            await self.state.set_state(AssistantState.IDLE, reason='no_llm')
            return AgentResponse(text=msg, tool_calls=[])

        messages: list[dict[str, Any]] = [
            {'role': 'system', 'content': self._system_prompt()},
        ]
        for turn in self.memory.recent_turns(limit=8):
            messages.append({'role': turn['role'], 'content': turn['content']})
        messages.append({'role': 'user', 'content': text})

        tool_calls_made: list[dict[str, Any]] = []
        try:
            for _ in range(5):
                resp = client.chat.completions.create(
                    model=self.settings.llm_model,
                    messages=messages,
                    tools=self.registry.schemas(),
                    tool_choice='auto',
                    temperature=0.3,
                )
                msg = resp.choices[0].message
                if msg.tool_calls:
                    messages.append({'role': 'assistant', 'content': msg.content or '', 'tool_calls': [tc.model_dump() for tc in msg.tool_calls]})
                    for tc in msg.tool_calls:
                        name = tc.function.name
                        args = json.loads(tc.function.arguments or '{}')
                        await self.bus.publish('tool_started', {'name': name, 'args': args})
                        try:
                            result = await self._execute_tool(name, args)
                        except Exception as e:
                            result = {'error': str(e)}
                        tool_calls_made.append({'name': name, 'args': args, 'result': result})
                        await self.bus.publish('tool_finished', {'name': name, 'args': args, 'result': result})
                        messages.append({'role': 'tool', 'tool_call_id': tc.id, 'content': json.dumps(result, ensure_ascii=False)})
                    continue
                final = (msg.content or '').strip() or 'Done.'
                self.memory.log_turn('user', text)
                self.memory.log_turn('assistant', final)
                await self.bus.publish('assistant_text', {'text': final, 'fast_lane': False})
                await self.state.set_state(AssistantState.IDLE, reason='llm_done')
                return AgentResponse(text=final, tool_calls=tool_calls_made)
            final = 'I hit the tool-call limit. Please try a simpler request.'
        except Exception as e:
            logger.exception('LLM error: %s', e)
            final = f'LLM error: {e}'
        self.memory.log_turn('user', text)
        self.memory.log_turn('assistant', final)
        await self.bus.publish('error', {'message': final})
        await self.state.set_state(AssistantState.IDLE, reason='error')
        return AgentResponse(text=final, tool_calls=tool_calls_made)
