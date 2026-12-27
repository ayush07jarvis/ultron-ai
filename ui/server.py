from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from config import load_settings, Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate
from core.state import StateMachine, AssistantState
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from tools.system_tools import register_system_tools
from tools.memory_tools import register_memory_tools
from tools.app_tools import register_app_tools
from tools.windows_launcher import register_windows_launcher_tools
from tools.discord_desktop import register_discord_desktop_tools
from tools.vision_fallback import register_desktop_ui_tools
from tools.web_media_tools import register_web_media_tools
from tools.web_search import register_web_search_tools
from tools.web_reader import register_web_reader_tools
from tools.web_research import register_web_research_tools
from tools.web_browser import register_web_browser_tools
from tools.vision_tools import register_vision_tools
from tools.workspace_tools import register_workspace_tools
from tools.productivity_tools import register_productivity_tools
from tools.protocols import ProtocolManager, register_protocol_tools
from tools.watchdogs import register_watchdog_tools
from tools.rag_tools import register_rag_tools
from core.mcp_supervisor import MCPClientManager
from voice.voiceprint import VoiceprintEngine
from core.telegram_bridge import TelegramBridge
from core.missions import MissionStore, MissionManager
from tools.mission_tools import register_mission_tools
from memory.timeline import PrivacyController, TimelineStore, TimelineSampler
from memory.episodic import EpisodicMemory
from tools.timeline_tools import register_timeline_tools
from core.briefing import BriefingManager
from core.focus_shield import FocusShield
from tools.briefing_tools import register_briefing_tools
from memory.contacts import ContactStore
from tools.contact_tools import register_contact_tools
from tools.email_tools import register_email_tools
from tools.call_tools import register_call_tools
from tools.instagram_tools import register_instagram_tools
from tools.whatsapp_tools import register_whatsapp_tools
from core.comms_hub import CommsHub
from tools.comms_tools import register_comms_tools
from core.telephony import TelephonyManager
from core.escalation import CallEscalationManager
from core.email_watcher import EmailWatcher

logger = logging.getLogger(__name__)


