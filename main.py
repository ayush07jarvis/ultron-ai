from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import threading
import time
import webbrowser


def _app_base_dir() -> str:
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable) if getattr(sys, "executable", None) else os.getcwd()
        parent = os.path.dirname(exe_dir)
        for cand in (exe_dir, parent):
            if os.path.exists(os.path.join(cand, '.env')) or os.path.exists(os.path.join(cand, 'mcp_servers.json')):
                return cand
        return exe_dir
    return os.getcwd()


def _fix_frozen_stdio() -> None:
    """PyInstaller --noconsole can leave stdout/stderr as None; guard for libs that write to them."""
    if not getattr(sys, "frozen", False):
        return
    try:
        base = _app_base_dir()
        # Stabilize CWD so relative .env/data paths work when launched from shortcuts/dist.
        try:
            os.chdir(base)
        except Exception:
            pass
        log_dir = os.path.join(base, "data")
        os.makedirs(log_dir, exist_ok=True)
        log_path = os.path.join(log_dir, "ultron_runtime.log")
        f = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
    except Exception:
        # last-resort null sink
        try:
            import io
            if sys.stdout is None:
                sys.stdout = io.StringIO()
            if sys.stderr is None:
                sys.stderr = io.StringIO()
        except Exception:
            pass


_fix_frozen_stdio()

from config import load_settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate
from core.state import StateMachine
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
from tools.mission_tools import register_mission_tools
from tools.timeline_tools import register_timeline_tools
from tools.briefing_tools import register_briefing_tools
from tools.contact_tools import register_contact_tools
from tools.email_tools import register_email_tools
from tools.call_tools import register_call_tools
from tools.instagram_tools import register_instagram_tools
from tools.whatsapp_tools import register_whatsapp_tools
from core.comms_hub import CommsHub
from tools.comms_tools import register_comms_tools
from core.briefing import BriefingManager
from core.mcp_supervisor import MCPClientManager
from core.focus_shield import FocusShield
from core.telegram_bridge import TelegramBridge
from core.missions import MissionStore, MissionManager
from core.email_watcher import EmailWatcher
from core.telephony import TelephonyManager
from core.escalation import CallEscalationManager
from memory.timeline import PrivacyController, TimelineStore, TimelineSampler
from memory.episodic import EpisodicMemory
from memory.contacts import ContactStore


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    )


