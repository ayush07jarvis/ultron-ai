from __future__ import annotations

import asyncio
import logging
import threading
import time

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.state import AssistantState, StateMachine
from memory.store import MemoryStore
from tools.registry import ToolRegistry
from voice.ducking import AudioDucker
from voice.tts import TTSEngine
from voice.vad_stt import SpeechListener
from voice.wake_word import WakeWordDetector

logger = logging.getLogger(__name__)


class VoiceLoop:
    def __init__(self, settings: Settings, bus: EventBus, state: StateMachine, registry: ToolRegistry, memory: MemoryStore, agent: Agent, safety=None):
        self.settings = settings
        self.bus = bus
        self.state = state
        self.registry = registry
        self.memory = memory
        self.agent = agent
        self.safety = safety
        self._pending_confirm = None
        if self.safety and self.bus:
            self.bus.subscribe('confirmation_request', self._on_confirmation_request)
        self.tts = TTSEngine(
            voice=settings.voice_name,
            voice_volume=settings.voice_volume,
            sfx_volume=settings.sfx_volume,
            fx_enabled=settings.fx_enabled,
        )
        self.listener = SpeechListener(stt_model=settings.stt_model, mic_device=settings.mic_device)
        self.wake = WakeWordDetector(wake_word=settings.wake_word, enabled=settings.wake_word_enabled)
        self.ducker = AudioDucker(duck_volume=settings.duck_volume)
        self._ptt_event = threading.Event()
        self._stop = threading.Event()
        self._active_until = 0.0
        self._ptt_listener = None


    async def _on_confirmation_request(self, event):
        req = event.get('payload') or {}
        self._pending_confirm = req
        if not self.safety:
            return
        tier = int(req.get('tier', 2))
        action = req.get('action', 'action')
        preview = req.get('preview', {})
        # Speak prompt
        if tier == 3:
            msg = f"{action} requires HUD approval. Voice confirmation is blocked."
            await self.bus.publish('assistant_text', {'text': msg, 'fast_lane': True})
            await self._speak_with_barge_in(msg)
            self.safety.resolve(req['id'], False)
            self._pending_confirm = None
            return
        prompt = f"Confirm {action}? Say sure to proceed, or cancel."
        await self.bus.publish('assistant_text', {'text': prompt, 'fast_lane': True})
        await self._speak_with_barge_in(prompt)
        # listen for confirmation
        await self._set_state(AssistantState.LISTENING, 'confirmation')
        result = await asyncio.to_thread(self.listener.listen_for_speech, 6.0, 0.8, 0.2)
        t = (result.text or '').strip().lower()
        if t in {'sure','yes','confirm','approve','do it'}:
            self.safety.resolve(req['id'], True)
        else:
            self.safety.resolve(req['id'], False)
            if t:
                await self._speak_with_barge_in('Cancelled.')
        self._pending_confirm = None

    async def _handle_confirmation_voice(self, text: str) -> bool:
        # handled inside confirmation request flow
        return False
    def _trigger_ptt(self):
        self._ptt_event.set()

    def start_ptt_hotkey(self):
        try:
            from pynput import keyboard

            def on_activate():
                logger.info('PTT activated')
                self._trigger_ptt()

            hotkey = self.settings.ptt_hotkey.replace('ctrl', '<ctrl>').replace('shift', '<shift>').replace('space', '<space>').replace('alt', '<alt>')
            # normalize common format
            if '+' in hotkey and '<' not in hotkey:
                parts = [p.strip() for p in hotkey.split('+')]
                mapped = []
                for p in parts:
                    if p.lower() in ('ctrl','shift','alt','cmd','win'):
                        mapped.append(f'<{p.lower()}>')
                    else:
                        mapped.append(p.lower())
                hotkey = '+'.join(mapped)
            self._ptt_listener = keyboard.GlobalHotKeys({hotkey: on_activate})
            self._ptt_listener.daemon = True
            self._ptt_listener.start()
            logger.info('PTT hotkey registered: %s', self.settings.ptt_hotkey)
        except Exception as e:
            logger.warning('PTT hotkey unavailable (%s). Voice can still work with wake word if supported.', e)

    async def _set_state(self, s: AssistantState, reason: str = ''):
        try:
            await self.state.set_state(s, reason=reason)
        except Exception:
            await self.state.reset(reason=reason)

    async def _speak_with_barge_in(self, text: str) -> bool:
        """Speak text; if user starts speaking, barge in and return False."""
        done = threading.Event()
        interrupted = {'value': False}

        async def do_speak():
            try:
                await self.tts.speak_text(text)
            finally:
                done.set()

        speak_task = asyncio.create_task(do_speak())
        # monitor for barge-in
        while not done.is_set():
            if self.tts.speaking:
                barged = await asyncio.to_thread(self.listener.wait_for_voice, 0.25)
                if barged:
                    interrupted['value'] = True
                    self.tts.stop()
                    done.set()
                    break
            await asyncio.sleep(0.05)
        try:
            await speak_task
        except Exception:
            pass
        return not interrupted['value']

    async def handle_command_text(self, text: str) -> bool:
        text = (text or '').strip()
        if not text:
            return True
        if await self._handle_confirmation_voice(text):
            return True
        if text.lower().strip() in {'standby', 'go to standby', 'ultron standby'}:
            await self.bus.publish('assistant_text', {'text': 'Standing by.', 'fast_lane': True})
            await self._set_state(AssistantState.SPEAKING, 'standby_reply')
            self.tts.stop()
            # no spoken long reply needed; keep it quick
            self.tts.play_sfx('think')
            await self._set_state(AssistantState.IDLE, 'standby')
            self._active_until = 0.0
            self.ducker.restore()
            return False

        await self._set_state(AssistantState.THINKING, 'command')
        self.tts.play_sfx('think')
        resp = await self.agent.handle_text(text)
        await self._set_state(AssistantState.SPEAKING, 'response')
        completed = await self._speak_with_barge_in(resp.text)
        if not completed:
            # barge-in happened
            await self._set_state(AssistantState.LISTENING, 'barge_in')
            return True
        # after speaking, keep 60s listening window open
        self._active_until = time.time() + self.settings.listen_window_seconds
        await self._set_state(AssistantState.LISTENING, 'active_window')
        return True

    async def listen_and_handle_once(self, timeout: float = 8.0) -> bool:
        await self._set_state(AssistantState.LISTENING, 'listen')
        result = await asyncio.to_thread(self.listener.listen_for_speech, timeout, 0.8, 0.2)
        if not result.text:
            return True
        logger.info('Heard: %s', result.text)
        return await self.handle_command_text(result.text)

    async def run(self) -> None:
        if not self.listener.audio_devices_available():
            logger.warning('No microphone/input device available. Voice loop cannot start; use --text mode.')
            print('No microphone/input device available. Falling back to text mode is recommended (python main.py --text).')
            return
        self.start_ptt_hotkey()
        print(f"{self.settings.assistant_name} voice mode ready. Wake word: '{self.settings.wake_word}' (transcript-based) or PTT {self.settings.ptt_hotkey}. Say 'standby' to sleep.")
        await self._set_state(AssistantState.IDLE, 'startup')
        try:
            while not self._stop.is_set():
                # active listening window
                if time.time() < self._active_until:
                    cont = await self.listen_and_handle_once(timeout=6.0)
                    if not cont:
                        continue
                    if time.time() >= self._active_until:
                        await self._set_state(AssistantState.IDLE, 'window_timeout')
                        self.ducker.restore()
                    continue

                # idle wait for PTT
                if self._ptt_event.is_set():
                    self._ptt_event.clear()
                    self.ducker.duck()
                    self.tts.play_sfx('awaken')
                    self._active_until = time.time() + self.settings.listen_window_seconds
                    await self._set_state(AssistantState.LISTENING, 'ptt')
                    continue

                # wake-word via short listen cycles (best-effort transcript mode)
                if self.settings.wake_word_enabled:
                    result = await asyncio.to_thread(self.listener.listen_for_speech, 3.0, 0.7, 0.15)
                    if result.text:
                        logger.info('Idle heard: %s', result.text)
                        if self.wake.heard_wake_word(result.text):
                            cmd = self.wake.extract_command_after_wake(result.text)
                            self.ducker.duck()
                            self.tts.play_sfx('awaken')
                            self._active_until = time.time() + self.settings.listen_window_seconds
                            if cmd:
                                await self.handle_command_text(cmd)
                            else:
                                await self._set_state(AssistantState.LISTENING, 'wake_word')
                    continue

                await asyncio.sleep(0.2)
        except KeyboardInterrupt:
            print('\nStopping voice loop...')
        finally:
            self._stop.set()
            try:
                if self._ptt_listener:
                    self._ptt_listener.stop()
            except Exception:
                pass
            self.ducker.restore()
            await self._set_state(AssistantState.IDLE, 'shutdown')