class UltronRuntime:
    def __init__(self):
        self.settings: Settings = load_settings()
        try:
            from core.user_prefs import UserPrefs
            self.user_prefs = UserPrefs('data/user_prefs.json')
            self.user_prefs.load()
            self.user_prefs.apply_to_settings(self.settings)
        except Exception as e:
            logger.warning('User prefs load failed (using defaults): %s', e)
            self.user_prefs = None
        self.bus = EventBus()
        self.state = StateMachine(self.bus)
        self.safety = SafetyGate(self.bus)
        self.memory = MemoryStore(self.settings.memory_db_path)
        self.privacy = PrivacyController(self.bus)
        self.timeline_store = TimelineStore(self.settings.memory_db_path)
        self.episodic = EpisodicMemory(self.settings.memory_db_path, bus=self.bus)
        self.focus_shield = FocusShield(bus=self.bus, enabled=self.settings.focus_shield_enabled,
                                        call_processes=[x.strip() for x in self.settings.focus_shield_processes.split(',') if x.strip()])
        self.registry = ToolRegistry()
        register_system_tools(self.registry)
        register_memory_tools(self.registry, self.memory)
        register_app_tools(self.registry)
        register_windows_launcher_tools(self.registry)
        register_web_media_tools(self.registry, self.settings)
        register_web_search_tools(self.registry, prefs=self.user_prefs)
        register_web_reader_tools(self.registry)
        register_web_research_tools(self.registry, bus=self.bus, prefs=self.user_prefs)
        register_web_browser_tools(self.registry)
        register_vision_tools(self.registry, self.settings, privacy=self.privacy)
        register_workspace_tools(self.registry, self.settings)
        self.productivity = register_productivity_tools(self.registry, self.settings, self.bus, focus_shield=self.focus_shield, register_send_email=False)
        self.contacts = ContactStore(self.settings.memory_db_path)
        if os.environ.get('ULTRON_DEMO_MODE') == '1' or bool(getattr(self.settings, 'demo_mode', False)):
            try:
                from memory.contacts import seed_demo_contacts
                seed_demo_contacts(self.contacts)
            except Exception as e:
                logger.warning('Demo contacts seed failed: %s', e)
        register_contact_tools(self.registry, self.contacts)
        self.email_hub = register_email_tools(self.registry, self.settings, contacts=self.contacts, bus=self.bus)
        self.agent = Agent(self.settings, self.bus, self.state, self.registry, self.memory, self.safety)
        register_discord_desktop_tools(self.registry, agent=self.agent)
        register_desktop_ui_tools(self.registry, agent=self.agent)
        self.agent.productivity = self.productivity
        self.agent.focus_shield = self.focus_shield
        self.agent.privacy_controller = self.privacy
        self.agent.timeline_store = self.timeline_store
        self.agent.episodic_memory = self.episodic
        self.agent.contacts = self.contacts
        self.agent.email_hub = self.email_hub
        try:
            self.telephony = TelephonyManager(settings=self.settings, bus=self.bus, agent=self.agent, contacts=self.contacts)
            self.escalation = CallEscalationManager(settings=self.settings, bus=self.bus, telephony=self.telephony, safety=self.safety)
            self.safety.set_escalation(self.escalation)
            register_call_tools(self.registry, self.telephony, contacts=self.contacts, settings=self.settings)
            self.agent.telephony = self.telephony
            self.agent.escalation = self.escalation
        except Exception as e:
            logger.warning('Telephony init failed (isolated): %s', e)
            self.telephony = None
            self.escalation = None
        try:
            self.email_watcher = EmailWatcher(email_hub=self.email_hub, bus=self.bus, focus_shield=self.focus_shield, poll_interval_sec=int(getattr(self.settings, 'email_poll_interval_sec', 0) or 0))
            self.email_watcher.start()
            self.agent.email_watcher = self.email_watcher
        except Exception as e:
            logger.warning('Email watcher init failed (isolated): %s', e)
            self.email_watcher = None
        try:
            self.instagram = register_instagram_tools(self.registry, self.settings, bus=self.bus, contacts=self.contacts)
            self.agent.instagram = self.instagram
        except Exception as e:
            logger.warning('Instagram init failed (isolated): %s', e)
            self.instagram = None
        try:
            self.whatsapp = register_whatsapp_tools(self.registry, self.settings, bus=self.bus, contacts=self.contacts, agent=self.agent)
            self.agent.whatsapp = self.whatsapp
        except Exception as e:
            logger.warning('WhatsApp init failed (isolated): %s', e)
            self.whatsapp = None
        try:
            self.comms_hub = CommsHub(email_hub=getattr(self,'email_hub',None), telephony=getattr(self,'telephony',None), instagram=getattr(self,'instagram',None), whatsapp=getattr(self,'whatsapp',None), contacts=self.contacts, bus=self.bus, settings=self.settings)
            register_comms_tools(self.registry, self.comms_hub)
            self.agent.comms_hub = self.comms_hub
        except Exception as e:
            logger.warning('Comms hub init failed (isolated): %s', e)
            self.comms_hub = None
        # Milestone 5
        self.protocol_manager = ProtocolManager('protocols.json', executor=self.agent._execute_tool, registry=self.registry)
        register_protocol_tools(self.registry, self.protocol_manager)
        try:
            from tools.skill_forge import register_skill_forge_tools
            register_skill_forge_tools(self.registry, self.protocol_manager)
            self.agent.protocol_manager = self.protocol_manager
        except Exception as e:
            logger.warning('Skill forge init failed (isolated): %s', e)
        register_watchdog_tools(self.registry, self.bus, focus_shield=self.focus_shield)
        register_rag_tools(self.registry, self.settings)
        self.mcp = None
        if getattr(self.settings, 'enable_mcp', False):
            try:
                self.mcp = MCPClientManager('mcp_servers.json', bus=self.bus)
                self.mcp.start_and_register(self.registry, user_prefs=self.user_prefs)
                self.agent.mcp_manager = self.mcp
            except Exception as e:
                self.mcp = None
                logger.warning('MCP init failed (isolated): %s', e)
        try:
            self.voiceprint = VoiceprintEngine(
                mode=self.settings.voiceprint_mode,
                threshold=self.settings.voiceprint_threshold,
                path=self.settings.voiceprint_path,
            )
        except Exception as e:
            logger.warning('Voiceprint init failed (disabled): %s', e)
            self.voiceprint = VoiceprintEngine(mode='off')
        self.mission_manager = None
        try:
            mission_store = MissionStore(self.settings.memory_db_path)
            self.mission_manager = MissionManager(
                store=mission_store,
                bus=self.bus,
                tool_executor=self.agent._execute_tool,
                tool_tier_lookup=lambda name: (self.registry.get(name).tier if self.registry.get(name) else 1),
                focus_shield=self.focus_shield,
            )
            register_mission_tools(self.registry, self.mission_manager, agent=self.agent)
            self.agent.mission_manager = self.mission_manager
        except Exception as e:
            logger.warning('Mission system init failed (isolated): %s', e)
            self.mission_manager = None

        try:
            self.briefing = BriefingManager(
                db_path=self.settings.memory_db_path,
                bus=self.bus,
                enabled=self.settings.daily_briefing_enabled,
                reminder_provider=lambda: self.productivity.list_reminders() if getattr(self, 'productivity', None) else [],
                mission_store=getattr(self, 'mission_store', None),
            )
            register_briefing_tools(self.registry, self.briefing)
            self.agent.briefing = self.briefing
        except Exception as e:
            logger.warning('Briefing init failed (isolated): %s', e)
            self.briefing = None
        try:
            register_timeline_tools(self.registry, self.timeline_store, self.privacy, self.episodic, self.memory)
            self.timeline_sampler = TimelineSampler(self.timeline_store, self.privacy, interval_seconds=self.settings.timeline_interval_seconds, retention_hours=self.settings.timeline_retention_hours)
            async def _on_state_changed(ev):
                await self.episodic.on_state_changed(ev, self.memory)
            self.bus.subscribe('state_changed', _on_state_changed)
        except Exception as e:
            logger.warning('Timeline/episodic init failed (isolated): %s', e)
            self.timeline_sampler = None
        self.telegram = None
        try:
            self.telegram = TelegramBridge(settings=self.settings, agent=self.agent, bus=self.bus, safety=self.safety)
        except Exception as e:
            logger.warning('Telegram bridge init failed (isolated): %s', e)
            self.telegram = None
        self.routine_store = None
        self.routine_runner = None
        self.abort_hotkey = None
        try:
            from core.routines import RoutineStore, RoutineRunner, register_routine_tools
            from core.abort_hotkey import GlobalAbortHotkey
            self.routine_store = RoutineStore(self.user_prefs)
            self.routine_runner = RoutineRunner(store=self.routine_store, registry=self.registry, bus=self.bus, prefs=self.user_prefs)
            register_routine_tools(self.registry, self.routine_runner)
            self.agent.routine_runner = self.routine_runner
            hk_str = str((self.user_prefs.data if self.user_prefs else {}).get('abort_hotkey') or '<ctrl>+<alt>+x')
            self.abort_hotkey = GlobalAbortHotkey(routine_runner=self.routine_runner, hotkey=hk_str)
            if not os.environ.get('PYTEST_CURRENT_TEST'):
                self.abort_hotkey.start()
        except Exception as e:
            logger.warning('Routine runner init failed (isolated): %s', e)
        self.clients: list[asyncio.Queue] = []
        self._server_loop: asyncio.AbstractEventLoop | None = None
        self._voice_thread: threading.Thread | None = None
        self._voice_loop = None
        self._subscribe()

    def _subscribe(self):
        async def handler(event):
            await self._broadcast(event)
            # also emit generic artifact for tool finished
            if event.get('type') == 'tool_finished':
                await self._broadcast({'type':'artifact','payload':{'kind':'tool_result','name':event['payload'].get('name'),'result':event['payload'].get('result')}, 'ts': event.get('ts')})
        self.bus.subscribe('*', handler)

    async def _broadcast(self, event: dict[str, Any]):
        dead = []
        for q in list(self.clients):
            try:
                loop = self._server_loop
                if loop and loop.is_running():
                    loop.call_soon_threadsafe(q.put_nowait, event)
                else:
                    q.put_nowait(event)
            except Exception:
                dead.append(q)
        for q in dead:
            try:
                self.clients.remove(q)
            except ValueError:
                pass

    def start_voice_background(self):
        if not self.settings.enable_voice:
            logger.info('Voice disabled by config.')
            return
        def run():
            try:
                from voice.loop import VoiceLoop
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                v = VoiceLoop(settings=self.settings, bus=self.bus, state=self.state, registry=self.registry, memory=self.memory, agent=self.agent, safety=self.safety)
                self._voice_loop = v
                loop.run_until_complete(v.run())
            except Exception as e:
                logger.warning('Voice loop unavailable: %s', e)
        t = threading.Thread(target=run, daemon=True, name='ultron-voice')
        t.start()
        self._voice_thread = t