def build_runtime():
    settings = load_settings()
    try:
        from core.user_prefs import UserPrefs
        prefs = UserPrefs('data/user_prefs.json')
        prefs.load()
        prefs.apply_to_settings(settings)
        settings._user_prefs = prefs  # runtime-only, non-secret
    except Exception as e:
        logging.getLogger(__name__).warning('User prefs load failed (using defaults): %s', e)
    bus = EventBus()
    state = StateMachine(bus)
    safety = SafetyGate(bus)
    memory = MemoryStore(settings.memory_db_path)
    privacy = PrivacyController(bus)
    timeline_store = TimelineStore(settings.memory_db_path)
    episodic = EpisodicMemory(settings.memory_db_path, bus=bus)
    focus_shield = FocusShield(bus=bus, enabled=settings.focus_shield_enabled,
                               call_processes=[x.strip() for x in settings.focus_shield_processes.split(',') if x.strip()])
    registry = ToolRegistry()
    register_system_tools(registry)
    register_memory_tools(registry, memory)
    register_app_tools(registry)
    register_windows_launcher_tools(registry)
    register_web_media_tools(registry, settings)
    register_web_search_tools(registry, prefs=getattr(settings, '_user_prefs', None))
    register_web_reader_tools(registry)
    register_web_research_tools(registry, bus=bus, prefs=getattr(settings, '_user_prefs', None))
    register_web_browser_tools(registry)
    register_vision_tools(registry, settings, privacy=privacy)
    register_workspace_tools(registry, settings)
    productivity = register_productivity_tools(registry, settings, bus, focus_shield=focus_shield, register_send_email=False)
    contacts = ContactStore(settings.memory_db_path)
    if os.environ.get('ULTRON_DEMO_MODE') == '1' or bool(getattr(settings, 'demo_mode', False)):
        try:
            from memory.contacts import seed_demo_contacts
            seed_demo_contacts(contacts)
        except Exception as e:
            logging.getLogger(__name__).warning('Demo contacts seed failed: %s', e)
    register_contact_tools(registry, contacts)
    email_hub = register_email_tools(registry, settings, contacts=contacts, bus=bus)
    agent = Agent(settings=settings, bus=bus, state=state, registry=registry, memory=memory, safety=safety)
    register_discord_desktop_tools(registry, agent=agent)
    register_desktop_ui_tools(registry, agent=agent)
    agent.productivity = productivity
    agent.focus_shield = focus_shield
    agent.privacy_controller = privacy
    agent.timeline_store = timeline_store
    agent.episodic_memory = episodic
    agent.contacts = contacts
    agent.email_hub = email_hub

    # Milestone 5: protocols, watchdogs, RAG, MCP
    protocol_manager = ProtocolManager('protocols.json', executor=agent._execute_tool, registry=registry)
    register_protocol_tools(registry, protocol_manager)
    try:
        from tools.skill_forge import register_skill_forge_tools
        register_skill_forge_tools(registry, protocol_manager)
        agent.protocol_manager = protocol_manager
    except Exception as e:
        logging.getLogger(__name__).warning('Skill forge init failed (isolated): %s', e)
    register_watchdog_tools(registry, bus, focus_shield=focus_shield)
    register_rag_tools(registry, settings)
    try:
        if getattr(settings, 'enable_mcp', False):
            mcp = MCPClientManager('mcp_servers.json', bus=bus)
            mcp.start_and_register(registry, user_prefs=getattr(settings, '_user_prefs', None))
            agent.mcp_manager = mcp
        else:
            logging.getLogger(__name__).info('MCP disabled by settings; skipping MCP supervisor startup')
    except Exception as e:
        logging.getLogger(__name__).warning('MCP init failed (isolated): %s', e)

    try:
        telegram = TelegramBridge(settings=settings, agent=agent, bus=bus, safety=safety)
        telegram.start_background()
        agent.telegram_bridge = telegram
    except Exception as e:
        logging.getLogger(__name__).warning('Telegram bridge init failed (isolated): %s', e)

    try:
        from core.routines import RoutineStore, RoutineRunner, register_routine_tools
        from core.abort_hotkey import GlobalAbortHotkey
        r_prefs = getattr(settings, '_user_prefs', None)
        r_store = RoutineStore(r_prefs)
        r_runner = RoutineRunner(store=r_store, registry=registry, bus=bus, prefs=r_prefs)
        register_routine_tools(registry, r_runner)
        agent.routine_runner = r_runner
        hk_str = str((r_prefs.data if r_prefs else {}).get('abort_hotkey') or '<ctrl>+<alt>+x')
        agent.abort_hotkey = GlobalAbortHotkey(routine_runner=r_runner, hotkey=hk_str)
        agent.abort_hotkey.start()
    except Exception as e:
        logging.getLogger(__name__).warning('Routine runner init failed (isolated): %s', e)

    try:
        watcher = EmailWatcher(email_hub=email_hub, bus=bus, focus_shield=focus_shield, poll_interval_sec=int(getattr(settings, 'email_poll_interval_sec', 0) or 0))
        watcher.start()
        agent.email_watcher = watcher
    except Exception as e:
        logging.getLogger(__name__).warning('Email watcher init failed (isolated): %s', e)

    try:
        telephony = TelephonyManager(settings=settings, bus=bus, agent=agent, contacts=contacts)
        escalation = CallEscalationManager(settings=settings, bus=bus, telephony=telephony, safety=safety)
        safety.set_escalation(escalation)
        register_call_tools(registry, telephony, contacts=contacts, settings=settings)
        agent.telephony = telephony
        agent.escalation = escalation
        if not telephony.configured():
            logging.getLogger(__name__).info('Telephony disabled (Twilio not configured). Dry-run=%s', bool(getattr(settings,'comms_dry_run',False)))
    except Exception as e:
        logging.getLogger(__name__).warning('Telephony init failed (isolated): %s', e)

    try:
        ig = register_instagram_tools(registry, settings, bus=bus, contacts=contacts)
        agent.instagram = ig
        if not ig.configured():
            logging.getLogger(__name__).info('Instagram tools disabled (IG_ACCESS_TOKEN/IG_USER_ID not configured).')
    except Exception as e:
        logging.getLogger(__name__).warning('Instagram init failed (isolated): %s', e)

    try:
        wa = register_whatsapp_tools(registry, settings, bus=bus, contacts=contacts, agent=agent)
        agent.whatsapp = wa
        if not wa.configured():
            logging.getLogger(__name__).info('WhatsApp tools disabled (WHATSAPP_ACCESS_TOKEN/PHONE_NUMBER_ID not configured).')
    except Exception as e:
        logging.getLogger(__name__).warning('WhatsApp init failed (isolated): %s', e)

    try:
        comms_hub = CommsHub(email_hub=locals().get('email_hub'), telephony=locals().get('telephony'), instagram=locals().get('ig'), whatsapp=locals().get('wa'), contacts=contacts, bus=bus, settings=settings)
        register_comms_tools(registry, comms_hub)
        agent.comms_hub = comms_hub
    except Exception as e:
        logging.getLogger(__name__).warning('Comms hub init failed (isolated): %s', e)

    try:
        mission_store = MissionStore(settings.memory_db_path)
        mission_manager = MissionManager(
            store=mission_store,
            bus=bus,
            tool_executor=agent._execute_tool,
            tool_tier_lookup=lambda name: (registry.get(name).tier if registry.get(name) else 1),
            focus_shield=focus_shield,
        )
        register_mission_tools(registry, mission_manager, agent=agent)
        agent.mission_manager = mission_manager
        agent.mission_store = mission_store
    except Exception as e:
        logging.getLogger(__name__).warning('Mission system init failed (isolated): %s', e)

    try:
        briefing = BriefingManager(
            db_path=settings.memory_db_path,
            bus=bus,
            enabled=settings.daily_briefing_enabled,
            reminder_provider=lambda: (agent.productivity.list_reminders() if getattr(agent, 'productivity', None) else []),
            mission_store=getattr(agent, 'mission_store', None),
        )
        register_briefing_tools(registry, briefing)
        agent.briefing = briefing
    except Exception as e:
        logging.getLogger(__name__).warning('Briefing init failed (isolated): %s', e)

    try:
        register_timeline_tools(registry, timeline_store, privacy, episodic, memory)
        sampler = TimelineSampler(timeline_store, privacy, interval_seconds=settings.timeline_interval_seconds, retention_hours=settings.timeline_retention_hours)
        if settings.timeline_enabled:
            sampler.start()
        agent.timeline_sampler = sampler
        async def _on_state_changed(ev):
            await episodic.on_state_changed(ev, memory)
        bus.subscribe('state_changed', _on_state_changed)
    except Exception as e:
        logging.getLogger(__name__).warning('Timeline/episodic init failed (isolated): %s', e)

    try:
        focus_shield.start()
    except Exception as e:
        logging.getLogger(__name__).warning('Focus shield start failed (isolated): %s', e)

    return settings, bus, state, memory, registry, agent, safety


