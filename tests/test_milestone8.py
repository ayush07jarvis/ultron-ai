from __future__ import annotations

import asyncio
import json

import pytest

from core.agent import AgentResponse
from core.event_bus import EventBus
from core.safety import SafetyGate, RiskTier
from core.telegram_bridge import TelegramBridge


class FakeSettings:
    ultron_telegram_token = 'token123'
    ultron_allowed_telegram_ids = '111,222'
    stt_model = 'small.en'


class FakeAgent:
    def __init__(self):
        self.calls = []

    async def handle_text(self, text):
        self.calls.append(text)
        return AgentResponse(text=f'echo:{text}', tool_calls=[], fast_lane=True)


def _make_bridge(monkeypatch, agent=None):
    bus = EventBus()
    safety = SafetyGate(bus)
    agent = agent or FakeAgent()
    bridge = TelegramBridge(FakeSettings(), agent, bus, safety)

    sent = []
    answered = []

    def fake_post(url, json=None, data=None, files=None, timeout=None):
        class R:
            def json(self_inner):
                if url.endswith('/sendMessage'):
                    sent.append({'json': json, 'data': data})
                elif url.endswith('/answerCallbackQuery'):
                    answered.append({'json': json})
                return {'ok': True, 'result': {}}
        return R()

    def fake_get(url, params=None, timeout=None):
        class R:
            status_code = 200
            content = b'OggSfake'
            def json(self_inner):
                if url.endswith('/getFile'):
                    return {'ok': True, 'result': {'file_path': 'voice/file_1.ogg'}}
                if url.endswith('/getUpdates'):
                    return {'ok': True, 'result': []}
                return {'ok': True, 'result': {}}
        return R()

    monkeypatch.setattr('core.telegram_bridge.requests.post', fake_post)
    monkeypatch.setattr('core.telegram_bridge.requests.get', fake_get)
    return bridge, bus, safety, agent, sent, answered


def test_whitelist_blocks_unauthorized_user(monkeypatch):
    bridge, bus, safety, agent, sent, answered = _make_bridge(monkeypatch)
    update = {
        'update_id': 1,
        'message': {'from': {'id': 999}, 'chat': {'id': 999}, 'text': 'hello'},
    }
    asyncio.run(bridge._handle_update(update))
    assert agent.calls == []
    assert sent == []


def test_text_routes_to_agent_for_allowed_user(monkeypatch):
    bridge, bus, safety, agent, sent, answered = _make_bridge(monkeypatch)
    update = {
        'update_id': 2,
        'message': {'from': {'id': 111}, 'chat': {'id': 5001}, 'text': 'system stats'},
    }
    asyncio.run(bridge._handle_update(update))
    assert agent.calls == ['system stats']
    assert len(sent) == 1
    assert sent[0]['json']['chat_id'] == 5001
    assert 'echo:system stats' in sent[0]['json']['text']


def test_voice_note_routes_through_stt_pipeline(monkeypatch):
    bridge, bus, safety, agent, sent, answered = _make_bridge(monkeypatch)

    def fake_transcribe(file_id):
        return 'open notepad'
    monkeypatch.setattr(bridge, '_transcribe_voice_file', fake_transcribe)

    update = {
        'update_id': 3,
        'message': {'from': {'id': 222}, 'chat': {'id': 5002}, 'voice': {'file_id': 'abc123'}},
    }
    asyncio.run(bridge._handle_update(update))

    # first message is "Heard: ...", second is agent response
    assert agent.calls == ['open notepad']
    assert any('Heard: open notepad' in m['json']['text'] for m in sent)
    assert any('echo:open notepad' in m['json']['text'] for m in sent)


def test_inline_allow_deny_resolves_confirmation(monkeypatch):
    bridge, bus, safety, agent, sent, answered = _make_bridge(monkeypatch)

    async def scenario():
        # simulate a known chat
        bridge._last_chat_id = 777
        req_task = asyncio.create_task(
            safety.request_confirmation('delete_file', RiskTier.TIER_2, {'path': 'workspace/x.txt'}, 'confirm')
        )
        # let confirmation_request handler run
        await asyncio.sleep(0.05)
        # find callback data from sent message
        confirm_msgs = [m for m in sent if m['json'] and 'reply_markup' in m['json']]
        assert confirm_msgs, f'no confirmation message sent: {sent}'
        markup = json.loads(confirm_msgs[-1]['json']['reply_markup'])
        callback_data = markup['inline_keyboard'][0][0]['callback_data']
        assert callback_data.startswith('confirm:')
        # simulate Allow press
        cb_update = {
            'update_id': 4,
            'callback_query': {
                'id': 'cq1',
                'from': {'id': 111},
                'data': callback_data,
                'message': {'chat': {'id': 777}},
            }
        }
        await bridge._handle_update(cb_update)
        result = await asyncio.wait_for(req_task, timeout=1.0)
        return result

    result = asyncio.run(scenario())
    assert result is True
    # callback was answered (allow) and confirmation message was sent
    assert any('approved' in (m['json'].get('text','').lower()) for m in sent if m.get('json'))


def test_inline_deny_resolves_confirmation(monkeypatch):
    bridge, bus, safety, agent, sent, answered = _make_bridge(monkeypatch)

    async def scenario():
        bridge._last_chat_id = 777
        req_task = asyncio.create_task(
            safety.request_confirmation('delete_file', RiskTier.TIER_2, {'path': 'workspace/x.txt'}, 'confirm')
        )
        await asyncio.sleep(0.05)
        confirm_msgs = [m for m in sent if m['json'] and 'reply_markup' in m['json']]
        markup = json.loads(confirm_msgs[-1]['json']['reply_markup'])
        deny_data = markup['inline_keyboard'][0][1]['callback_data']
        cb_update = {
            'update_id': 5,
            'callback_query': {
                'id': 'cq2',
                'from': {'id': 111},
                'data': deny_data,
                'message': {'chat': {'id': 777}},
            }
        }
        await bridge._handle_update(cb_update)
        return await asyncio.wait_for(req_task, timeout=1.0)

    result = asyncio.run(scenario())
    assert result is False
