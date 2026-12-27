from __future__ import annotations

import asyncio
import json
import logging
import re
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
    supports_streaming = True

    # Compact always-on tool set (only schemas sent to the LLM per request).
    _BASE_TOOLS = ('web_search', 'read_webpage', 'get_comms_digest', 'remember_fact', 'recall_facts')
    _SYNONYMS = {
        'time': ('time', 'current', 'date'),
        'clock': ('time', 'current'),
        'date': ('date', 'time'),
        'day': ('date', 'day', 'time'),
        'today': ('date', 'day', 'time'),
        'computer': ('system', 'stats', 'cpu', 'ram', 'disk', 'usage'),
        'pc': ('system', 'stats', 'cpu', 'ram', 'disk', 'usage'),
        'laptop': ('system', 'stats', 'cpu', 'ram', 'usage'),
        'machine': ('system', 'stats', 'cpu', 'ram', 'disk', 'usage'),
        'system': ('system', 'stats', 'cpu', 'ram', 'disk', 'process'),
        'cpu': ('system', 'stats', 'cpu'),
        'ram': ('system', 'stats', 'ram'),
        'memory': ('system', 'stats', 'ram', 'fact', 'remember'),
        'disk': ('system', 'stats', 'disk'),
        'performance': ('system', 'stats', 'cpu', 'ram'),
        'volume': ('volume', 'sound'),
        'sound': ('volume', 'sound'),
        'audio': ('volume', 'sound'),
        'loud': ('volume',),
        'quiet': ('volume',),
        'mute': ('volume', 'mute', 'toggle'),
        'unmute': ('volume', 'mute', 'toggle'),
        'brightness': ('brightness', 'screen'),
        'dim': ('brightness',),
        'open': ('open', 'application', 'app', 'folder', 'file', 'channel'),
        'launch': ('launch', 'open', 'application', 'app', 'steam', 'game'),
        'start': ('open', 'start', 'application', 'app', 'protocol'),
        'discord': ('discord',),
        'vc': ('discord', 'vc', 'voice', 'channel', 'join', 'leave'),
        'voice': ('discord', 'channel', 'vc', 'join', 'leave'),
        'channel': ('discord', 'vc', 'open', 'channel'),
        'join': ('join', 'vc', 'answer'),
        'leave': ('leave', 'vc', 'disconnect'),
        'deafen': ('deafen', 'toggle'),
        'undeafen': ('deafen', 'toggle'),
        'disconnect': ('leave', 'vc', 'click', 'ui', 'element'),
        'screenshare': ('screenshare', 'toggle'),
        'stream': ('screenshare', 'toggle'),
        'camera': ('video', 'toggle'),
        'video': ('video', 'toggle'),
        'answer': ('answer', 'call'),
        'decline': ('decline', 'call'),
        'friends': ('navigate', 'friends'),
        'unread': ('navigate', 'unread'),
        'dm': ('open', 'channel', 'send', 'message'),
        'click': ('click', 'ui', 'element', 'button'),
        'press': ('click', 'ui', 'element', 'button'),
        'button': ('click', 'ui', 'element', 'button'),
        'downloads': ('folder', 'file', 'open'),
        'documents': ('folder', 'file', 'open'),
        'desktop': ('folder', 'file', 'open'),
        'pictures': ('folder', 'file', 'open'),
        'game': ('open', 'app', 'steam', 'launch'),
        'close': ('close', 'process', 'delete', 'cancel'),
        'kill': ('close', 'process', 'terminate'),
        'terminate': ('close', 'process', 'terminate'),
        'quit': ('close', 'process'),
        'minimize': ('minimize', 'window'),
        'maximize': ('focus', 'window'),
        'focus': ('focus', 'window', 'focus_shield', 'report'),
        'switch': ('focus', 'window'),
        'app': ('application', 'app'),
        'apps': ('application', 'app', 'running'),
        'application': ('application', 'app'),
        'program': ('application', 'app'),
        'clipboard': ('clipboard',),
        'copy': ('clipboard',),
        'paste': ('clipboard',),
        'file': ('file', 'files', 'workspace', 'folder'),
        'files': ('file', 'files', 'workspace', 'folder'),
        'folder': ('folder', 'files', 'workspace'),
        'directory': ('folder', 'files', 'workspace'),
        'document': ('file', 'workspace', 'read'),
        'remember': ('remember', 'fact', 'facts'),
        'recall': ('recall', 'fact', 'facts'),
        'forget': ('forget', 'fact', 'facts', 'delete'),
        'email': ('email', 'emails', 'inbox', 'mail', 'reply', 'send'),
        'emails': ('email', 'emails', 'inbox', 'mail', 'reply', 'send'),
        'mail': ('email', 'emails', 'inbox', 'mail', 'reply', 'send'),
        'inbox': ('email', 'emails', 'inbox', 'summarize'),
        'routine': ('routine', 'routines', 'run', 'save', 'delete', 'abort'),
        'routines': ('routine', 'routines', 'run', 'list', 'save'),
        'abort': ('abort', 'routine', 'stop'),
        'gaming': ('routine', 'run'),
        'movie': ('routine', 'run'),
        'reply': ('reply', 'email', 'message', 'contact'),
        'contact': ('contact', 'contacts', 'recipient'),
        'contacts': ('contact', 'contacts', 'recipient'),
        'person': ('contact', 'contacts', 'recipient'),
        'recipient': ('contact', 'contacts', 'recipient'),
        'call': ('call', 'calls', 'phone', 'dial'),
        'calls': ('call', 'calls', 'phone'),
        'phone': ('call', 'calls', 'phone', 'dial'),
        'dial': ('call', 'phone', 'dial'),
        'hangup': ('hangup', 'calls', 'phone'),
        'whatsapp': ('whatsapp', 'message', 'send'),
        'text': ('message', 'send', 'whatsapp'),
        'message': ('message', 'send', 'email', 'comms'),
        'messages': ('message', 'messages', 'email', 'comms'),
        'instagram': ('instagram', 'post', 'comment', 'message'),
        'ig': ('instagram', 'post', 'comment'),
        'post': ('post', 'instagram', 'publish'),
        'comment': ('comment', 'instagram', 'reply'),
        'timer': ('timer', 'timers'),
        'reminder': ('reminder', 'reminders'),
        'reminders': ('reminder', 'reminders'),
        'alarm': ('timer', 'reminder'),
        'remind': ('reminder', 'reminders'),
        'briefing': ('briefing', 'daily', 'digest'),
        'brief': ('briefing', 'digest'),
        'morning': ('briefing', 'daily'),
        'digest': ('digest', 'comms', 'briefing'),
        'summary': ('summarize', 'summary', 'digest', 'briefing'),
        'activity': ('activity', 'timeline', 'focus', 'report'),
        'timeline': ('activity', 'timeline'),
        'privacy': ('privacy',),
        'private': ('privacy',),
        'protocol': ('protocol', 'protocols'),
        'protocols': ('protocol', 'protocols'),
        'mission': ('mission', 'missions', 'plan'),
        'missions': ('mission', 'missions'),
        'task': ('mission', 'missions', 'plan'),
        'screenshot': ('screenshot', 'screen', 'see'),
        'screen': ('screenshot', 'screen', 'see'),
        'see': ('see', 'screen', 'screenshot'),
        'look': ('look', 'see', 'screen', 'screenshot'),
        'vision': ('vision', 'see', 'screenshot'),
        'describe': ('describe', 'screen', 'screenshot'),
        'web': ('web', 'webpage', 'search', 'research'),
        'website': ('website', 'webpage', 'browser', 'read', 'open', 'url'),
        'webpage': ('webpage', 'read', 'browser', 'active'),
        'page': ('page', 'webpage', 'browser', 'active', 'read', 'article', 'tab'),
        'article': ('article', 'page', 'webpage', 'browser', 'read', 'tab'),
        'tab': ('tab', 'page', 'webpage', 'browser', 'read', 'active'),
        'this': ('tab', 'page', 'active', 'browser'),
        'browser': ('browser', 'webpage', 'tab', 'url', 'open', 'read'),
        'deep': ('deep', 'research', 'search'),
        'news': ('search', 'news', 'web'),
        'link': ('open', 'url', 'browser'),
        'url': ('open', 'url', 'browser', 'read', 'webpage'),
        'youtube': ('youtube', 'play'),
        'spotify': ('spotify', 'music', 'play'),
        'music': ('spotify', 'music', 'play'),
        'play': ('play', 'youtube', 'spotify'),
        'weather': ('web', 'search'),
        'research': ('deep', 'research', 'search', 'webpage', 'read'),
        'process': ('process', 'running', 'close'),
        'processes': ('process', 'running', 'close'),
        'workspace': ('workspace', 'index', 'query', 'files'),
        'watch': ('watch', 'threshold', 'exit'),
        'monitor': ('watch', 'threshold', 'exit'),
    }
    _BROWSER_INTENT = {'browser', 'website', 'webpage', 'url', 'tab', 'tabs', 'click', 'navigate',
                       'playwright', 'scroll', 'form', 'selector', 'button', 'link', 'links', 'dom'}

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
        self._recent_tool_names: list[str] = []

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
            import socket as _sock
            from urllib.parse import urlparse as _up
            base = (getattr(self.settings, 'ollama_base_url', '') or 'http://127.0.0.1:11434').rstrip('/')
            _u = _up(base)
            with _sock.create_connection((_u.hostname or '127.0.0.1', _u.port or 11434), timeout=0.05):
                pass
            from openai import OpenAI
            # Ollama OpenAI-compatible endpoint
            kwargs = {'api_key': 'ollama', 'base_url': base + '/v1', 'timeout': self._ollama_timeout(), 'max_retries': 0}
            self._ollama_client = OpenAI(**kwargs)
            return self._ollama_client
        except Exception as e:
            logger.warning('Ollama client unavailable: %s', e)
            return None

    def _ollama_timeout(self) -> float:
        try:
            return max(3.0, min(self._llm_timeout(), float(getattr(self.settings, 'ollama_timeout_seconds', 6.0) or 6.0)))
        except Exception:
            return 6.0

    @staticmethod
    def _tokens(text: str) -> list[str]:
        return [w for w in re.findall(r'[a-z0-9]+', (text or '').lower()) if len(w) > 2]

    def _remember_tool(self, name: str) -> None:
        try:
            if name in self._recent_tool_names:
                self._recent_tool_names.remove(name)
            self._recent_tool_names.append(name)
            self._recent_tool_names = self._recent_tool_names[-3:]
        except Exception:
            pass

    def _select_tool_schemas(self, text: str) -> list[dict[str, Any]]:
        """Pick a small relevant slice of tool schemas to keep LLM latency low.

        Sending every registered schema (100+ tools / ~12k tokens, mostly MCP browser helpers)
        on every turn adds significant latency and rate-limit pressure. We send a compact base
        set plus tools whose name/description matches the request.
        """
        tools = self.registry.list_tools()
        if not tools:
            return []
        by_name = {t.name: t for t in tools}
        raw_tokens = set(self._tokens(text))
        expanded = set(raw_tokens)
        for w in list(raw_tokens):
            expanded.update(self._SYNONYMS.get(w, ()))
        # light stemming for common plurals/gerunds
        for w in list(raw_tokens):
            if w.endswith('s') and len(w) > 3:
                expanded.add(w[:-1]); expanded.update(self._SYNONYMS.get(w[:-1], ()))
            if w.endswith('ing') and len(w) > 5:
                expanded.add(w[:-3]); expanded.update(self._SYNONYMS.get(w[:-3], ()))
        browser_intent = bool(raw_tokens & self._BROWSER_INTENT)
        lowered = (text or '').lower()
        scored: list[tuple[int, str, Any]] = []
        for t in tools:
            source = str(getattr(t, 'source', '') or '')
            if source.startswith('mcp:') and not browser_intent:
                continue
            name_tokens = set(self._tokens(t.name.replace('_', ' ')))
            desc_tokens = set(self._tokens(getattr(t, 'description', '') or ''))
            score = 4 * len(name_tokens & expanded) + len(desc_tokens & expanded)
            if t.name.lower() in lowered:
                score += 10
            # exact word matches inside joined tool name / description are strong signals
            if any(w in name_tokens for w in raw_tokens):
                score += 2
            if score > 0:
                scored.append((score, t.name, t))
        scored.sort(key=lambda x: (-x[0], x[1]))
        chosen: list[Any] = []
        chosen_names: set[str] = set()

        def _add(name: str) -> None:
            if name in chosen_names:
                return
            t = by_name.get(name)
            if t is not None:
                chosen_names.add(name)
                chosen.append(t)

        for name in self._BASE_TOOLS:
            _add(name)
        for name in self._recent_tool_names:
            _add(name)
        for _score, _name, t in scored[:8]:
            _add(t.name)
        chosen = chosen[:14]
        if not chosen and tools:
            chosen = tools[:12]
        return [t.schema() for t in chosen]

    async def _maybe_recover_connectivity(self) -> None:
        if not self.connectivity.is_offline():
            return
        now = time.time()
        # Re-check quickly so a single transient cloud error never pins us to slow local fallback.
        if now - self._last_recovery_check < 1.0:
            return
        self._last_recovery_check = now
        await self.connectivity.check()

    @staticmethod
    def _is_transient_cloud_error(err: Exception) -> bool:
        name = (type(err).__name__ or '').lower()
        msg = str(err or '').lower()
        text = f"{name} {msg}"
        transient_markers = (
            '429', 'rate limit', 'rate_limit', 'resource_exhausted', 'quota',
            'timeout', 'timed out', 'temporar', 'connection', 'unavailable',
            '502', '503', '504', '500', 'overloaded', 'bad gateway', 'gateway timeout',
        )
        return any(m in text for m in transient_markers)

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
        try:
            from core.intent_normalizer import normalize_command_text
            text = normalize_command_text(text)
        except Exception:
            pass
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

        # Timers (including Whisper variants like "set a time of 20 minutes")
        m = _re.match(
            r'^(?:set\s+(?:a\s+)?)?(?:timer|time)\s+(?:(?:for|of)\s+)?(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)(?:\s+(?:for|called|named)\s+(.+))?$',
            t,
        ) or _re.match(
            r'^(?:set\s+(?:a\s+)?)?(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\s+timer(?:\s+(?:for|called|named)\s+(.+))?$',
            t,
        )
        if m:
            amount = int(m.group(1))
            unit = m.group(2).lower()
            label = (m.group(3) or 'Timer').strip() if len(m.groups()) >= 3 and m.group(3) else 'Timer'
            if unit.startswith('h'):
                secs = amount * 3600
                unit_label = 'hour' if amount == 1 else 'hours'
            elif unit.startswith('m'):
                secs = amount * 60
                unit_label = 'minute' if amount == 1 else 'minutes'
            else:
                secs = amount
                unit_label = 'second' if amount == 1 else 'seconds'
            secs = max(1, secs)
            try:
                res = self.registry.execute('set_timer', {'seconds': secs, 'label': label})
                return AgentResponse(
                    text=f'Timer set for {amount} {unit_label}.',
                    tool_calls=[{'name': 'set_timer', 'args': {'seconds': secs, 'label': label}, 'result': res}],
                    fast_lane=True,
                    route='fast_local',
                )
            except Exception:
                pass

        # Reminders
        m = _re.match(r'^(?:remind me to|add reminder(?: to)?)\s+(.+)$', t)
        if m:
            rem_text = m.group(1).strip()
            try:
                res = self.registry.execute('add_reminder', {'text': rem_text, 'when': ''})
                return AgentResponse(
                    text=f'Reminder added: {rem_text}.',
                    tool_calls=[{'name': 'add_reminder', 'args': {'text': rem_text, 'when': ''}, 'result': res}],
                    fast_lane=True,
                    route='fast_local',
                )
            except Exception:
                pass

        if t in {'list reminders', 'show reminders', 'what are my reminders', 'my reminders'}:
            try:
                res = self.registry.execute('list_reminders')
                if not res:
                    msg = 'You have no reminders.'
                else:
                    items = ', '.join([str(r.get('text', '')) for r in res[:5] if r.get('text')])
                    msg = f'Your reminders: {items}.'
                return AgentResponse(text=msg, tool_calls=[{'name': 'list_reminders', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        # Mute / unmute
        if t in {'mute', 'mute volume', 'mute audio', 'mute sound'}:
            try:
                res = self.registry.execute('set_volume', {'level': 0})
                return AgentResponse(text='Muted.', tool_calls=[{'name': 'set_volume', 'args': {'level': 0}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        if t in {'unmute', 'unmute volume', 'unmute audio', 'unmute sound'}:
            try:
                res = self.registry.execute('set_volume', {'level': 50})
                return AgentResponse(text='Volume restored to 50 percent.', tool_calls=[{'name': 'set_volume', 'args': {'level': 50}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        # Routine fast-lane (M18): abort or trigger routines/aliases immediately
        if t in {'abort routine', 'stop routine', 'cancel routine', 'emergency stop'} and self.registry.get('abort_routine'):
            res = self.registry.execute('abort_routine')
            msg = 'Routine aborted.' if res.get('aborted') else (res.get('error') or 'No routine is running.')
            return AgentResponse(text=msg, tool_calls=[{'name': 'abort_routine', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')

        runner = getattr(self, 'routine_runner', None)
        if runner is not None:
            m_r = _re.match(r'^(?:run|start|activate|trigger)\s+(?:the\s+)?(.+?)(?:\s+routine)?$', t)
            cand_q = m_r.group(1).strip() if m_r else t
            slug, r_obj = runner.store.resolve(cand_q)
            exact_bare = slug and (
                cand_q == r_obj['name'].lower()
                or any(cand_q == a.lower() for a in r_obj.get('aliases', []))
            )
            if slug and (m_r or exact_bare):
                res = runner.start(name=slug)
                if res.get('needs_confirmation'):
                    msg = f"{r_obj['name']} contains destructive steps. Confirm to proceed."
                elif res.get('ok'):
                    msg = f"Starting {r_obj['name']}."
                else:
                    msg = res.get('error') or f"Could not start {r_obj['name']}."
                return AgentResponse(text=msg, tool_calls=[{'name': 'run_routine', 'args': {'name': slug}, 'result': res}], fast_lane=True, route='fast_local')

        # Discord desktop fast-lane (zero API keys, zero LLM roundtrip)
        if any(w in t.split() for w in ('discord', 'vc', 'deafen', 'undeafen', 'disconnect', 'screenshare')):
            if any(w in t.split() for w in ('mute', 'unmute')) and 'deafen' not in t and 'undeafen' not in t and self.registry.get('discord_toggle_mute'):
                res = self.registry.execute('discord_toggle_mute')
                msg = 'Toggled Discord mute.' if res.get('ok') else (res.get('error') or 'Could not toggle Discord mute.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_toggle_mute', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('deafen', 'undeafen')) and self.registry.get('discord_toggle_deafen'):
                res = self.registry.execute('discord_toggle_deafen')
                msg = 'Toggled Discord deafen.' if res.get('ok') else (res.get('error') or 'Could not toggle Discord deafen.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_toggle_deafen', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('leave', 'disconnect', 'exit', 'hangup')) or 'hang up' in t:
                if self.registry.get('discord_leave_vc'):
                    res = self.registry.execute('discord_leave_vc')
                    msg = 'Disconnected from Discord voice channel.' if res.get('ok') else (res.get('error') or 'Could not leave Discord voice channel.')
                    return AgentResponse(text=msg, tool_calls=[{'name': 'discord_leave_vc', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('screenshare', 'stream')) and self.registry.get('discord_toggle_screenshare'):
                res = self.registry.execute('discord_toggle_screenshare')
                msg = 'Toggled Discord screen share.' if res.get('ok') else (res.get('error') or 'Could not toggle screen share.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_toggle_screenshare', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('camera', 'video')) and self.registry.get('discord_toggle_video'):
                res = self.registry.execute('discord_toggle_video')
                msg = 'Toggled Discord camera.' if res.get('ok') else (res.get('error') or 'Could not toggle camera.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_toggle_video', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('answer', 'accept')) and self.registry.get('discord_answer_call'):
                res = self.registry.execute('discord_answer_call')
                msg = 'Answered Discord call.' if res.get('ok') else (res.get('error') or 'Could not answer call.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_answer_call', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            if any(w in t.split() for w in ('decline', 'reject', 'ignore')) and self.registry.get('discord_decline_call'):
                res = self.registry.execute('discord_decline_call')
                msg = 'Declined Discord call.' if res.get('ok') else (res.get('error') or 'Could not decline call.')
                return AgentResponse(text=msg, tool_calls=[{'name': 'discord_decline_call', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            m_join = _re.match(r'^join\s+(?:the\s+)?(?:vc\s+)?([a-z0-9 _-]+?)(?:\s+vc)?(?:\s+in\s+(?:my\s+|the\s+)?([a-z0-9 _-]+?)(?:\s+server)?)?(?:\s+on\s+discord)?$', t)
            if m_join and self.registry.get('discord_join_vc'):
                ch = m_join.group(1).strip()
                srv = m_join.group(2).strip() if m_join.group(2) else None
                if ch and ch not in {'discord', 'call'}:
                    res = self.registry.execute('discord_join_vc', {'channel_name': ch, 'server_name': srv})
                    msg = f'Joining {ch} on Discord.' if res.get('ok') else (res.get('error') or 'Could not join Discord VC.')
                    return AgentResponse(text=msg, tool_calls=[{'name': 'discord_join_vc', 'args': {'channel_name': ch, 'server_name': srv}, 'result': res}], fast_lane=True, route='fast_local')

        # Zero-auth Windows SMTC media controls
        smtc_map = {
            'play': 'play',
            'play music': 'play',
            'resume music': 'play',
            'pause': 'pause',
            'pause music': 'pause',
            'stop music': 'pause',
            'toggle playback': 'toggle',
            'next song': 'next',
            'next track': 'next',
            'skip song': 'next',
            'skip track': 'next',
            'previous song': 'previous',
            'previous track': 'previous',
            'last song': 'previous',
        }
        if t in smtc_map:
            try:
                from integrations import media_smtc
                act = smtc_map[t]
                res = media_smtc.media_action(act)
                if res.get('ok'):
                    return AgentResponse(text=f'Media {act}.', tool_calls=[{'name': 'media_smtc', 'args': {'action': act}, 'result': res}], fast_lane=True, route='fast_local')
                return AgentResponse(text=res.get('error', 'No active media session.'), tool_calls=[], fast_lane=True, route='fast_local')
            except Exception:
                pass

        if t in {'what is playing', 'whats playing', 'what song is this', 'current song', 'current track'}:
            try:
                from integrations import media_smtc
                st = media_smtc.get_media_state()
                if st.get('ok') and st.get('title'):
                    artist = f" by {st['artist']}" if st.get('artist') else ''
                    return AgentResponse(text=f"Currently playing {st['title']}{artist}.", tool_calls=[], fast_lane=True, route='fast_local')
                return AgentResponse(text=st.get('error') or 'Nothing is currently playing.', tool_calls=[], fast_lane=True, route='fast_local')
            except Exception:
                pass

        # Read clipboard / running apps / close app
        if t in {'read clipboard', 'whats in my clipboard', 'what is in my clipboard', 'clipboard'}:
            try:
                res = self.registry.execute('read_clipboard')
                txt = str((res or {}).get('text') or '').strip()
                msg = f'Clipboard: {txt[:180]}' if txt else 'Your clipboard is empty.'
                return AgentResponse(text=msg, tool_calls=[{'name': 'read_clipboard', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        if t in {'running apps', 'list running apps', 'what apps are running'}:
            try:
                res = self.registry.execute('list_running_apps')
                names = [str(x.get('name', '')) for x in (res or [])[:6] if x.get('name')]
                msg = ('Running apps: ' + ', '.join(names) + '.') if names else 'No user apps listed.'
                return AgentResponse(text=msg, tool_calls=[{'name': 'list_running_apps', 'args': {}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        m = _re.match(r'^(?:close|quit|kill)\s+([a-z0-9 ._-]+)$', t)
        if m:
            app = m.group(1).strip()
            try:
                res = self.registry.execute('close_process', {'name': app})
                return AgentResponse(text=f'Closing {app}.', tool_calls=[{'name': 'close_process', 'args': {'name': app}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                pass

        # Simple safe arithmetic fast-lane (supports symbols in raw and spoken words in t)
        m_sym = _re.match(r'^(?:what\s+is|what\'s|calculate|compute)\s+(\d+(?:\.\d+)?)\s*([+\-*/x])\s*(\d+(?:\.\d+)?)[?.! ]*$', raw)
        m_word = _re.match(r'^(?:what\s+is|whats|calculate|compute)\s+(\d+(?:\.\d+)?)\s+(plus|minus|times|multiplied by|divided by|over)\s+(\d+(?:\.\d+)?)$', t)
        m = m_sym or m_word
        if m:
            a, op, b = float(m.group(1)), m.group(2).strip(), float(m.group(3))
            try:
                if op in ('+', 'plus'):
                    val = a + b
                elif op in ('-', 'minus'):
                    val = a - b
                elif op in ('*', 'x', 'times', 'multiplied by'):
                    val = a * b
                elif op in ('/', 'divided by', 'over') and b != 0:
                    val = a / b
                else:
                    val = None
                if val is not None:
                    formatted = int(val) if val.is_integer() else round(val, 4)
                    return AgentResponse(text=f'The answer is {formatted}.', tool_calls=[], fast_lane=True, route='fast_local')
            except Exception:
                pass

        m = __import__('re').match(r'^(?:open|launch|start)\s+([a-z0-9 ._-]+)$', t)
        if m:
            target = m.group(1).strip()
            # Route user folders ("my downloads folder", "downloads", "documents", "desktop", "pictures") to open_file_or_folder
            folder_clean = _re.sub(r'^(?:my|the)\s+', '', target)
            folder_clean = _re.sub(r'\s+(?:folder|directory)$', '', folder_clean).strip()
            if folder_clean in {'downloads', 'download', 'desktop', 'documents', 'docs', 'pictures', 'photos', 'videos', 'music'} and self.registry.get('open_file_or_folder'):
                try:
                    res = self.registry.execute('open_file_or_folder', {'query': target})
                    if res.get('opened') or res.get('ok'):
                        return AgentResponse(text=f"Opening {res.get('matched_name', folder_clean)}.", tool_calls=[{'name': 'open_file_or_folder', 'args': {'query': target}, 'result': res}], fast_lane=True, route='fast_local')
                    return AgentResponse(text=res.get('error', f'Could not open {target}.'), tool_calls=[{'name': 'open_file_or_folder', 'args': {'query': target}, 'result': res}], fast_lane=True, route='fast_local')
                except Exception:
                    pass
            try:
                tool_name = 'open_app' if self.registry.get('open_app') else 'open_application'
                arg_key = 'query' if tool_name == 'open_app' else 'name'
                res = self.registry.execute(tool_name, {arg_key: target})
                if res.get('opened') or res.get('ok'):
                    matched = res.get('matched_name') or res.get('app') or target
                    return AgentResponse(text=f"Opening {matched}.", tool_calls=[{'name': tool_name, 'args': {arg_key: target}, 'result': res}], fast_lane=True, route='fast_local')
                err = res.get('error') or f'Could not find "{target}".'
                cands = res.get('candidates') or []
                if cands:
                    err += ' Closest: ' + ', '.join(cands[:3]) + '.'
                return AgentResponse(text=err, tool_calls=[{'name': tool_name, 'args': {arg_key: target}, 'result': res}], fast_lane=True, route='fast_local')
            except Exception:
                return AgentResponse(text=f'App launch for "{target}" is not available.', tool_calls=[], fast_lane=True, route='fast_local')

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
            "Reply in 1-3 short spoken-style sentences. Use tools when needed—never pretend an action succeeded without calling a tool. "
            "Use open_app / open_file_or_folder for apps/folders, read_active_browser_tab to summarize or answer questions about the currently open browser tab, "
            "web_search for quick lookups, read_webpage for reading a single URL, deep_research for multi-source synthesis with citations, open_url_in_browser to open a link, "
            "discord_join_vc / discord_leave_vc / discord_toggle_mute / discord_toggle_deafen / discord_open_channel for Discord desktop, "
            "and click_ui_element for clicking UI buttons. "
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

    @staticmethod
    def _extract_sentences(buf: str, *, flush: bool = False) -> tuple[list[str], str]:
        """Split complete spoken sentences out of a streaming buffer."""
        out: list[str] = []
        rest = buf or ''
        while True:
            m = re.search(r'[.!?](?:\s+|$)', rest)
            if not m:
                break
            chunk = rest[:m.end()].strip()
            if chunk:
                out.append(chunk)
            rest = rest[m.end():]
        if flush:
            tail = rest.strip()
            if tail:
                out.append(tail)
            rest = ''
        elif len(rest) > 180:
            idx = max(rest.rfind(', '), rest.rfind('; '))
            if idx > 40:
                out.append(rest[:idx + 1].strip())
                rest = rest[idx + 1:].lstrip()
        return out, rest

    async def _emit_sentence(self, on_sentence, sentence: str) -> None:
        if not on_sentence or not sentence or not sentence.strip():
            return
        try:
            r = on_sentence(sentence.strip())
            if hasattr(r, '__await__'):
                await r
        except Exception as e:
            logger.debug('on_sentence callback failed: %s', e)

    async def _run_llm_loop(self, *, client, model: str, messages: list[dict[str, Any]], route: str,
                            tools: list[dict[str, Any]] | None = None, on_sentence=None) -> tuple[str, list[dict[str, Any]], float, float, int, bool]:
        tool_calls_made: list[dict[str, Any]] = []
        tool_exec_ms = 0.0
        llm_ttft_ms = 0.0
        tool_errors = 0
        max_tokens = self._llm_max_tokens()
        tools = self.registry.schemas() if tools is None else tools
        extra: dict[str, Any] = {}
        route_l = (route or '').lower()
        model_l = (model or '').lower()
        base_l = str(getattr(client, 'base_url', '') or '').lower()
        is_local = any(x in route_l for x in ('ollama', 'offline', 'local'))
        is_magnitude = ('10100' in base_l) or ('magnitude' in base_l)
        needs_reasoning_off = is_magnitude or (is_local and any(x in model_l for x in ('qwen3', 'qwen-3', 'deepseek', 'gpt-oss')))
        if needs_reasoning_off:
            extra['reasoning_effort'] = 'none'
        for i in range(5):
            t0 = time.perf_counter()
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools,
                tool_choice='auto',
                temperature=0.3,
                max_tokens=max_tokens,
                **extra,
            )
            if i == 0:
                llm_ttft_ms = (time.perf_counter() - t0) * 1000
            msg = resp.choices[0].message
            if msg.tool_calls:
                messages.append({'role': 'assistant', 'content': msg.content or '', 'tool_calls': [tc.model_dump() for tc in msg.tool_calls]})
                for tc in msg.tool_calls:
                    name = tc.function.name
                    try:
                        args = json.loads(tc.function.arguments or '{}')
                    except Exception:
                        args = {}
                    await self.bus.publish('tool_started', {'name': name, 'args': args})
                    t_tool = time.perf_counter()
                    try:
                        result = await self._execute_tool(name, args)
                    except Exception as e:
                        result = {'error': str(e)}
                    tool_exec_ms += (time.perf_counter() - t_tool) * 1000
                    if isinstance(result, dict) and (result.get('error') or result.get('cancelled')):
                        tool_errors += 1
                    self._remember_tool(name)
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
            if on_sentence:
                for part in [p.strip() for p in re.split(r'(?<=[.!?])\s+', content) if p.strip()]:
                    await self._emit_sentence(on_sentence, part)
            return content, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, True
        return 'I hit the tool-call limit. Please try a simpler request.', tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, False

    async def _run_llm_stream_loop(self, *, client, model: str, messages: list[dict[str, Any]], route: str,
                                   tools: list[dict[str, Any]], on_sentence) -> tuple[str, list[dict[str, Any]], float, float, int, bool]:
        tool_calls_made: list[dict[str, Any]] = []
        tool_exec_ms = 0.0
        llm_ttft_ms = 0.0
        tool_errors = 0
        max_tokens = self._llm_max_tokens()
        extra: dict[str, Any] = {}
        route_l = (route or '').lower()
        model_l = (model or '').lower()
        base_l = str(getattr(client, 'base_url', '') or '').lower()
        is_local = any(x in route_l for x in ('ollama', 'offline', 'local'))
        is_magnitude = ('10100' in base_l) or ('magnitude' in base_l)
        needs_reasoning_off = is_magnitude or (is_local and any(x in model_l for x in ('qwen3', 'qwen-3', 'deepseek', 'gpt-oss')))
        if needs_reasoning_off:
            extra['reasoning_effort'] = 'none'
        for i in range(5):
            t0 = time.perf_counter()
            content_parts: list[str] = []
            pending = ''
            tc_acc: dict[int, dict[str, str]] = {}
            emitted_any = False
            finish_reason = None
            got_chunk = False
            try:
                stream = client.chat.completions.create(
                    model=model,
                    messages=messages,
                    tools=tools,
                    tool_choice='auto',
                    temperature=0.3,
                    max_tokens=max_tokens,
                    stream=True,
                    **extra,
                )
                for chunk in stream:
                    if not getattr(chunk, 'choices', None):
                        continue
                    if not got_chunk:
                        got_chunk = True
                        if i == 0:
                            llm_ttft_ms = (time.perf_counter() - t0) * 1000
                    choice = chunk.choices[0]
                    if getattr(choice, 'finish_reason', None):
                        finish_reason = choice.finish_reason
                    delta = getattr(choice, 'delta', None)
                    if delta is None:
                        continue
                    piece = getattr(delta, 'content', None)
                    if piece:
                        if i == 0 and llm_ttft_ms == 0.0:
                            llm_ttft_ms = (time.perf_counter() - t0) * 1000
                        content_parts.append(piece)
                        pending += piece
                        sentences, pending = self._extract_sentences(pending, flush=False)
                        for s in sentences:
                            emitted_any = True
                            await self._emit_sentence(on_sentence, s)
                    for tc in (getattr(delta, 'tool_calls', None) or []):
                        idx_raw = getattr(tc, 'index', None)
                        tc_id = getattr(tc, 'id', None)
                        if idx_raw is not None:
                            idx = int(idx_raw)
                        elif tc_id:
                            existing = next((k for k, v in tc_acc.items() if v.get('id') == str(tc_id)), None)
                            idx = existing if existing is not None else ((max(tc_acc) + 1) if tc_acc else 0)
                        else:
                            idx = max(tc_acc) if tc_acc else 0
                        slot = tc_acc.setdefault(idx, {'id': '', 'name': '', 'arguments': '', 'extra_content': None})
                        if tc_id:
                            slot['id'] = str(tc_id)
                        try:
                            tc_extra = tc.model_dump().get('extra_content')
                        except Exception:
                            tc_extra = getattr(tc, 'extra_content', None)
                        if tc_extra:
                            slot['extra_content'] = tc_extra
                        fn = getattr(tc, 'function', None)
                        if fn is not None:
                            if getattr(fn, 'name', None):
                                slot['name'] += str(fn.name)
                            if getattr(fn, 'arguments', None):
                                slot['arguments'] += str(fn.arguments)
            except Exception as e:
                low_err = str(e).lower()
                is_net_or_timeout = any(k in low_err for k in ('timed out', 'timeout', 'connection', '401', '403', '429'))
                if not emitted_any and not content_parts and not tc_acc and not is_net_or_timeout:
                    logger.warning('Streaming LLM call failed (%s); retrying non-streaming.', e)
                    return await self._run_llm_loop(
                        client=client, model=model, messages=list(messages), route=route,
                        tools=tools, on_sentence=on_sentence,
                    )
                raise

            if tc_acc:
                calls = []
                for idx in sorted(tc_acc):
                    slot = tc_acc[idx]
                    if not slot.get('name'):
                        continue
                    raw_args = slot.get('arguments') or '{}'
                    try:
                        args = json.loads(raw_args)
                    except Exception:
                        args = {}
                    call_id = slot.get('id') or f'call_{i}_{idx}'
                    entry = {'id': call_id, 'type': 'function',
                             'function': {'name': slot['name'], 'arguments': raw_args}}
                    if slot.get('extra_content'):
                        entry['extra_content'] = slot['extra_content']
                    calls.append(entry)
                    # execute sequentially below after storing normalized args
                if calls:
                    messages.append({'role': 'assistant', 'content': ''.join(content_parts) or '', 'tool_calls': calls})
                    for c in calls:
                        name = c['function']['name']
                        try:
                            args = json.loads(c['function']['arguments'] or '{}')
                        except Exception:
                            args = {}
                        await self.bus.publish('tool_started', {'name': name, 'args': args})
                        t_tool = time.perf_counter()
                        try:
                            result = await self._execute_tool(name, args)
                        except Exception as e:
                            result = {'error': str(e)}
                        tool_exec_ms += (time.perf_counter() - t_tool) * 1000
                        if isinstance(result, dict) and (result.get('error') or result.get('cancelled')):
                            tool_errors += 1
                        self._remember_tool(name)
                        tool_calls_made.append({'name': name, 'args': args, 'result': result})
                        await self.bus.publish('tool_finished', {'name': name, 'args': args, 'result': result})
                        messages.append({'role': 'tool', 'tool_call_id': c['id'], 'content': json.dumps(result, ensure_ascii=False)})
                    continue

            content = ''.join(content_parts).strip()
            if not content:
                if i < 4:
                    messages.append({'role': 'assistant', 'content': ''})
                    messages.append({'role': 'user', 'content': 'Reply with a short plain-text answer only.'})
                    continue
                raise RuntimeError(f'LLM returned empty content (finish_reason={finish_reason})')
            tail = pending.strip()
            if tail:
                await self._emit_sentence(on_sentence, tail)
            elif on_sentence and not emitted_any:
                await self._emit_sentence(on_sentence, content)
            return content, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, True
        return 'I hit the tool-call limit. Please try a simpler request.', tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, False

    async def handle_text(self, text: str, on_sentence=None) -> AgentResponse:
        started = time.perf_counter()
        try:
            from tools.vision_fallback import reset_turn_ui_actions
            reset_turn_ui_actions()
        except Exception:
            pass
        text = (text or '').strip()
        if not text:
            return AgentResponse(text='I did not catch that.', tool_calls=[], route='fast_local')
        try:
            from core.intent_normalizer import normalize_command_text
            text = normalize_command_text(text)
        except Exception:
            pass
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

        selected_tools = self._select_tool_schemas(text)

        async def _run_round(client, model, route):
            if on_sentence is not None:
                return await self._run_llm_stream_loop(
                    client=client, model=model, messages=list(messages), route=route,
                    tools=selected_tools, on_sentence=on_sentence,
                )
            return await self._run_llm_loop(
                client=client, model=model, messages=list(messages), route=route, tools=selected_tools,
            )

        tool_calls_made: list[dict[str, Any]] = []
        route = 'cloud'
        llm_ttft_ms = 0.0
        tool_exec_ms = 0.0
        tool_errors = 0
        cloud_err = None

        await self._maybe_recover_connectivity()
        client = None if self.connectivity.is_offline() else self._ensure_client()

        if client is not None:
            for attempt in range(2):
                try:
                    final, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, ok = await _run_round(
                        client, self.settings.llm_model, 'cloud')
                    route = 'cloud'
                    await self.connectivity.mark_online('cloud_ok')
                    self.memory.log_turn('user', text)
                    self.memory.log_turn('assistant', final)
                    await self.bus.publish('assistant_text', {'text': final, 'fast_lane': False, 'route': route})
                    await self.state.set_state(AssistantState.IDLE, reason='llm_done')
                    total_ms = (time.perf_counter() - started) * 1000
                    self._record_telemetry(user_text=text, route=route, llm_ttft_ms=llm_ttft_ms, tool_exec_ms=tool_exec_ms,
                                           total_ms=total_ms, tool_ok=(tool_errors == 0 and ok), tool_errors=tool_errors,
                                           meta={'tool_count': len(tool_calls_made), 'tool_schemas': len(selected_tools),
                                                 'cloud_attempt': attempt + 1})
                    return AgentResponse(text=final, tool_calls=tool_calls_made, fast_lane=False, route=route)
                except Exception as e:
                    cloud_err = e
                    transient = self._is_transient_cloud_error(e)
                    if transient and attempt == 0:
                        logger.warning('Cloud LLM transient error (retrying once): %s', e)
                        await asyncio.sleep(0.6)
                        continue
                    logger.warning('Cloud LLM failed, attempting offline failover: %s', e)
                    await self.connectivity.mark_offline('cloud_error')
                    break

        # Offline/local failover (only when cloud was attempted/failed or we are in offline mode)
        should_try_ollama = self.connectivity.is_offline() or cloud_err is not None
        if should_try_ollama:
            ollama = self._ensure_ollama_client()
            if ollama is not None:
                try:
                    final, tool_calls_made, llm_ttft_ms, tool_exec_ms, tool_errors, ok = await _run_round(
                        ollama, getattr(self.settings, 'ollama_model', 'llama3.2') or 'llama3.2', 'offline_ollama')
                    route = 'offline_ollama'
                    self.memory.log_turn('user', text)
                    self.memory.log_turn('assistant', final)
                    await self.bus.publish('assistant_text', {'text': final, 'fast_lane': False, 'route': route})
                    await self.state.set_state(AssistantState.IDLE, reason='ollama_done')
                    total_ms = (time.perf_counter() - started) * 1000
                    self._record_telemetry(user_text=text, route=route, llm_ttft_ms=llm_ttft_ms, tool_exec_ms=tool_exec_ms,
                                           total_ms=total_ms, tool_ok=(tool_errors == 0 and ok), tool_errors=tool_errors,
                                           meta={'tool_count': len(tool_calls_made), 'cloud_error': str(cloud_err) if cloud_err else '',
                                                 'tool_schemas': len(selected_tools)})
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
