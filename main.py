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
from core.mcp_client import MCPClientManager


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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='ULTRON assistant')
    p.add_argument('--text', action='store_true', help='Run in terminal text mode')
    p.add_argument('--voice', action='store_true', help='Run voice mode (wake word + PTT + VAD + TTS)')
    p.add_argument('--browser', action='store_true', help='Run HUD in browser mode')
    return p


def main() -> int:
    setup_logging()
    args = build_parser().parse_args()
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