runtime = UltronRuntime()
STATIC_DIR = Path(__file__).resolve().parent / 'static'


@asynccontextmanager
async def lifespan(_app: FastAPI):
    import os
    runtime._server_loop = asyncio.get_running_loop()
    # apply persisted prefs that need runtime-side activation
    try:
        desired_privacy = bool(getattr(runtime.settings, 'privacy_mode_default', False))
        if desired_privacy != runtime.privacy.is_private():
            await runtime.privacy.set_privacy_mode(desired_privacy, reason='startup_pref')
    except Exception:
        pass
    try:
        if getattr(runtime, 'focus_shield', None):
            if bool(getattr(runtime.settings, 'focus_shield_enabled', True)):
                runtime.focus_shield.enabled = True
            else:
                runtime.focus_shield.enabled = False
    except Exception:
        pass
    try:
        await runtime.bus.publish('voiceprint_status', runtime.voiceprint.status_payload(None))
    except Exception:
        pass
    try:
        await runtime.bus.publish('privacy_mode_changed', {'enabled': runtime.privacy.is_private(), 'reason': 'startup'})
    except Exception:
        pass
    try:
        await runtime.bus.publish('focus_shield_changed', runtime.focus_shield.status())
    except Exception:
        pass
    # start voice loop in background thread (non-blocking, degrades cleanly)
    if not os.environ.get('PYTEST_CURRENT_TEST'):
        try:
            if runtime.telegram:
                runtime.telegram.start_background()
        except Exception as e:
            logger.warning('Telegram startup failed: %s', e)
        try:
            if runtime.mission_manager:
                await runtime.mission_manager.resume_unfinished()
        except Exception as e:
            logger.warning('Mission resume failed: %s', e)
        try:
            if runtime.timeline_sampler and runtime.settings.timeline_enabled:
                runtime.timeline_sampler.start()
        except Exception as e:
            logger.warning('Timeline sampler start failed: %s', e)
        try:
            runtime.focus_shield.start()
        except Exception as e:
            logger.warning('Focus shield start failed: %s', e)
        try:
            runtime.start_voice_background()
        except Exception as e:
            logger.warning('Voice startup failed: %s', e)
    yield


app = FastAPI(title='ULTRON HUD', lifespan=lifespan)
app.mount('/static', StaticFiles(directory=str(STATIC_DIR)), name='static')


@app.get('/')
async def index():
    html = (STATIC_DIR / 'index.html').read_text(encoding='utf-8')
    return HTMLResponse(html)


