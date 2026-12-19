from __future__ import annotations

import argparse
import asyncio
import logging
import threading
import time
import webbrowser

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
from tools.web_media_tools import register_web_media_tools
from tools.vision_tools import register_vision_tools
from tools.workspace_tools import register_workspace_tools
from tools.productivity_tools import register_productivity_tools
from tools.protocols import ProtocolManager, register_protocol_tools
from tools.watchdogs import register_watchdog_tools
from tools.rag_tools import register_rag_tools
from tools.mission_tools import register_mission_tools
from core.mcp_client import MCPClientManager
from core.telegram_bridge import TelegramBridge
from core.missions import MissionStore, MissionManager


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    )


def build_runtime():
    settings = load_settings()
    bus = EventBus()
    state = StateMachine(bus)
    safety = SafetyGate(bus)
    memory = MemoryStore(settings.memory_db_path)
    registry = ToolRegistry()
    register_system_tools(registry)
    register_memory_tools(registry, memory)
    register_app_tools(registry)
    register_web_media_tools(registry, settings)
    register_vision_tools(registry, settings)
    register_workspace_tools(registry, settings)
    register_productivity_tools(registry, settings, bus)
    agent = Agent(settings=settings, bus=bus, state=state, registry=registry, memory=memory, safety=safety)

    # Milestone 5: protocols, watchdogs, RAG, MCP
    protocol_manager = ProtocolManager('protocols.json', executor=agent._execute_tool, registry=registry)
    register_protocol_tools(registry, protocol_manager)
    register_watchdog_tools(registry, bus)
    register_rag_tools(registry, settings)
    try:
        mcp = MCPClientManager('mcp_servers.json')
        mcp.start_and_register(registry)
    except Exception as e:
        logging.getLogger(__name__).warning('MCP init failed (isolated): %s', e)

    try:
        telegram = TelegramBridge(settings=settings, agent=agent, bus=bus, safety=safety)
        telegram.start_background()
        agent.telegram_bridge = telegram
    except Exception as e:
        logging.getLogger(__name__).warning('Telegram bridge init failed (isolated): %s', e)

    try:
        mission_store = MissionStore(settings.memory_db_path)
        mission_manager = MissionManager(
            store=mission_store,
            bus=bus,
            tool_executor=agent._execute_tool,
            tool_tier_lookup=lambda name: (registry.get(name).tier if registry.get(name) else 1),
        )
        register_mission_tools(registry, mission_manager, agent=agent)
        agent.mission_manager = mission_manager
        agent.mission_store = mission_store
    except Exception as e:
        logging.getLogger(__name__).warning('Mission system init failed (isolated): %s', e)

    return settings, bus, state, memory, registry, agent, safety


async def _confirm_cli(safety: SafetyGate, req: dict) -> None:
    tier = req.get('tier')
    preview = req.get('preview', {})
    print(f"[CONFIRMATION TIER {tier}] action={req.get('action')} preview={preview}")
    if tier == 3:
        print("Tier 3 requires HUD Allow (not available in text mode). Denying.")
        safety.resolve(req['id'], False)
        return
    ans = await asyncio.to_thread(input, "Approve? (yes/no): ")
    safety.resolve(req['id'], ans.strip().lower() in {'yes','y','sure','approve'})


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


def run_hud_mode(open_browser: bool = False) -> int:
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

    if open_browser:
        webbrowser.open(url)
        print(f'ULTRON HUD running at {url}')
        try:
            while t.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return 0

    # Try native pywebview window, fallback to browser
    try:
        import webview
        webview.create_window('ULTRON', url, width=1320, height=860, frameless=True, easy_drag=True, background_color='#0A0A0D')
        webview.start()
        return 0
    except Exception as e:
        logging.getLogger(__name__).warning('pywebview unavailable (%s), falling back to browser.', e)
        webbrowser.open(url)
        print(f'ULTRON HUD running at {url}')
        try:
            while t.is_alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return 0


def run_enroll_voice() -> int:
    """Record 4 short phrases and save averaged voiceprint embedding."""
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
    p.add_argument('--enroll-voice', action='store_true', help='Enroll local voiceprint (records 4 phrases)')
    return p


def main() -> int:
    setup_logging()
    args = build_parser().parse_args()
    if args.enroll_voice:
        return run_enroll_voice()
    if args.text:
        return asyncio.run(run_text_mode())
    if args.voice:
        return asyncio.run(run_voice_mode())
    if args.browser:
        return run_hud_mode(open_browser=True)
    # Default: HUD mode (native window with browser fallback)
    return run_hud_mode(open_browser=False)


if __name__ == '__main__':
    raise SystemExit(main())
