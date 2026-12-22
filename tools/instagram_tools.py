from __future__ import annotations

import logging
from typing import Any

import requests

from config import Settings
from core.event_bus import EventBus
from memory.contacts import ContactStore
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class InstagramClient:
    def __init__(self, settings: Settings, bus: EventBus | None = None, contacts: ContactStore | None = None):
        self.settings = settings
        self.bus = bus
        self.contacts = contacts

    def configured(self) -> bool:
        return bool(getattr(self.settings, 'ig_access_token', '') and getattr(self.settings, 'ig_user_id', ''))

    def _base(self) -> str:
        ver = getattr(self.settings, 'ig_graph_version', 'v21.0') or 'v21.0'
        return f"https://graph.facebook.com/{ver}"

    def _publish_artifact(self, payload: dict[str, Any]) -> None:
        if not self.bus:
            return
        try:
            import asyncio
            loop = asyncio.get_running_loop()
            loop.create_task(self.bus.publish('artifact', payload))
        except RuntimeError:
            try:
                import asyncio
                asyncio.run(self.bus.publish('artifact', payload))
            except Exception:
                pass

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured():
            return {'ok': False, 'error': 'Instagram Graph API not configured (set IG_ACCESS_TOKEN and IG_USER_ID)'}
        params = dict(params or {})
        params['access_token'] = self.settings.ig_access_token
        url = path if path.startswith('http') else f"{self._base()}/{path.lstrip('/')}"
        try:
            r = requests.get(url, params=params, timeout=15)
            data = r.json() if r.content else {}
            if r.status_code >= 300:
                return {'ok': False, 'error': f'Graph API error {r.status_code}', 'detail': data}
            return {'ok': True, 'data': data}
        except Exception as e:
            return {'ok': False, 'error': str(e)[:200]}

    def _post(self, path: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured():
            return {'ok': False, 'error': 'Instagram Graph API not configured (set IG_ACCESS_TOKEN and IG_USER_ID)'}
        payload = dict(data or {})
        payload['access_token'] = self.settings.ig_access_token
        url = path if path.startswith('http') else f"{self._base()}/{path.lstrip('/')}"
        try:
            r = requests.post(url, data=payload, timeout=20)
            body = r.json() if r.content else {}
            if r.status_code >= 300:
                return {'ok': False, 'error': f'Graph API error {r.status_code}', 'detail': body}
            return {'ok': True, 'data': body}
        except Exception as e:
            return {'ok': False, 'error': str(e)[:200]}

    def profile_summary(self) -> dict[str, Any]:
        res = self._get(f"{self.settings.ig_user_id}", {'fields': 'id,username,name,account_type,media_count,followers_count,follows_count'})
        if not res.get('ok'):
            return res
        profile = res['data']
        # best-effort insights
        insights = {}
        ires = self._get(f"{self.settings.ig_user_id}/insights", {'metric': 'reach,impressions', 'period': 'day'})
        if ires.get('ok'):
            for item in (ires.get('data', {}).get('data') or []):
                name = item.get('name')
                vals = item.get('values') or []
                if name and vals:
                    insights[name] = vals[-1].get('value')
        card = {'kind': 'instagram_profile', 'title': 'Instagram Profile', 'profile': profile, 'insights': insights}
        self._publish_artifact(card)
        return {'ok': True, 'profile': profile, 'insights': insights, 'artifact': card}

    def list_recent_posts_and_comments(self, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit or 10), 25))
        res = self._get(f"{self.settings.ig_user_id}/media", {'fields': 'id,caption,timestamp,permalink,comments_count,like_count,comments.limit(10){id,text,username,timestamp}', 'limit': limit})
        if not res.get('ok'):
            return res
        items = res.get('data', {}).get('data') or []
        return {'ok': True, 'count': len(items), 'items': items}

    def list_messages(self, limit: int = 10) -> dict[str, Any]:
        limit = max(1, min(int(limit or 10), 25))
        # Instagram messaging via Graph API conversations endpoint (requires permissions)
        res = self._get(f"{self.settings.ig_user_id}/conversations", {'platform': 'instagram', 'fields': 'id,updated_time,participants,messages.limit(10){id,created_time,from,to,message}', 'limit': limit})
        if not res.get('ok'):
            return res
        items = res.get('data', {}).get('data') or []
        return {'ok': True, 'count': len(items), 'conversations': items}

    def draft_reply(self, context: str, tone: str = 'friendly') -> dict[str, Any]:
        context = (context or '').strip()
        tone = (tone or 'friendly').strip().lower()
        if not context:
            return {'ok': False, 'error': 'context is required'}
        # Local draft generation (no external LLM call required)
        openers = {
            'friendly': "Thanks so much for reaching out! ",
            'professional': "Thank you for your message. ",
            'concise': "",
            'apologetic': "Thanks for letting us know, and sorry about that. ",
        }
        opener = openers.get(tone, openers['friendly'])
        draft = opener + "I appreciate your message and will get back to you with details shortly."
        if '?' in context:
            draft = opener + "Great question — I'll check and get back to you with the right details shortly."
        return {'ok': True, 'tone': tone, 'draft': draft, 'context_preview': context[:200]}

    def reply_comment(self, comment_id: str, text: str) -> dict[str, Any]:
        if not (comment_id or '').strip():
            return {'ok': False, 'error': 'comment_id is required'}
        if not (text or '').strip():
            return {'ok': False, 'error': 'text is required'}
        if getattr(self.settings, 'comms_dry_run', False):
            return {'ok': True, 'dry_run': True, 'action': 'reply_comment', 'comment_id': comment_id, 'text': text}
        return self._post(f"{comment_id}/replies", {'message': text})

    def send_dm(self, recipient_or_thread_id: str, text: str) -> dict[str, Any]:
        if not (recipient_or_thread_id or '').strip():
            return {'ok': False, 'error': 'recipient_or_thread_id is required'}
        if not (text or '').strip():
            return {'ok': False, 'error': 'text is required'}
        target = recipient_or_thread_id.strip()
        # resolve handle/name via contacts
        if self.contacts and not target.isdigit():
            r = self.contacts.resolve_recipient(target, channel='instagram')
            if r and r.get('address'):
                target = str(r['address'])
        if getattr(self.settings, 'comms_dry_run', False):
            return {'ok': True, 'dry_run': True, 'action': 'send_dm', 'recipient_or_thread_id': target, 'text': text}
        # Graph API messaging send (generic payload; requires messaging permissions)
        payload = {'recipient': {'id': target}, 'message': {'text': text}, 'messaging_type': 'RESPONSE'}
        return self._post(f"{self.settings.ig_user_id}/messages", payload)

    def publish_post(self, image_url_or_path: str, caption: str = '') -> dict[str, Any]:
        if not (image_url_or_path or '').strip():
            return {'ok': False, 'error': 'image_url_or_path is required'}
        source = image_url_or_path.strip()
        if getattr(self.settings, 'comms_dry_run', False):
            return {'ok': True, 'dry_run': True, 'action': 'publish_post', 'image_url_or_path': source, 'caption': caption}
        # Official Graph API container publish flow requires a public image URL.
        if source.lower().startswith('http://') or source.lower().startswith('https://'):
            create = self._post(f"{self.settings.ig_user_id}/media", {'image_url': source, 'caption': caption})
            if not create.get('ok'):
                return create
            creation_id = ((create.get('data') or {}).get('id'))
            if not creation_id:
                return {'ok': False, 'error': 'Missing creation_id from media container response', 'detail': create}
            publish = self._post(f"{self.settings.ig_user_id}/media_publish", {'creation_id': creation_id})
            return publish
        return {'ok': False, 'error': 'Local image path publishing requires upload hosting; provide a public image URL for official Graph API publishing.'}