@app.get('/api/status')
async def status():
    vp = {}
    try:
        vp = runtime.voiceprint.status_payload(None)
    except Exception:
        vp = {'state': 'OFF', 'enrolled': False, 'mode': 'off'}
    connectivity = 'ONLINE'
    try:
        connectivity = runtime.agent.connectivity.mode
    except Exception:
        pass
    mcp_status = None
    try:
        if getattr(runtime, 'mcp', None):
            mcp_status = runtime.mcp.get_status()
    except Exception:
        mcp_status = None
    prefs = {}
    try:
        if getattr(runtime, 'user_prefs', None):
            prefs = runtime.user_prefs.data
    except Exception:
        prefs = {}
    return {
        'state': runtime.state.state.value,
        'assistant': runtime.settings.assistant_name,
        'sfx_volume': runtime.settings.sfx_volume,
        'voice_volume': runtime.settings.voice_volume,
        'fx_enabled': runtime.settings.fx_enabled,
        'mic_device': runtime.settings.mic_device,
        'speaker_device': getattr(runtime.settings, 'speaker_device', ''),
        'voiceprint': vp,
        'connectivity': connectivity,
        'privacy_mode': runtime.privacy.is_private(),
        'mcp_status': mcp_status,
        'focus_shield': runtime.focus_shield.status() if getattr(runtime, 'focus_shield', None) else None,
        'call_active': (runtime.telephony.active_call() if getattr(runtime, 'telephony', None) else None),
        'settings': {
            'tts_voice': getattr(runtime.settings, 'voice_name', 'en-US-ChristopherNeural'),
            'tts_speech_rate': int(getattr(runtime.settings, 'tts_speech_rate', 0) or 0),
            'fx_enabled': bool(getattr(runtime.settings, 'fx_enabled', False)),
            'fx_depth': float(getattr(runtime.settings, 'fx_depth', 0.35) or 0.35),
            'listen_window_seconds': int(getattr(runtime.settings, 'listen_window_seconds', 60) or 60),
            'voiceprint_mode': str(getattr(runtime.settings, 'voiceprint_mode', 'auto') or 'auto'),
            'privacy_mode': runtime.privacy.is_private(),
            'focus_shield_enabled': bool(getattr(runtime.focus_shield, 'enabled', True)) if getattr(runtime, 'focus_shield', None) else bool(getattr(runtime.settings, 'focus_shield_enabled', True)),
            'daily_briefing_enabled': bool(getattr(getattr(runtime, 'briefing', None), 'enabled', getattr(runtime.settings, 'daily_briefing_enabled', True))),
            'default_visual_mode': str(getattr(runtime.settings, 'default_visual_mode', prefs.get('default_visual_mode', 'orb')) or 'orb'),
            'auto_tuck_on_standby': bool(getattr(runtime.settings, 'auto_tuck_on_standby', prefs.get('auto_tuck_on_standby', False))),
            'call_verify_enabled': bool(getattr(runtime.settings, 'call_verify_enabled', False)),
            'call_verify_delay_sec': int(getattr(runtime.settings, 'call_verify_delay_sec', 25) or 25),
            'call_answer_mode': str(getattr(runtime.settings, 'call_answer_mode', 'screen') or 'screen'),
            'sfx_volume': runtime.settings.sfx_volume,
            'voice_volume': runtime.settings.voice_volume,
            'mic_device': runtime.settings.mic_device,
            'speaker_device': getattr(runtime.settings, 'speaker_device', ''),
        },
    }


@app.get('/api/events')
async def events(request: Request):
    q: asyncio.Queue = asyncio.Queue()
    runtime.clients.append(q)
    # send initial state
    await q.put({'type':'state_changed','payload':{'from':runtime.state.state.value,'to':runtime.state.state.value,'reason':'init'},'ts':time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})

    async def gen():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ': ping\n\n'
        finally:
            try:
                runtime.clients.remove(q)
            except ValueError:
                pass

    return StreamingResponse(gen(), media_type='text/event-stream')


@app.post('/api/text')
async def api_text(req: Request):
    body = await req.json()
    text = (body.get('text') or '').strip()
    if not text:
        return JSONResponse({'ok': False, 'error': 'empty text'}, status_code=400)

    async def run():
        try:
            async def on_sentence(sentence: str):
                await runtime.bus.publish('assistant_partial', {'text': sentence, 'source': 'text_api'})
            await runtime.agent.handle_text(text, on_sentence=on_sentence)
        except Exception as e:
            await runtime.bus.publish('error', {'message': str(e)})
    asyncio.create_task(run())
    return {'ok': True}


@app.post('/api/confirm')
async def api_confirm(req: Request):
    body = await req.json()
    req_id = body.get('id')
    approved = bool(body.get('approved'))
    ok = runtime.safety.resolve(req_id, approved, resolved_via='hud')
    return {'ok': ok, 'id': req_id, 'approved': approved}


