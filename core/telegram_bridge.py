from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import requests

from config import Settings
from core.agent import Agent
from core.event_bus import EventBus
from core.safety import SafetyGate

logger = logging.getLogger(__name__)


class TelegramBridge:
    def __init__(self, settings: Settings, agent: Agent, bus: EventBus, safety: SafetyGate):
        self.settings = settings
        self.agent = agent
        self.bus = bus
        self.safety = safety
        self.token = (settings.ultron_telegram_token or '').strip()
        self.allowed_ids = self._parse_allowed(settings.ultron_allowed_telegram_ids)
        self._offset = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_chat_id: int | None = None
        self._pending_confirm_chat: dict[str, int] = {}
        if self.bus:
            self.bus.subscribe('confirmation_request', self._on_confirmation_request)

    @staticmethod
    def _parse_allowed(raw: str) -> set[int]:
        out: set[int] = set()
        for part in (raw or '').replace(';', ',').split(','):
            part = part.strip()
            if not part:
                continue
            try:
                out.add(int(part))
            except Exception:
                logger.warning('Invalid Telegram user id ignored: %r', part)
        return out

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.allowed_ids)

    def start_background(self) -> None:
        if not self.enabled:
            logger.info('Telegram bridge disabled (token/allowed IDs not configured).')
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._thread_main, daemon=True, name='ultron-telegram')
        self._thread.start()
        logger.info('Telegram bridge started (allowed_ids=%s)', sorted(self.allowed_ids))

    def stop(self) -> None:
        self._stop.set()

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        loop.run_until_complete(self._run())

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                updates = await asyncio.to_thread(self._get_updates, 20)
                for upd in updates:
                    self._offset = max(self._offset, int(upd.get('update_id', 0)) + 1)
                    await self._handle_update(upd)
            except Exception as e:
                logger.warning('Telegram polling error: %s', e)
                await asyncio.sleep(2.0)

    def _api_url(self, method: str) -> str:
        return f'https://api.telegram.org/bot{self.token}/{method}'

    def _get_updates(self, timeout: int = 20) -> list[dict[str, Any]]:
        try:
            resp = requests.get(self._api_url('getUpdates'), params={'timeout': timeout, 'offset': self._offset}, timeout=timeout + 10)
            data = resp.json()
            if not data.get('ok'):
                logger.warning('Telegram getUpdates failed: %s', data)
                return []
            return data.get('result', []) or []
        except Exception as e:
            logger.warning('Telegram getUpdates exception: %s', e)
            return []

    def _send_message(self, chat_id: int, text: str, reply_markup: dict | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {'chat_id': chat_id, 'text': text[:4000]}
        if reply_markup:
            payload['reply_markup'] = json.dumps(reply_markup)
        try:
            r = requests.post(self._api_url('sendMessage'), json=payload, timeout=20)
            return r.json()
        except Exception as e:
            logger.warning('Telegram sendMessage failed: %s', e)
            return {'ok': False, 'error': str(e)}

    def _answer_callback(self, callback_query_id: str, text: str = '') -> None:
        try:
            requests.post(self._api_url('answerCallbackQuery'), json={'callback_query_id': callback_query_id, 'text': text[:200]}, timeout=15)
        except Exception:
            pass

    def _send_photo(self, chat_id: int, path: str, caption: str = '') -> None:
        try:
            with open(path, 'rb') as f:
                requests.post(self._api_url('sendPhoto'), data={'chat_id': str(chat_id), 'caption': caption[:1000]}, files={'photo': f}, timeout=60)
        except Exception as e:
            logger.warning('Telegram sendPhoto failed: %s', e)

    def _send_document(self, chat_id: int, path: str, caption: str = '') -> None:
        try:
            with open(path, 'rb') as f:
                requests.post(self._api_url('sendDocument'), data={'chat_id': str(chat_id), 'caption': caption[:1000]}, files={'document': f}, timeout=60)
        except Exception as e:
            logger.warning('Telegram sendDocument failed: %s', e)

    def _is_allowed(self, user_id: int | None) -> bool:
        return user_id is not None and int(user_id) in self.allowed_ids

    async def _handle_update(self, update: dict[str, Any]) -> None:
        try:
            if 'callback_query' in update:
                await self._handle_callback(update['callback_query'])
                return
            msg = update.get('message') or update.get('edited_message') or {}
            if not msg:
                return
            from_user = (msg.get('from') or {})
            user_id = from_user.get('id')
            chat_id = (msg.get('chat') or {}).get('id')
            if not self._is_allowed(user_id) or chat_id is None:
                # Strict identity lock: silently ignore
                return
            self._last_chat_id = int(chat_id)

            if msg.get('text'):
                await self._handle_text(int(chat_id), msg['text'])
                return
            if msg.get('voice'):
                await self._handle_voice(int(chat_id), msg['voice'])
                return
            # ignore unsupported message types
        except Exception as e:
            logger.warning('Telegram update handling failed: %s', e)

    async def _handle_text(self, chat_id: int, text: str) -> None:
        text = (text or '').strip()
        if not text:
            return
        # allow remote confirmation by text too
        lower = text.lower()
        if lower in {'/allow', 'allow', '/approve', 'approve'}:
            # resolve oldest pending
            for req_id in list(self._pending_confirm_chat.keys()):
                if self.safety.resolve(req_id, True, resolved_via='telegram'):
                    self._send_message(chat_id, f'Approved: {req_id}')
                    return
        if lower in {'/deny', 'deny', '/cancel', 'cancel'}:
            for req_id in list(self._pending_confirm_chat.keys()):
                if self.safety.resolve(req_id, False, resolved_via='telegram'):
                    self._send_message(chat_id, f'Denied: {req_id}')
                    return
        await self.bus.publish('partial_transcript', {'text': text, 'final': True, 'source': 'telegram', 'chat_id': chat_id})
        resp = await self.agent.handle_text(text)
        reply = resp.text or '(no response)'
        self._send_message(chat_id, reply)
        await self._maybe_send_media(chat_id, resp.tool_calls)

    async def _handle_voice(self, chat_id: int, voice: dict[str, Any]) -> None:
        file_id = voice.get('file_id')
        if not file_id:
            self._send_message(chat_id, 'Voice note received but no file_id was provided.')
            return
        text = await asyncio.to_thread(self._transcribe_voice_file, file_id)
        if not text:
            self._send_message(chat_id, 'I could not transcribe that voice note.')
            return
        self._send_message(chat_id, f'Heard: {text}')
        await self._handle_text(chat_id, text)

    def _transcribe_voice_file(self, file_id: str) -> str:
        try:
            # get file path
            r = requests.get(self._api_url('getFile'), params={'file_id': file_id}, timeout=20)
            data = r.json()
            if not data.get('ok'):
                return ''
            file_path = ((data.get('result') or {}).get('file_path') or '')
            if not file_path:
                return ''
            dl_url = f'https://api.telegram.org/file/bot{self.token}/{file_path}'
            f = requests.get(dl_url, timeout=60)
            if f.status_code != 200:
                return ''
            suffix = Path(file_path).suffix or '.ogg'
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(f.content)
                tmp_path = Path(tmp.name)
            try:
                return self._transcribe_local_audio_file(tmp_path)
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        except Exception as e:
            logger.warning('Telegram voice transcription failed: %s', e)
            return ''

    def _transcribe_local_audio_file(self, path: Path) -> str:
        # Try faster-whisper directly on file path first
        try:
            from faster_whisper import WhisperModel
            model = WhisperModel(getattr(self.settings, 'stt_model', 'small.en'), device='cpu', compute_type='int8')
            segments, _ = model.transcribe(str(path), beam_size=1, language='en', vad_filter=True)
            text = ' '.join(seg.text.strip() for seg in segments).strip()
            if text:
                return text
        except Exception as e:
            logger.warning('Direct whisper transcription failed for %s: %s', path, e)

        # Fallback: decode with miniaudio (supports vorbis; opus may fail depending on build)
        try:
            import numpy as np
            import miniaudio
            decoded = None
            try:
                decoded = miniaudio.vorbis_read_file(str(path))
            except Exception:
                decoded = miniaudio.decode_file(str(path))
            samples = np.asarray(decoded.samples, dtype=np.float32)
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            sr = int(decoded.sample_rate or 16000)
            # resample to 16k if needed (simple linear)
            if sr != 16000 and sr > 0:
                x_old = np.linspace(0, 1, num=len(samples), endpoint=False)
                x_new = np.linspace(0, 1, num=int(len(samples) * 16000 / sr), endpoint=False)
                samples = np.interp(x_new, x_old, samples).astype(np.float32)
                sr = 16000
            from faster_whisper import WhisperModel
            model = WhisperModel(getattr(self.settings, 'stt_model', 'small.en'), device='cpu', compute_type='int8')
            segments, _ = model.transcribe(samples, beam_size=1, language='en', vad_filter=True)
            return ' '.join(seg.text.strip() for seg in segments).strip()
        except Exception as e:
            logger.warning('Fallback voice note decode/transcribe failed: %s', e)
            return ''

    async def _maybe_send_media(self, chat_id: int, tool_calls: list[dict[str, Any]]) -> None:
        for call in tool_calls or []:
            name = (call.get('name') or '')
            result = call.get('result')
            paths = self._extract_media_paths(name, result)
            for p, kind in paths:
                try:
                    pp = Path(p)
                    if not pp.exists() or not pp.is_file():
                        continue
                    # only send files that are reasonably expected (screenshots or workspace files)
                    if kind == 'photo':
                        self._send_photo(chat_id, str(pp), caption=name)
                    else:
                        self._send_document(chat_id, str(pp), caption=name)
                except Exception as e:
                    logger.warning('Telegram media send failed for %s: %s', p, e)

    def _extract_media_paths(self, tool_name: str, result: Any) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if not isinstance(result, dict):
            return out
        # screenshot tools
        if tool_name in {'take_screenshot', 'see_screen'}:
            shot = result.get('screenshot') if tool_name == 'see_screen' else result
            if isinstance(shot, dict) and shot.get('ok') and shot.get('path'):
                out.append((str(shot['path']), 'photo'))
        # generic path fields (workspace files requested)
        for key in ('path', 'file_path', 'output_path'):
            val = result.get(key)
            if isinstance(val, str) and val:
                p = Path(val)
                if p.exists() and p.is_file():
                    suffix = p.suffix.lower()
                    if suffix in {'.png', '.jpg', '.jpeg', '.webp', '.gif'}:
                        out.append((str(p), 'photo'))
                    else:
                        # only send docs for explicit workspace-ish/file tools
                        if tool_name in {'read_file', 'write_note', 'move_file', 'undo_last_delete', 'list_files', 'search_files'}:
                            out.append((str(p), 'document'))
        # de-dup
        seen = set()
        uniq = []
        for item in out:
            if item[0] not in seen:
                seen.add(item[0])
                uniq.append(item)
        return uniq

    async def _on_confirmation_request(self, event: dict[str, Any]) -> None:
        if not self.enabled:
            return
        p = event.get('payload') or {}
        req_id = p.get('id')
        if not req_id:
            return
        chat_id = self._last_chat_id
        if chat_id is None and self.allowed_ids:
            # Fallback for private chats (chat_id == user_id)
            chat_id = next(iter(sorted(self.allowed_ids)))
        if chat_id is None:
            return
        self._pending_confirm_chat[str(req_id)] = chat_id
        preview = p.get('preview', {})
        text = (
            f"⚠️ Confirmation requested ({p.get('tier')})\n"
            f"Action: {p.get('action')}\n"
            f"Reason: {p.get('reason','')}\n"
            f"Preview: {json.dumps(preview, ensure_ascii=False)[:1500]}"
        )
        markup = {
            'inline_keyboard': [[
                {'text': 'Allow', 'callback_data': f'confirm:{req_id}:allow'},
                {'text': 'Deny', 'callback_data': f'confirm:{req_id}:deny'},
            ]]
        }
        await asyncio.to_thread(self._send_message, chat_id, text, markup)

    async def _handle_callback(self, cq: dict[str, Any]) -> None:
        from_user = (cq.get('from') or {})
        user_id = from_user.get('id')
        cq_id = cq.get('id')
        data = (cq.get('data') or '').strip()
        msg = cq.get('message') or {}
        chat_id = ((msg.get('chat') or {}).get('id'))
        if not self._is_allowed(user_id):
            if cq_id:
                self._answer_callback(cq_id, 'Not authorized')
            return
        if not data.startswith('confirm:'):
            if cq_id:
                self._answer_callback(cq_id, 'Unknown action')
            return
        _, req_id, decision = (data.split(':', 2) + ['', '', ''])[:3]
        approved = decision == 'allow'
        ok = self.safety.resolve(req_id, approved, resolved_via='telegram')
        if cq_id:
            self._answer_callback(cq_id, 'Approved' if approved else 'Denied')
        if chat_id is not None:
            self._send_message(int(chat_id), f'Confirmation {req_id}: {"approved" if approved and ok else "denied" if ok else "already resolved / not found"}')
        self._pending_confirm_chat.pop(req_id, None)
