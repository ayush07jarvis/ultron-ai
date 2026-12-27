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
from voice.voiceprint import VoiceprintEngine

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
        self._pending_confirm_result = None
        self._pending_confirm_event = asyncio.Event()
        if self.safety and self.bus:
            self.bus.subscribe('confirmation_request', self._on_confirmation_request)
        if self.bus:
            self.bus.subscribe('catch_up_digest', self._on_catch_up_digest)
        self.tts = TTSEngine(
            voice=settings.voice_name,
            voice_volume=settings.voice_volume,
            sfx_volume=settings.sfx_volume,
            fx_enabled=settings.fx_enabled,
            speaker_device=getattr(settings, 'speaker_device', ''),
            speech_rate=int(getattr(settings, 'tts_speech_rate', 0) or 0),
            fx_depth=float(getattr(settings, 'fx_depth', 0.35) or 0.35),
        )
        self.listener = SpeechListener(stt_model=settings.stt_model, mic_device=settings.mic_device)
        self.wake = WakeWordDetector(wake_word=settings.wake_word, enabled=settings.wake_word_enabled)
        self.ducker = AudioDucker(duck_volume=settings.duck_volume)
        self.briefing = getattr(agent, 'briefing', None)
        try:
            self.voiceprint = VoiceprintEngine(
                mode=getattr(settings, 'voiceprint_mode', 'auto'),
                threshold=float(getattr(settings, 'voiceprint_threshold', 0.78)),
                path=getattr(settings, 'voiceprint_path', 'data/voiceprint.npy'),
            )
        except Exception as e:
            logger.warning('Voiceprint init failed (disabled): %s', e)
            self.voiceprint = VoiceprintEngine(mode='off')
        self._ptt_event = threading.Event()
        self._stop = threading.Event()
        self._active_until = 0.0
        self._ptt_listener = None


    async def _publish_voiceprint_status(self, result=None):
        try:
            payload = self.voiceprint.status_payload(result)
            await self.bus.publish('voiceprint_status', payload)
        except Exception as e:
            logger.warning('Voiceprint status publish failed: %s', e)

    def _verify_voice(self, audio):
        try:
            return self.voiceprint.verify_audio(audio, sr=self.listener.sample_rate)
        except Exception as e:
            logger.warning('Voiceprint verify failed (fail-open for off/unavailable): %s', e)
            # fail safe: do not block if engine errors; treat as not matched only when strict/confirm required
            mode = getattr(self.voiceprint, 'effective_mode', lambda: 'off')()
            if mode == 'off':
                from voice.voiceprint import VoiceprintResult
                return VoiceprintResult(matched=True, score=0.0, enrolled=False, mode='off', reason='verify_error')
            from voice.voiceprint import VoiceprintResult
            return VoiceprintResult(matched=False, score=0.0, enrolled=getattr(self.voiceprint, 'enrolled', False), mode=mode, reason='verify_error')

    async def _on_catch_up_digest(self, event):
        payload = event.get('payload') or {}
        text = payload.get('summary') or payload.get('text') or ''
        if not text:
            return
        try:
            # brief chime + concise digest
            try:
                self.tts.play_sfx('confirm')
            except Exception:
                pass
            await self.bus.publish('assistant_text', {'text': text, 'fast_lane': True, 'digest': True})
            await self._speak_with_barge_in(text)
        except Exception as e:
            logger.warning('Catch-up digest speak failed: %s', e)

    def _normalize_confirm_text(self, text: str) -> str:
        t = (text or '').strip().lower()
        for ch in ".,!?;:\"'":
            t = t.replace(ch, '')
        return ' '.join(t.split())

    def _is_confirm_yes(self, text: str) -> bool:
        t = self._normalize_confirm_text(text)
        yes = {'sure', 'yes', 'confirm', 'approve', 'do it', 'go ahead', 'proceed', 'yep', 'yeah', 'affirmative', 'okay', 'ok'}
        if t in yes:
            return True
        words = set(t.split())
        return bool(words & {'sure', 'yes', 'yep', 'yeah', 'approve', 'confirm', 'proceed'}) and not (words & {'no', 'cancel', 'dont', "don't", 'nope'})

    def _is_confirm_no(self, text: str) -> bool:
        t = self._normalize_confirm_text(text)
        no = {'no', 'cancel', 'stop', 'deny', 'nope', 'dont', "don't", 'do not', 'negative'}
        if t in no:
            return True
        words = set(t.split())
        return bool(words & {'no', 'cancel', 'nope', 'deny', 'negative', 'stop'})

    async def _on_confirmation_request(self, event):
        req = event.get('payload') or {}
        self._pending_confirm = req
        self._pending_confirm_result = None
        self._pending_confirm_event = asyncio.Event()
        if not self.safety:
            return
        tier = int(req.get('tier', 2))
        action = req.get('action', 'action')
        # Speak prompt
        if tier == 3:
            msg = f"{action} requires HUD approval. Voice confirmation is blocked."
            await self.bus.publish('assistant_text', {'text': msg, 'fast_lane': True})
            await self._speak_with_barge_in(msg)
            self.safety.resolve(req['id'], False, resolved_via='voice')
            self._pending_confirm = None
            return
        prompt = f"Confirm {action}? Say sure to proceed, or cancel."
        await self.bus.publish('assistant_text', {'text': prompt, 'fast_lane': True})
        await self._speak_with_barge_in(prompt)
        # Let the main loop capture the answer (avoids dual-mic race).
        self._active_until = time.time() + max(15.0, float(getattr(self.settings, 'listen_window_seconds', 60)))
        await self._set_state(AssistantState.LISTENING, 'confirmation')
        try:
            await asyncio.wait_for(self._pending_confirm_event.wait(), timeout=20.0)
        except Exception:
            # timeout -> deny by default
            if self._pending_confirm is not None and self.safety:
                self.safety.resolve(req['id'], False, resolved_via='voice')
                self._pending_confirm = None
                await self.bus.publish('assistant_text', {'text': 'Confirmation timed out. Cancelled.', 'fast_lane': True})
        finally:
            # if main loop resolved, just clear local ref
            if self._pending_confirm is req:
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
        barge_enabled = bool(getattr(self.settings, 'barge_in_enabled', False))
        # monitor for barge-in only when explicitly enabled (prevents speaker echo from cutting off TTS)
        while not done.is_set():
            if barge_enabled and self.tts.speaking and getattr(self.tts, '_playing', False):
                if self.voiceprint.effective_mode() == 'strict':
                    barged, sample = await asyncio.to_thread(self.listener.wait_for_voice_sample, 0.25, 0.8)
                else:
                    barged = await asyncio.to_thread(self.listener.wait_for_voice, 0.25)
                    sample = None
                if barged:
                    if self.voiceprint.effective_mode() == 'strict':
                        vp = self._verify_voice(sample)
                        await self._publish_voiceprint_status(vp)
                        if not vp.matched:
                            # ignore non-owner barge-in
                            continue
                    interrupted['value'] = True
                    self.tts.stop()
                    done.set()
                    break
            await asyncio.sleep(0.05)
        try:
            await speak_task
        except (Exception, asyncio.CancelledError):
            pass
        return not interrupted['value']

    async def _speak_stream_with_barge_in(self, sentence_q: asyncio.Queue) -> bool:
        """Speak sentences streamed from the agent; supports barge-in while audio plays."""
        interrupted = {'value': False}
        speak_task = asyncio.create_task(self.tts.speak_sentence_stream(sentence_q))
        barge_enabled = bool(getattr(self.settings, 'barge_in_enabled', False))
        try:
            while not speak_task.done():
                if barge_enabled and self.tts.speaking and getattr(self.tts, '_playing', False):
                    if self.voiceprint.effective_mode() == 'strict':
                        barged, sample = await asyncio.to_thread(self.listener.wait_for_voice_sample, 0.25, 0.8)
                    else:
                        barged = await asyncio.to_thread(self.listener.wait_for_voice, 0.25)
                        sample = None
                    if barged:
                        if self.voiceprint.effective_mode() == 'strict':
                            vp = self._verify_voice(sample)
                            await self._publish_voiceprint_status(vp)
                            if not vp.matched:
                                continue
                        interrupted['value'] = True
                        self.tts.stop()
                        speak_task.cancel()
                        break
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            if self._stop.is_set():
                raise
            interrupted['value'] = True
            self.tts.stop()
        finally:
            if not speak_task.done():
                speak_task.cancel()
            try:
                await speak_task
            except (Exception, asyncio.CancelledError):
                pass
        return not interrupted['value']

    async def handle_command_text(self, text: str, audio=None) -> bool:
        text = (text or '').strip()
        if not text:
            return True
        # Pending confirmation: handle yes/no locally (no LLM)
        if self._pending_confirm is not None:
            req = self._pending_confirm
            if self._is_confirm_yes(text):
                vp = self._verify_voice(audio)
                await self._publish_voiceprint_status(vp)
                mode = self.voiceprint.effective_mode()
                if mode in {'confirm_only', 'strict'} and not vp.matched:
                    if self.safety:
                        self.safety.resolve(req['id'], False, resolved_via='voice')
                    await self.bus.publish('assistant_text', {'text': 'Voice not verified. Confirmation denied.', 'fast_lane': True})
                    await self._speak_with_barge_in('Voice not verified. Confirmation denied.')
                else:
                    if self.safety:
                        self.safety.resolve(req['id'], True, resolved_via='voice')
                    await self.bus.publish('assistant_text', {'text': 'Confirmed.', 'fast_lane': True})
                self._pending_confirm = None
                self._pending_confirm_event.set()
                self._active_until = time.time() + self.settings.listen_window_seconds
                await self._set_state(AssistantState.LISTENING, 'active_window')
                return True
            if self._is_confirm_no(text):
                if self.safety:
                    self.safety.resolve(req['id'], False, resolved_via='voice')
                await self.bus.publish('assistant_text', {'text': 'Cancelled.', 'fast_lane': True})
                await self._speak_with_barge_in('Cancelled.')
                self._pending_confirm = None
                self._pending_confirm_event.set()
                self._active_until = time.time() + self.settings.listen_window_seconds
                await self._set_state(AssistantState.LISTENING, 'active_window')
                return True
                # If confirmation is pending but user said something else, do not send to LLM; re-prompt briefly.
            await self.bus.publish('assistant_text', {'text': 'Pending confirmation: say "sure" to proceed or "cancel".', 'fast_lane': True})
            self._active_until = time.time() + 15.0
            await self._set_state(AssistantState.LISTENING, 'confirmation_pending')
            return True

        # Check routine voice abort ("stop" / "abort" / "cancel") when a routine is running
        norm = self._normalize_confirm_text(text)
        runner = getattr(self.agent, 'routine_runner', None)
        if runner is not None and runner.is_running() and norm in {'stop', 'abort', 'cancel', 'stop routine', 'abort routine'}:
            runner.abort(reason='voice_barge_in')
            await self.bus.publish('assistant_text', {'text': 'Routine aborted.', 'fast_lane': True})
            self._active_until = time.time() + self.settings.listen_window_seconds
            await self._set_state(AssistantState.LISTENING, 'routine_aborted')
            return True

        # Ignore obvious ambient/noise transcripts in active mode (reduces random LLM replies).
        words = [w for w in norm.split() if w]
        short_allow = {'standby','mute','unmute','pause','resume','stop','cancel','sure','yes','no','repeat','again'}
        if len(words) <= 1 and norm not in short_allow:
            logger.info('Ignoring short ambient transcript: %r', text)
            self._active_until = time.time() + self.settings.listen_window_seconds
            await self._set_state(AssistantState.LISTENING, 'active_window')
            return True
        if await self._handle_confirmation_voice(text):
            return True
        # Strict mode: verify speaker on every command
        if self.voiceprint.effective_mode() == 'strict':
            vp = self._verify_voice(audio)
            await self._publish_voiceprint_status(vp)
            if not vp.matched:
                await self.bus.publish('assistant_text', {'text': 'Voice not verified. Ignoring command.', 'fast_lane': True})
                await self._set_state(AssistantState.LISTENING, 'voice_rejected')
                self._active_until = time.time() + self.settings.listen_window_seconds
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
        resp = None
        if getattr(self.agent, 'supports_streaming', False):
            sentence_q: asyncio.Queue = asyncio.Queue()
            sent = {'count': 0}

            def _on_sentence(sentence: str):
                if sentence and sentence.strip():
                    if sent['count'] == 0:
                        try:
                            asyncio.create_task(self._set_state(AssistantState.SPEAKING, 'response'))
                        except Exception:
                            pass
                    sent['count'] += 1
                    sentence_q.put_nowait(sentence.strip())

            speech_task = asyncio.create_task(self._speak_stream_with_barge_in(sentence_q))
            try:
                resp = await self.agent.handle_text(text, on_sentence=_on_sentence)
            except Exception:
                sentence_q.put_nowait(None)
                speech_task.cancel()
                try:
                    await speech_task
                except Exception:
                    pass
                raise
            if sent['count'] == 0 and resp is not None and getattr(resp, 'text', ''):
                await self._set_state(AssistantState.SPEAKING, 'response')
                sentence_q.put_nowait(resp.text)
            sentence_q.put_nowait(None)
            completed = await speech_task
        else:
            resp = await self.agent.handle_text(text)
            await self._set_state(AssistantState.SPEAKING, 'response')
            completed = await self._speak_with_barge_in(resp.text)
        try:
            tid = getattr(self.agent, 'last_telemetry_id', None)
            if tid and hasattr(getattr(self.agent, 'telemetry', None), 'update_turn'):
                self.agent.telemetry.update_turn(tid, tts_first_audio_ms=float(getattr(self.tts, 'last_first_audio_ms', 0.0) or 0.0))
            if getattr(self.tts, 'last_tts_route', '') == 'local_fallback' and hasattr(self.agent, 'connectivity'):
                await self.agent.connectivity.mark_offline('tts_fallback')
        except Exception:
            pass
        if not completed:
            # barge-in happened: keep listening window open
            self._active_until = time.time() + self.settings.listen_window_seconds
            await self._set_state(AssistantState.LISTENING, 'barge_in')
            return True
        # Brief tail-reverb guard so speaker echo isn't captured as the next command
        await asyncio.sleep(0.18)
        # after speaking, keep 60s listening window open
        self._active_until = time.time() + self.settings.listen_window_seconds
        await self._set_state(AssistantState.LISTENING, 'active_window')
        return True

    async def listen_and_handle_once(self, timeout: float = 8.0) -> bool:
        await self._set_state(AssistantState.LISTENING, 'listen')
        t0 = time.perf_counter()
        result = await asyncio.to_thread(self.listener.listen_for_speech, timeout, 0.32, 0.2)
        total_ms = (time.perf_counter() - t0) * 1000
        if not result.text:
            return True
        logger.info('Heard: %s', result.text)
        try:
            transcribe_ms = float(getattr(self.listener, 'last_transcribe_ms', 0.0) or 0.0)
            self.agent.last_stt_ms = transcribe_ms if transcribe_ms > 0 else total_ms
        except Exception:
            pass
        return await self.handle_command_text(result.text, audio=getattr(result, 'audio', None))

    async def run(self) -> None:
        if not self.listener.audio_devices_available():
            logger.warning('No microphone/input device available. Voice loop cannot start; use --text mode.')
            print('No microphone/input device available. Falling back to text mode is recommended (python main.py --text).')
            return
        self.start_ptt_hotkey()
        # Pre-warm Whisper model in background so first command has zero model-load lag
        threading.Thread(target=self.listener._ensure_whisper, daemon=True, name='ultron-stt-warm').start()
        try:
            asyncio.create_task(self.tts.prewarm())
        except Exception:
            pass
        print(f"{self.settings.assistant_name} voice mode ready. Wake word: '{self.settings.wake_word}' (transcript-based) or PTT {self.settings.ptt_hotkey}. Say 'standby' to sleep.")
        await self._publish_voiceprint_status(None)
        await self._set_state(AssistantState.IDLE, 'startup')
        try:
            while not self._stop.is_set():
                try:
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
                        result = await asyncio.to_thread(self.listener.listen_for_speech, 2.2, 0.35, 0.15)
                        if result.text:
                            logger.info('Idle heard: %s', result.text)
                            if self.wake.heard_wake_word(result.text):
                                if self.voiceprint.effective_mode() == 'strict':
                                    vp = self._verify_voice(getattr(result, 'audio', None))
                                    await self._publish_voiceprint_status(vp)
                                    if not vp.matched:
                                        logger.info('Wake word rejected by voiceprint (score=%.3f)', vp.score)
                                        continue
                                cmd = self.wake.extract_command_after_wake(result.text)
                                self.ducker.duck()
                                self.tts.play_sfx('awaken')
                                self._active_until = time.time() + self.settings.listen_window_seconds
                                # First-wake daily briefing (once per day)
                                if not cmd:
                                    try:
                                        briefing = getattr(self.agent, 'briefing', None) or self.briefing
                                        fs = getattr(self.agent, 'focus_shield', None)
                                        if briefing:
                                            if fs and fs.is_active():
                                                # Hold proactive briefing while focus shield active
                                                b = briefing.build_briefing()
                                                if not briefing._get_last_date() == briefing._today():
                                                    briefing._set_last_date(briefing._today())
                                                    fs.hold_alert('daily_briefing', {'text': b.get('text','Daily briefing ready.'), 'data': b, 'proactive': True})
                                                    await self.bus.publish('proactive_held', {'kind': 'daily_briefing', 'payload': {'text': b.get('text','')}})
                                            else:
                                                b = await briefing.maybe_deliver_first_wake()
                                                if b and b.get('text'):
                                                    await self._set_state(AssistantState.SPEAKING, 'daily_briefing')
                                                    await self._speak_with_barge_in(b['text'])
                                                    await self._set_state(AssistantState.LISTENING, 'active_window')
                                                    continue
                                    except Exception as e:
                                        logger.warning('Daily briefing failed (isolated): %s', e)
                                if cmd:
                                    await self.handle_command_text(cmd, audio=getattr(result, 'audio', None))
                                else:
                                    await self._set_state(AssistantState.LISTENING, 'wake_word')
                        continue

                    await asyncio.sleep(0.1)
                except asyncio.CancelledError:
                    if self._stop.is_set():
                        raise
                    logger.warning('Voice turn cancelled; keeping listening loop alive.')
                    self._active_until = time.time() + self.settings.listen_window_seconds
                    await self._set_state(AssistantState.LISTENING, 'recovered')
                except Exception as turn_err:
                    logger.exception('Voice turn error (recovered): %s', turn_err)
                    self._active_until = time.time() + self.settings.listen_window_seconds
                    await self._set_state(AssistantState.LISTENING, 'recovered')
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