def _settings_payload() -> dict[str, Any]:
    return {
        'sfx_volume': runtime.settings.sfx_volume,
        'voice_volume': runtime.settings.voice_volume,
        'fx_enabled': bool(runtime.settings.fx_enabled),
        'fx_depth': float(getattr(runtime.settings, 'fx_depth', 0.35) or 0.35),
        'mic_device': runtime.settings.mic_device,
        'speaker_device': getattr(runtime.settings, 'speaker_device', ''),
        'tts_voice': getattr(runtime.settings, 'voice_name', 'en-US-ChristopherNeural'),
        'tts_speech_rate': int(getattr(runtime.settings, 'tts_speech_rate', 0) or 0),
        'listen_window_seconds': int(getattr(runtime.settings, 'listen_window_seconds', 60) or 60),
        'voiceprint_mode': str(getattr(runtime.settings, 'voiceprint_mode', 'auto') or 'auto'),
        'privacy_mode': runtime.privacy.is_private(),
        'focus_shield_enabled': bool(getattr(runtime.focus_shield, 'enabled', True)) if getattr(runtime, 'focus_shield', None) else bool(getattr(runtime.settings, 'focus_shield_enabled', True)),
        'daily_briefing_enabled': bool(getattr(getattr(runtime, 'briefing', None), 'enabled', getattr(runtime.settings, 'daily_briefing_enabled', True))),
        'default_visual_mode': str(getattr(runtime.settings, 'default_visual_mode', 'wake') or 'wake'),
        'call_verify_enabled': bool(getattr(runtime.settings, 'call_verify_enabled', False)),
        'call_verify_delay_sec': int(getattr(runtime.settings, 'call_verify_delay_sec', 25) or 25),
        'call_answer_mode': str(getattr(runtime.settings, 'call_answer_mode', 'screen') or 'screen'),
        'call_active': bool(getattr(getattr(runtime,'telephony',None),'active_call',False)),
        'auto_tuck_on_standby': bool(getattr(runtime.settings, 'auto_tuck_on_standby', False)),
    }


def _apply_live_settings(changed: set[str]) -> None:
    vl = getattr(runtime, '_voice_loop', None)
    tts = getattr(vl, 'tts', None) if vl else None
    if tts:
        if 'voice_volume' in changed:
            tts.voice_volume = runtime.settings.voice_volume
        if 'sfx_volume' in changed:
            tts.sfx_volume = runtime.settings.sfx_volume
        if 'fx_enabled' in changed:
            tts.fx_enabled = bool(runtime.settings.fx_enabled)
        if 'fx_depth' in changed:
            tts.fx_depth = float(getattr(runtime.settings, 'fx_depth', 0.35) or 0.35)
        if 'speaker_device' in changed:
            tts.speaker_device = getattr(runtime.settings, 'speaker_device', '')
        if 'tts_voice' in changed:
            tts.voice = getattr(runtime.settings, 'voice_name', tts.voice)
        if 'tts_speech_rate' in changed:
            tts.speech_rate = int(getattr(runtime.settings, 'tts_speech_rate', 0) or 0)
    if vl and getattr(vl, 'listener', None) and 'mic_device' in changed:
        vl.listener.mic_device = runtime.settings.mic_device
    if vl and getattr(vl, 'voiceprint', None) and 'voiceprint_mode' in changed:
        vl.voiceprint.configured_mode = str(getattr(runtime.settings, 'voiceprint_mode', 'auto') or 'auto').strip().lower()
    if getattr(runtime, 'voiceprint', None) and 'voiceprint_mode' in changed:
        runtime.voiceprint.configured_mode = str(getattr(runtime.settings, 'voiceprint_mode', 'auto') or 'auto').strip().lower()
    if getattr(runtime, 'briefing', None) and 'daily_briefing_enabled' in changed:
        runtime.briefing.enabled = bool(getattr(runtime.settings, 'daily_briefing_enabled', True))


@app.get('/api/settings')
async def api_settings_get():
    return {'ok': True, **_settings_payload()}