async def _confirm_cli(safety: SafetyGate, req: dict) -> None:
    tier = req.get('tier')
    preview = req.get('preview', {})
    print(f"[CONFIRMATION TIER {tier}] action={req.get('action')} preview={preview}")
    if tier == 3:
        print("Tier 3 requires HUD Allow (not available in text mode). Denying.")
        safety.resolve(req['id'], False, resolved_via='cli')
        return
    ans = await asyncio.to_thread(input, "Approve? (yes/no): ")
    safety.resolve(req['id'], ans.strip().lower() in {'yes','y','sure','approve'}, resolved_via='cli')


async def run_text_mode() -> int:
    settings, bus, _state, memory, _registry, agent, safety = build_runtime()

    async def on_confirm(event):
        await _confirm_cli(safety, event['payload'])
    bus.subscribe('confirmation_request', on_confirm)
    try:
        mm = getattr(agent, 'mission_manager', None)
        if mm:
            await mm.resume_unfinished()
    except Exception as e:
        logging.getLogger(__name__).warning('Mission resume failed: %s', e)

    print(f"{settings.assistant_name} online (text mode). Type 'exit' to quit.")
    print("Fast commands: time, system stats, remember <key> is <value>, recall <query>, forget <key>, standby")
    try:
        while True:
            try:
                user = await asyncio.to_thread(input, 'you> ')
            except (EOFError, KeyboardInterrupt):
                print('\nExiting.')
                break
            user = user.strip()
            if not user:
                continue
            if user.lower() in {'exit', 'quit', '/exit', '/quit'}:
                print('Goodbye.')
                break
            resp = await agent.handle_text(user)
            print(f"ultron> {resp.text}")
    finally:
        memory.close()
    return 0


