from __future__ import annotations

from config import load_settings
from core.event_bus import EventBus
from core.safety import SafetyGate
from memory.contacts import ContactStore
from tools.instagram_tools import InstagramClient, register_instagram_tools
from tools.whatsapp_tools import WhatsAppClient, register_whatsapp_tools
from tools.registry import ToolRegistry


class FakeResp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data or {}
        self.content = b'1'
    def json(self):
        return self._data


def test_instagram_profile_and_lists_with_mocked_graph(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('IG_ACCESS_TOKEN', 'token')
    monkeypatch.setenv('IG_USER_ID', '12345')
    monkeypatch.setenv('COMMS_DRY_RUN', 'false')
    s = load_settings()
    ig = InstagramClient(s, bus=EventBus(), contacts=None)

    def fake_get(url, params=None, timeout=15):
        if url.endswith('/12345'):
            return FakeResp(200, {'id': '12345', 'username': 'ultron_bot', 'followers_count': 100, 'media_count': 7})
        if url.endswith('/12345/insights'):
            return FakeResp(200, {'data': [{'name': 'reach', 'values': [{'value': 55}]}, {'name': 'impressions', 'values': [{'value': 77}]}]})
        if url.endswith('/12345/media'):
            return FakeResp(200, {'data': [{'id': 'm1', 'caption': 'hello', 'comments': {'data': [{'id': 'c1', 'text': 'nice', 'username': 'alice'}]}}]})
        if url.endswith('/12345/conversations'):
            return FakeResp(200, {'data': [{'id': 'conv1', 'messages': {'data': [{'id': 'dm1', 'message': 'hi there'}]}}]})
        return FakeResp(404, {'error': 'not found'})

    monkeypatch.setattr('tools.instagram_tools.requests.get', fake_get)

    prof = ig.profile_summary()
    assert prof['ok'] is True
    assert prof['profile']['username'] == 'ultron_bot'
    assert prof['insights']['reach'] == 55
    assert prof['artifact']['kind'] == 'instagram_profile'

    posts = ig.list_recent_posts_and_comments(limit=5)
    assert posts['ok'] is True
    assert posts['items'][0]['comments']['data'][0]['id'] == 'c1'

    msgs = ig.list_messages(limit=5)
    assert msgs['ok'] is True
    assert msgs['conversations'][0]['id'] == 'conv1'


def test_instagram_tiers_and_dry_run_actions(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('IG_ACCESS_TOKEN', 'token')
    monkeypatch.setenv('IG_USER_ID', '12345')
    monkeypatch.setenv('COMMS_DRY_RUN', 'true')
    s = load_settings()
    reg = ToolRegistry()
    ig = register_instagram_tools(reg, s, bus=None, contacts=None)

    # tier checks
    assert reg.get('ig_get_profile_summary').tier == 1
    assert reg.get('ig_list_recent_posts_and_comments').tier == 1
    assert reg.get('ig_list_messages').tier == 1
    assert reg.get('ig_draft_reply').tier == 1
    assert reg.get('ig_reply_comment').tier == 2
    assert reg.get('ig_send_dm').tier == 2
    assert reg.get('ig_publish_post').tier == 3

    # dry-run actions
    r = ig.reply_comment('c1', 'thanks!')
    assert r['ok'] is True and r['dry_run'] is True
    r2 = ig.send_dm('user123', 'hello dm')
    assert r2['ok'] is True and r2['dry_run'] is True
    r3 = ig.publish_post('https://example.com/img.jpg', 'caption')
    assert r3['ok'] is True and r3['dry_run'] is True

    draft = ig.draft_reply('Do you ship to India?', tone='friendly')
    assert draft['ok'] is True
    assert 'question' in draft['draft'].lower() or len(draft['draft']) > 10


def test_whatsapp_webhook_verify_and_send(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('WHATSAPP_ACCESS_TOKEN', 'wa_token')
    monkeypatch.setenv('WHATSAPP_PHONE_NUMBER_ID', '999')
    monkeypatch.setenv('WHATSAPP_VERIFY_TOKEN', 'verify_me')
    monkeypatch.setenv('COMMS_DRY_RUN', 'true')
    s = load_settings()
    wa = WhatsAppClient(s, bus=EventBus(), contacts=None, agent=None)

    ok, challenge = wa.verify_webhook({'hub.mode': 'subscribe', 'hub.verify_token': 'verify_me', 'hub.challenge': 'abc123'})
    assert ok is True and challenge == 'abc123'
    ok2, _ = wa.verify_webhook({'hub.mode': 'subscribe', 'hub.verify_token': 'wrong', 'hub.challenge': 'abc123'})
    assert ok2 is False

    sent = wa.send_message('+15550001111', 'hello')
    assert sent['ok'] is True
    assert sent['dry_run'] is True
    assert sent['preview']['to'] == '15550001111'

    # webhook receive logs; no reply since no owner/agent
    res = wa.handle_webhook({'entry':[{'changes':[{'value':{'messages':[{'from':'15550001111','type':'text','text':{'body':'hi'}}]}}]}]})
    assert res['ok'] is True
    assert res['received'] == 1