@app.post('/api/settings')
async def api_settings(req: Request):
    body = await req.json()
    changed: set[str] = set()
    if 'sfx_volume' in body:
        runtime.settings.sfx_volume = max(0.0, min(1.0, float(body['sfx_volume'])))
        changed.add('sfx_volume')
    if 'voice_volume' in body:
        runtime.settings.voice_volume = max(0.0, min(1.0, float(body['voice_volume'])))
        changed.add('voice_volume')
    if 'fx_enabled' in body:
        runtime.settings.fx_enabled = bool(body['fx_enabled'])
        changed.add('fx_enabled')
    if 'fx_depth' in body:
        runtime.settings.fx_depth = max(0.0, min(1.0, float(body['fx_depth'])))
        changed.add('fx_depth')
    if 'mic_device' in body:
        runtime.settings.mic_device = str(body.get('mic_device') or '').strip()
        changed.add('mic_device')
    if 'speaker_device' in body:
        runtime.settings.speaker_device = str(body.get('speaker_device') or '').strip()
        changed.add('speaker_device')
    if 'tts_voice' in body:
        from core.user_prefs import VOICE_CHOICES
        v = str(body.get('tts_voice') or '').strip()
        if v in VOICE_CHOICES:
            runtime.settings.voice_name = v
            changed.add('tts_voice')
    if 'tts_speech_rate' in body:
        runtime.settings.tts_speech_rate = int(max(-30, min(30, int(body['tts_speech_rate']))))
        changed.add('tts_speech_rate')
    if 'listen_window_seconds' in body:
        runtime.settings.listen_window_seconds = int(max(15, min(120, int(body['listen_window_seconds']))))
        changed.add('listen_window_seconds')
    if 'voiceprint_mode' in body:
        mode = str(body.get('voiceprint_mode') or '').strip().lower()
        if mode in {'off', 'confirm_only', 'strict', 'auto'}:
            runtime.settings.voiceprint_mode = mode
            changed.add('voiceprint_mode')
    if 'daily_briefing_enabled' in body:
        runtime.settings.daily_briefing_enabled = bool(body['daily_briefing_enabled'])
        changed.add('daily_briefing_enabled')
    if 'auto_tuck_on_standby' in body:
        runtime.settings.auto_tuck_on_standby = bool(body['auto_tuck_on_standby'])
        changed.add('auto_tuck_on_standby')
    if 'default_visual_mode' in body:
        vm = str(body.get('default_visual_mode') or '').strip().lower()
        if vm in {'wake', 'orb', 'eyes'}:
            runtime.settings.default_visual_mode = vm
            changed.add('default_visual_mode')

    if 'call_verify_enabled' in body:
        runtime.settings.call_verify_enabled = bool(body['call_verify_enabled'])
        changed.add('call_verify_enabled')
    if 'call_verify_delay_sec' in body:
        runtime.settings.call_verify_delay_sec = int(max(10, min(90, int(body['call_verify_delay_sec']))))
        changed.add('call_verify_delay_sec')
    if 'call_answer_mode' in body:
        cam = str(body.get('call_answer_mode') or '').strip().lower()
        if cam in {'screen','assistant','voicemail_only'}:
            runtime.settings.call_answer_mode = cam
            changed.add('call_answer_mode')

    # privacy/focus shield have side effects + their own events
    if 'privacy_mode' in body:
        await runtime.privacy.set_privacy_mode(bool(body['privacy_mode']), reason='settings_drawer')
        changed.add('privacy_mode')
    if 'focus_shield_enabled' in body:
        enabled = bool(body['focus_shield_enabled'])
        if getattr(runtime, 'focus_shield', None):
            runtime.focus_shield.enabled = enabled
            try:
                await runtime.bus.publish('focus_shield_changed', runtime.focus_shield.status())
            except Exception:
                pass
        runtime.settings.focus_shield_enabled = enabled
        changed.add('focus_shield_enabled')

    _apply_live_settings(changed)

    # persist non-secret prefs
    try:
        if getattr(runtime, 'user_prefs', None):
            pref_patch = {}
            for k in ['fx_enabled', 'listen_window_seconds', 'voiceprint_mode', 'privacy_mode', 'focus_shield_enabled',
                      'daily_briefing_enabled', 'auto_tuck_on_standby', 'default_visual_mode', 'tts_speech_rate', 'fx_depth', 'call_verify_enabled', 'call_verify_delay_sec', 'call_answer_mode']:
                if k in changed:
                    if k == 'privacy_mode':
                        pref_patch[k] = runtime.privacy.is_private()
                    elif k == 'voiceprint_mode':
                        pref_patch[k] = getattr(runtime.settings, 'voiceprint_mode', 'auto')
                    else:
                        pref_patch[k] = getattr(runtime.settings, k)
            if 'tts_voice' in changed:
                pref_patch['tts_voice'] = runtime.settings.voice_name
            if pref_patch:
                runtime.user_prefs.update(pref_patch)
                runtime.user_prefs.apply_to_settings(runtime.settings)
    except Exception as e:
        logger.warning('Failed to persist user prefs: %s', e)

    payload = _settings_payload()
    await runtime.bus.publish('settings_changed', payload)
    await runtime.bus.publish('settings_updated', {'settings': payload, 'changed': sorted(changed)})
    return {'ok': True, **payload}


@app.get('/api/audio-devices')
async def api_audio_devices():
    inputs = []
    outputs = []
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        for i, d in enumerate(devices):
            item = {
                'index': i,
                'name': d.get('name'),
                'hostapi': (hostapis[d.get('hostapi', 0)].get('name') if hostapis and d.get('hostapi') is not None and d.get('hostapi') < len(hostapis) else None),
                'max_input_channels': int(d.get('max_input_channels', 0) or 0),
                'max_output_channels': int(d.get('max_output_channels', 0) or 0),
                'default_samplerate': d.get('default_samplerate'),
            }
            if item['max_input_channels'] > 0:
                inputs.append(item)
            if item['max_output_channels'] > 0:
                outputs.append(item)
        try:
            default_in, default_out = sd.default.device
        except Exception:
            default_in, default_out = None, None
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e), 'inputs': [], 'outputs': []}, status_code=500)
    return {
        'ok': True,
        'inputs': inputs,
        'outputs': outputs,
        'default_input': default_in,
        'default_output': default_out,
        'selected_mic_device': runtime.settings.mic_device,
        'selected_speaker_device': getattr(runtime.settings, 'speaker_device', ''),
    }


@app.get('/api/telemetry')
async def api_telemetry(limit: int = 20):
    limit = max(1, min(int(limit), 50))
    try:
        rows = runtime.agent.telemetry.recent(limit=limit)
        summary = runtime.agent.telemetry.summary(limit=limit)
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e), 'turns': [], 'summary': {}}, status_code=500)
    return {'ok': True, 'turns': rows, 'summary': summary}


@app.get('/api/missions')
async def api_missions(limit: int = 20):
    try:
        mm = getattr(runtime, 'mission_manager', None)
        missions = mm.store.list_missions(limit=limit) if mm else []
        return {'ok': True, 'missions': missions}
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e), 'missions': []}, status_code=500)


@app.get('/api/privacy')
async def api_privacy_get():
    return {'ok': True, 'enabled': runtime.privacy.is_private()}


@app.post('/api/privacy')
async def api_privacy_set(req: Request):
    body = await req.json()
    enabled = bool(body.get('enabled'))
    payload = await runtime.privacy.set_privacy_mode(enabled, reason='hud_toggle')
    return {'ok': True, **payload}


