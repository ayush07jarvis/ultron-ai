from __future__ import annotations

import asyncio
import json
import logging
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
from tools.web_media_tools import register_web_media_tools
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

logger = logging.getLogger(__name__)


class UltronRuntime:
    def __init__(self):
        self.settings: Settings = load_settings()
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
        register_web_media_tools(self.registry, self.settings)
        register_vision_tools(self.registry, self.settings, privacy=self.privacy)
        register_workspace_tools(self.registry, self.settings)
        self.productivity = register_productivity_tools(self.registry, self.settings, self.bus, focus_shield=self.focus_shield)
        self.agent = Agent(self.settings, self.bus, self.state, self.registry, self.memory, self.safety)
        self.agent.productivity = self.productivity
        self.agent.focus_shield = self.focus_shield
        self.agent.privacy_controller = self.privacy
        self.agent.timeline_store = self.timeline_store
        self.agent.episodic_memory = self.episodic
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
        try:
            self.mcp = MCPClientManager('mcp_servers.json', bus=self.bus)
            self.mcp.start_and_register(self.registry)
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
    return {
        'state': runtime.state.state.value,
        'assistant': runtime.settings.assistant_name,
        'sfx_volume': runtime.settings.sfx_volume,
        'voice_volume': runtime.settings.voice_volume,
        'fx_enabled': runtime.settings.fx_enabled,
        'voiceprint': vp,
        'connectivity': connectivity,
        'privacy_mode': runtime.privacy.is_private(),
        'mcp_status': mcp_status,
        'focus_shield': runtime.focus_shield.status() if getattr(runtime, 'focus_shield', None) else None,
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
            await runtime.agent.handle_text(text)
        except Exception as e:
            await runtime.bus.publish('error', {'message': str(e)})
    asyncio.create_task(run())
    return {'ok': True}


@app.post('/api/confirm')
async def api_confirm(req: Request):
    body = await req.json()
    req_id = body.get('id')
    approved = bool(body.get('approved'))
    ok = runtime.safety.resolve(req_id, approved)
    return {'ok': ok, 'id': req_id, 'approved': approved}


@app.post('/api/settings')
async def api_settings(req: Request):
    body = await req.json()
    if 'sfx_volume' in body:
        runtime.settings.sfx_volume = max(0.0, min(1.0, float(body['sfx_volume'])))
    if 'voice_volume' in body:
        runtime.settings.voice_volume = max(0.0, min(1.0, float(body['voice_volume'])))
        # update running tts if present
        try:
            if runtime._voice_loop and runtime._voice_loop.tts:
                runtime._voice_loop.tts.voice_volume = runtime.settings.voice_volume
        except Exception:
            pass
    if 'fx_enabled' in body:
        runtime.settings.fx_enabled = bool(body['fx_enabled'])
        try:
            if runtime._voice_loop and runtime._voice_loop.tts:
                runtime._voice_loop.tts.fx_enabled = runtime.settings.fx_enabled
        except Exception:
            pass
    await runtime.bus.publish('settings_changed', {'sfx_volume': runtime.settings.sfx_volume, 'voice_volume': runtime.settings.voice_volume, 'fx_enabled': runtime.settings.fx_enabled})
    return {'ok': True, 'sfx_volume': runtime.settings.sfx_volume, 'voice_volume': runtime.settings.voice_volume, 'fx_enabled': runtime.settings.fx_enabled}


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





def create_app() -> FastAPI:
    return app