async def run_voice_mode() -> int:
    settings, bus, state, memory, registry, agent, safety = build_runtime()
    try:
        try:
            from voice.loop import VoiceLoop
        except Exception as e:
            logging.getLogger(__name__).warning('Voice dependencies unavailable: %s', e)
            print(f'Voice mode unavailable ({e}). Falling back to text mode.')
            return await run_text_mode()

        try:
            mm = getattr(agent, 'mission_manager', None)
            if mm:
                await mm.resume_unfinished()
        except Exception as e:
            logging.getLogger(__name__).warning('Mission resume failed: %s', e)

        loop = VoiceLoop(settings=settings, bus=bus, state=state, registry=registry, memory=memory, agent=agent, safety=safety)
        try:
            await loop.run()
        except (KeyboardInterrupt, asyncio.CancelledError):
            print('\nVoice mode stopped.')
        return 0
    finally:
        memory.close()


def run_hud_mode(open_browser: bool = False, tray: bool = False) -> int:
    # HUD server owns its own runtime
    try:
        import uvicorn
        from ui.server import app, runtime
    except Exception as e:
        print(f'HUD dependencies unavailable ({e}). Falling back to text mode.')
        return asyncio.run(run_text_mode())

    port = 8765
    url = f'http://127.0.0.1:{port}'

    config = uvicorn.Config(app, host='127.0.0.1', port=port, log_level='info')
    server = uvicorn.Server(config)

    def serve():
        server.run()

    t = threading.Thread(target=serve, daemon=True, name='ultron-hud-server')
    t.start()

    # wait briefly for server
    time.sleep(1.5)

    window = {'obj': None, 'visible': True}

    def _show():
        w = window.get('obj')
        if w:
            try:
                w.show()
                window['visible'] = True
                return
            except Exception:
                pass
        try:
            webbrowser.open(url)
            window['visible'] = True
        except Exception:
            pass

    def _hide():
        w = window.get('obj')
        if w:
            try:
                w.hide()
                window['visible'] = False
            except Exception:
                pass

    def _toggle_hud():
        if window.get('visible'):
            _hide()
        else:
            _show()

    def _toggle_privacy():
        try:
            asyncio.run(runtime.privacy.set_privacy_mode(not runtime.privacy.is_private(), reason='tray'))
        except Exception:
            pass

    def _toggle_focus():
        try:
            runtime.focus_shield.toggle_manual_dnd()
        except Exception:
            pass

    def _toggle_voiceprint():
        try:
            cur = getattr(runtime.voiceprint, 'mode', 'off')
            modes = ['off', 'confirm_only', 'strict']
            nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else 'confirm_only'
            runtime.voiceprint.mode = nxt
            if hasattr(runtime, 'voice_loop') and runtime.voice_loop:
                runtime.voice_loop.voiceprint.mode = nxt
            asyncio.run(runtime.bus.publish('voiceprint_status', runtime.voiceprint.status_payload(None)))
        except Exception:
            pass

    def _reload_protocols():
        try:
            res = runtime.protocol_manager.reload()
            try:
                asyncio.run(runtime.bus.publish('assistant_text', {'text': f"Reloaded {res.get('count',0)} protocols.", 'fast_lane': True}))
            except Exception:
                pass
        except Exception:
            pass

    def _quit():
        try:
            server.should_exit = True
        except Exception:
            pass
        # best effort
        try:
            import os
            os._exit(0)
        except Exception:
            pass

    # auto-tuck on standby (tray/browser/native) - enabled by --tray or user pref
    auto_tuck = bool(tray or getattr(runtime.settings, 'auto_tuck_on_standby', False))
    if auto_tuck:
        async def _on_state(ev):
            payload = ev.get('payload') or {}
            if payload.get('to') == 'IDLE' and payload.get('reason') == 'standby':
                _hide()
        try:
            runtime.bus.subscribe('state_changed', _on_state)
        except Exception:
            pass

    if tray:
        try:
            from ui.tray import TrayController
            tc = TrayController(
                on_toggle_hud=_toggle_hud,
                on_toggle_privacy=_toggle_privacy,
                on_toggle_focus=_toggle_focus,
                on_toggle_voiceprint=_toggle_voiceprint,
                on_reload_protocols=_reload_protocols,
                on_quit=_quit,
            )
            tc.start()
        except Exception as e:
            logging.getLogger(__name__).warning('Tray start failed: %s', e)

    if open_browser:
        webbrowser.open(url)
        print(f'ULTRON HUD running at {url}')
        try:
            while t.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return 0

    # Native window only (no browser fallback)
    try:
        import webview

        def _on_closed():
            # ensure full process exit (voice/uvicorn threads may still be alive)
            import os as _os
            _os._exit(0)

        window['obj'] = webview.create_window('ULTRON', url, width=1320, height=860, frameless=True, easy_drag=True, background_color='#0A0A0D')
        try:
            window['obj'].events.closed += _on_closed
        except Exception:
            pass
        try:
            webview.start(gui='edgechromium')
        except Exception:
            webview.start()
        import os as _os
        _os._exit(0)
    except Exception as e:
        logging.getLogger(__name__).error('Native window unavailable (%s). Browser fallback is disabled (native window only).', e)
        return 1