@app.get('/api/focus_report')
async def api_focus_report(hours: int = 8):
    try:
        return {'ok': True, 'report': runtime.timeline_store.focus_report(hours=hours)}
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e)}, status_code=500)


@app.get('/api/mcp_status')
async def api_mcp_status():
    mcp = getattr(runtime, 'mcp', None)
    if not mcp:
        return {'ok': True, 'servers': []}
    try:
        return {'ok': True, **mcp.get_status()}
    except Exception as e:
        return JSONResponse({'ok': False, 'error': str(e), 'servers': []}, status_code=500)


@app.get('/api/focus_shield')
async def api_focus_shield_get():
    return {'ok': True, **runtime.focus_shield.status()}


@app.post('/api/focus_shield')
async def api_focus_shield_set(req: Request):
    body = await req.json()
    if 'toggle' in body and body.get('toggle'):
        st = runtime.focus_shield.toggle_manual_dnd()
    else:
        st = runtime.focus_shield.set_manual_dnd(bool(body.get('enabled')))
    return {'ok': True, **st}


@app.post('/api/shutdown')
async def api_shutdown():
    """Request ULTRON shutdown (used by HUD close button)."""
    import os, threading
    def _exit():
        try:
            time.sleep(0.2)
        except Exception:
            pass
        os._exit(0)
    threading.Thread(target=_exit, daemon=True).start()
    return {'ok': True}







def _twilio_validate(request: Request, form: dict[str, Any]) -> bool:
    if getattr(runtime.settings, 'comms_dry_run', False):
        return True
    telephony = getattr(runtime, 'telephony', None)
    if telephony is None:
        return False
    sig = request.headers.get('X-Twilio-Signature') or request.headers.get('x-twilio-signature')
    url = str(request.url)
    base = str(getattr(runtime.settings, 'public_webhook_base_url', '') or '').rstrip('/')
    if base:
        from urllib.parse import urlsplit
        parts = urlsplit(url)
        url = base + parts.path
        if parts.query:
            url = url + '?' + parts.query
    return telephony.validate_twilio_signature(url, form, sig)