def register_instagram_tools(registry: ToolRegistry, settings: Settings, bus: EventBus | None = None, contacts: ContactStore | None = None) -> InstagramClient:
    ig = InstagramClient(settings, bus=bus, contacts=contacts)
    registry.register(Tool(name='ig_get_profile_summary', description='Get Instagram profile summary/insights (official Graph API, Tier 1).', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=ig.profile_summary, tier=1))
    registry.register(Tool(name='ig_list_recent_posts_and_comments', description='List recent Instagram posts and comments (Tier 1).', parameters={'type':'object','properties':{'limit':{'type':'integer','default':10}},'additionalProperties':False}, handler=ig.list_recent_posts_and_comments, tier=1))
    registry.register(Tool(name='ig_list_messages', description='List recent Instagram DM conversations/messages (Tier 1).', parameters={'type':'object','properties':{'limit':{'type':'integer','default':10}},'additionalProperties':False}, handler=ig.list_messages, tier=1))
    registry.register(Tool(name='ig_draft_reply', description='Draft an Instagram reply without sending (Tier 1).', parameters={'type':'object','properties':{'context':{'type':'string'},'tone':{'type':'string','default':'friendly'}},'required':['context'],'additionalProperties':False}, handler=ig.draft_reply, tier=1))
    registry.register(Tool(name='ig_reply_comment', description='Reply to an Instagram comment (Tier 2 confirmation required).', parameters={'type':'object','properties':{'comment_id':{'type':'string'},'text':{'type':'string'}},'required':['comment_id','text'],'additionalProperties':False}, handler=ig.reply_comment, tier=2))
    registry.register(Tool(name='ig_send_dm', description='Send an Instagram DM (Tier 2 confirmation required).', parameters={'type':'object','properties':{'recipient_or_thread_id':{'type':'string'},'text':{'type':'string'}},'required':['recipient_or_thread_id','text'],'additionalProperties':False}, handler=ig.send_dm, tier=2))
    registry.register(Tool(name='ig_publish_post', description='Publish an Instagram post via official Graph API (Tier 3 confirmation required). Requires public image URL.', parameters={'type':'object','properties':{'image_url_or_path':{'type':'string'},'caption':{'type':'string','default':''}},'required':['image_url_or_path'],'additionalProperties':False}, handler=ig.publish_post, tier=3))
    return ig