def run_doctor_mode() -> int:
    try:
        from core.doctor import run_doctor
        _results, code = run_doctor(as_dict=False)
        return code
    except Exception as e:
        print(f'ULTRON doctor failed: {e}')
        return 1


def run_enroll_voice() -> int:
    """Record 4 short phrases and save averaged voiceprint embedding."""
    if sys.stdin is None:
        print("Voice enrollment needs an interactive console. Run: ULTRON_console.exe --enroll-voice")
        return 1
    settings = load_settings()
    try:
        import numpy as np
        import sounddevice as sd
    except Exception as e:
        print(f"Voice enrollment unavailable (missing audio/numpy dependency): {e}")
        return 1

    from voice.voiceprint import VoiceprintEngine, average_embeddings

    phrases = [
        "Ultron",
        "Sure, go ahead",
        "System status report",
        "Open the workspace"
    ]
    sr = 16000
    duration = 3.5
    embeddings = []
    engine = VoiceprintEngine(mode=settings.voiceprint_mode, threshold=settings.voiceprint_threshold, path=settings.voiceprint_path)

    print(f"=== {settings.assistant_name} Voice Enrollment ===")
    print(f"This will record {len(phrases)} short phrases and save a local voiceprint to: {engine.path}")
    print("No audio is uploaded. Press Enter to start each recording, or Ctrl+C to cancel.\n")

    for i, phrase in enumerate(phrases, start=1):
        try:
            input(f"[{i}/{len(phrases)}] Press Enter, then say: \"{phrase}\" ...")
        except (EOFError, KeyboardInterrupt):
            print("\nEnrollment cancelled.")
            return 1
        print("Recording...")
        try:
            audio = sd.rec(int(duration * sr), samplerate=sr, channels=1, dtype='float32')
            sd.wait()
        except Exception as e:
            print(f"Microphone error: {e}")
            return 1
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        emb = engine.extract_embedding(audio, sr=sr)
        if emb is None:
            print("Could not extract a voice embedding from that sample (too quiet/short). Please try again.")
            return 1
        embeddings.append(emb)
        print("Captured.\n")

    try:
        avg = average_embeddings(embeddings)
        engine.save_embedding(avg)
    except Exception as e:
        print(f"Failed to save voiceprint: {e}")
        return 1

    print(f"Voiceprint saved to {engine.path}")
    print("Mode behavior: auto => confirm_only when enrolled, off when not enrolled.")
    print("You can set VOICEPRINT_MODE=confirm_only or strict in .env.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='ULTRON assistant')
    p.add_argument('--text', action='store_true', help='Run in terminal text mode')
    p.add_argument('--voice', action='store_true', help='Run voice mode (wake word + PTT + VAD + TTS)')
    p.add_argument('--browser', action='store_true', help='Run HUD in browser mode')
    p.add_argument('--tray', action='store_true', help='Enable system tray controls (optional; requires pystray+Pillow)')
    p.add_argument('--enroll-voice', action='store_true', help='Enroll local voiceprint (records 4 phrases)')
    p.add_argument('--doctor', action='store_true', help='Run system diagnostics (LLM/audio/TTS/voiceprint/Ollama/Telegram/MCP)')
    p.add_argument('--demo', action='store_true', help='Run in safe demo mode (mock inbox/contacts, forces COMMS_DRY_RUN=true)')
    return p


def main() -> int:
    setup_logging()
    args = build_parser().parse_args()
    if args.demo:
        os.environ['ULTRON_DEMO_MODE'] = '1'
        os.environ['COMMS_DRY_RUN'] = 'true'
    if args.doctor:
        return run_doctor_mode()
    if args.enroll_voice:
        return run_enroll_voice()
    if args.text:
        return asyncio.run(run_text_mode())
    if args.voice:
        return asyncio.run(run_voice_mode())
    if args.browser:
        return run_hud_mode(open_browser=True, tray=args.tray)
    # Default: HUD mode (native window with browser fallback)
    return run_hud_mode(open_browser=False, tray=args.tray)


if __name__ == '__main__':
    raise SystemExit(main())