@app.post('/webhooks/twilio/inbound')
async def twilio_inbound(request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Service unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    _call_id, twiml = telephony.handle_inbound(form)
    return HTMLResponse(content=twiml, media_type='application/xml')


@app.post('/webhooks/twilio/inbound/{call_id}/gather')
async def twilio_inbound_gather(call_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Service unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    return HTMLResponse(content=telephony.handle_inbound_gather(call_id, form), media_type='application/xml')


@app.post('/webhooks/twilio/outbound/{call_id}')
async def twilio_outbound_answer(call_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Service unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    return HTMLResponse(content=telephony.handle_outbound_answer(call_id, form), media_type='application/xml')


@app.post('/webhooks/twilio/outbound/{call_id}/gather')
async def twilio_outbound_gather(call_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Service unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    return HTMLResponse(content=telephony.handle_outbound_gather(call_id, form), media_type='application/xml')


@app.post('/webhooks/twilio/status/{call_id}')
async def twilio_status(call_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return JSONResponse({'ok': False, 'error': 'invalid signature'}, status_code=403)
    telephony = getattr(runtime, 'telephony', None)
    if telephony:
        telephony.handle_status_callback(call_id, form)
    return {'ok': True}


@app.post('/webhooks/twilio/verify/{confirm_id}')
async def twilio_verify(confirm_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    escalation = getattr(runtime, 'escalation', None)
    if not escalation:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Verification unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    return HTMLResponse(content=escalation.build_verify_twiml(confirm_id, form), media_type='application/xml')


@app.post('/webhooks/twilio/verify/{confirm_id}/gather')
async def twilio_verify_gather(confirm_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>', media_type='application/xml', status_code=403)
    escalation = getattr(runtime, 'escalation', None)
    if not escalation:
        return HTMLResponse(content='<?xml version="1.0" encoding="UTF-8"?><Response><Say>Verification unavailable.</Say><Hangup/></Response>', media_type='application/xml')
    return HTMLResponse(content=escalation.handle_verify_gather(confirm_id, form), media_type='application/xml')


@app.post('/webhooks/twilio/verify-status/{confirm_id}')
async def twilio_verify_status(confirm_id: str, request: Request):
    form = dict(await request.form())
    if not _twilio_validate(request, form):
        return JSONResponse({'ok': False, 'error': 'invalid signature'}, status_code=403)
    escalation = getattr(runtime, 'escalation', None)
    if escalation:
        escalation.handle_verify_status(confirm_id, form)
    return {'ok': True}


@app.get('/api/calls')
async def list_calls(limit: int = 20):
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return {'ok': False, 'error': 'telephony unavailable', 'calls': []}
    return telephony.list_recent_calls(limit=limit)


@app.get('/api/calls/{call_id}')
async def get_call(call_id: str):
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return {'ok': False, 'error': 'telephony unavailable'}
    return telephony.get_call_transcript(call_id)



@app.get('/webhooks/whatsapp')
async def whatsapp_verify(request: Request):
    wa = getattr(runtime, 'whatsapp', None)
    if not wa:
        return JSONResponse({'ok': False, 'error': 'whatsapp not configured'}, status_code=503)
    ok, resp = wa.verify_webhook(dict(request.query_params))
    if ok:
        return HTMLResponse(content=resp, media_type='text/plain')
    return JSONResponse({'ok': False, 'error': resp}, status_code=403)


@app.post('/webhooks/whatsapp')
async def whatsapp_receive(request: Request):
    wa = getattr(runtime, 'whatsapp', None)
    if not wa:
        return JSONResponse({'ok': False, 'error': 'whatsapp not configured'}, status_code=503)
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    result = wa.handle_webhook(payload if isinstance(payload, dict) else {})
    return result



@app.post('/api/calls/hangup')
async def api_calls_hangup(request: Request):
    telephony = getattr(runtime, 'telephony', None)
    if not telephony:
        return JSONResponse({'ok': False, 'error': 'telephony unavailable'}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = {}
    call_id = str((body or {}).get('call_id') or '')
    return telephony.hangup_call(call_id)


# --- Milestone 16: Zero-Config Onboarding API (never returns secrets) --------

@app.get('/api/onboarding/status')
async def api_onboarding_status():
    from core.onboarding import get_onboarding_status
    return get_onboarding_status(prefs=runtime.user_prefs)


@app.post('/api/onboarding/permission')
async def api_onboarding_permission(request: Request):
    from core.onboarding import set_permission
    data = await request.json()
    module = str(data.get('module') or '')
    action = str(data.get('action') or '')
    res = set_permission(module, action, prefs=runtime.user_prefs)
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


@app.post('/api/onboarding/email/test-and-save')
async def api_onboarding_email_save(request: Request):
    from core.onboarding import setup_gmail_app_password
    data = await request.json()
    res = setup_gmail_app_password(
        email=str(data.get('email') or ''),
        app_password=str(data.get('app_password') or ''),
        poll_interval=int(data.get('poll_interval', 120) or 120),
        dry_run=bool(data.get('dry_run', True)),
        prefs=runtime.user_prefs,
    )
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


@app.post('/api/onboarding/composio/configure')
async def api_onboarding_composio(request: Request):
    from core.onboarding import configure_composio, DEFAULT_COMPOSIO_MCP_URL
    data = await request.json()
    res = configure_composio(
        enabled=bool(data.get('enabled', False)),
        mcp_url=str(data.get('mcp_url') or DEFAULT_COMPOSIO_MCP_URL),
        api_key=data.get('api_key'),
        prefs=runtime.user_prefs,
    )
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


@app.post('/api/onboarding/open-link')
async def api_onboarding_open_link(request: Request):
    from core.onboarding import open_allowlisted_link
    data = await request.json()
    res = open_allowlisted_link(str(data.get('link_id') or ''))
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


@app.post('/api/onboarding/skip-all')
async def api_onboarding_skip_all():
    if runtime.user_prefs:
        runtime.user_prefs.update({'onboarding_skipped': True})
    return {'ok': True, 'onboarding_skipped': True}


@app.post('/api/onboarding/web-search/configure')
async def api_onboarding_web_search(request: Request):
    from core.onboarding import configure_web_search
    data = await request.json()
    res = configure_web_search(
        default_provider=str(data.get('default_provider') or 'auto'),
        searxng_url=data.get('searxng_url'),
        tavily_api_key=data.get('tavily_api_key'),
        brave_api_key=data.get('brave_api_key'),
        prefs=runtime.user_prefs,
    )
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


# --- Milestone 18: Multi-Step Voice Routines & Abort API --------------------

@app.get('/api/routines')
async def api_routines_list():
    if not runtime.routine_store or not runtime.routine_runner:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    return {
        'ok': True,
        'routines': runtime.routine_store.list_routines(),
        'active': runtime.routine_runner.get_status(),
    }


@app.post('/api/routines')
async def api_routines_save(request: Request):
    if not runtime.routine_store:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    data = await request.json()
    res = runtime.routine_store.save(
        name=str(data.get('name') or ''),
        steps=list(data.get('steps') or []),
        aliases=list(data.get('aliases') or []),
        description=str(data.get('description') or ''),
        registry=runtime.registry,
    )
    return JSONResponse(res, status_code=200 if res.get('ok') else 400)


@app.delete('/api/routines/{name}')
async def api_routines_delete(name: str):
    if not runtime.routine_store:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    res = runtime.routine_store.delete(name)
    return JSONResponse(res, status_code=200 if res.get('ok') else 404)


@app.post('/api/routines/{name}/run')
async def api_routines_run(name: str, request: Request):
    if not runtime.routine_runner:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    try:
        data = await request.json()
    except Exception:
        data = {}
    res = runtime.routine_runner.start(
        name=name,
        dry_run=bool((data or {}).get('dry_run', False)),
        confirmed=bool((data or {}).get('confirmed', False)),
    )
    code = 200 if (res.get('ok') or res.get('needs_confirmation')) else 400
    return JSONResponse(res, status_code=code)


@app.post('/api/routines/abort')
async def api_routines_abort():
    if not runtime.routine_runner:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    res = runtime.routine_runner.abort(reason='hud_button')
    return JSONResponse(res, status_code=200)


@app.get('/api/routines/status')
async def api_routines_status():
    if not runtime.routine_runner:
        return JSONResponse({'ok': False, 'error': 'Routines unavailable'}, status_code=503)
    return {'ok': True, 'active': runtime.routine_runner.get_status()}


def create_app() -> FastAPI:
    return app
