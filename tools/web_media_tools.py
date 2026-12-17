from __future__ import annotations

import logging
import webbrowser
from typing import Any

from config import Settings
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


def _ddg_search(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    try:
        from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            return list(ddgs.text(query, max_results=max_results))
    except Exception as e:
        return [{'error': f'DDG search unavailable: {e}'}]


def web_search(query: str, max_results: int = 5, settings: Settings | None = None) -> dict[str, Any]:
    try:
        import requests
    except Exception as e:
        return {'provider': 'none', 'results': [], 'error': f'requests not installed: {e}'}
    # Tavily preferred if configured
    if settings and settings.tavily_api_key:
        try:
            r = requests.post('https://api.tavily.com/search', json={'api_key': settings.tavily_api_key, 'query': query, 'max_results': max_results}, timeout=15)
            r.raise_for_status()
            data = r.json()
            return {'provider': 'tavily', 'results': data.get('results', [])[:max_results]}
        except Exception as e:
            logger.warning('Tavily failed, falling back to DDG: %s', e)
    if settings and settings.brave_api_key:
        try:
            r = requests.get('https://api.search.brave.com/res/v1/web/search', params={'q': query, 'count': max_results}, headers={'X-Subscription-Token': settings.brave_api_key}, timeout=15)
            r.raise_for_status()
            data = r.json()
            items = (data.get('web', {}) or {}).get('results', [])
            return {'provider': 'brave', 'results': items[:max_results]}
        except Exception as e:
            logger.warning('Brave failed, falling back to DDG: %s', e)
    return {'provider': 'duckduckgo', 'results': _ddg_search(query, max_results=max_results)}


def fetch_webpage(url: str, max_chars: int = 6000) -> dict[str, Any]:
    try:
        import requests
        from bs4 import BeautifulSoup
    except Exception as e:
        return {'ok': False, 'error': f'web dependencies missing: {e}', 'url': url}
    r = requests.get(url, timeout=15, headers={'User-Agent': 'ULTRON/1.0'})
    r.raise_for_status()
    soup = BeautifulSoup(r.text, 'html.parser')
    for tag in soup(['script','style','noscript']):
        tag.decompose()
    text = ' '.join(soup.get_text(' ').split())
    return {'url': url, 'title': soup.title.string.strip() if soup.title and soup.title.string else '', 'text': text[:max_chars]}


def play_youtube(query_or_url: str) -> dict[str, Any]:
    q = query_or_url.strip()
    if q.startswith('http://') or q.startswith('https://'):
        url = q
    else:
        try:
            import requests as _rq
            quoted = _rq.utils.quote(q)
        except Exception:
            from urllib.parse import quote
            quoted = quote(q)
        url = 'https://www.youtube.com/results?search_query=' + quoted
    webbrowser.open(url)
    return {'ok': True, 'opened': url}


def spotify_control(action: str, settings: Settings | None = None) -> dict[str, Any]:
    if action not in {'play','pause','next','previous','volume_up','volume_down'}:
        return {'ok': False, 'error': 'Unsupported action'}
    try:
        import ctypes
        VK_MEDIA_PLAY_PAUSE = 0xB3
        VK_MEDIA_NEXT_TRACK = 0xB0
        VK_MEDIA_PREV_TRACK = 0xB1
        VK_VOLUME_UP = 0xAF
        VK_VOLUME_DOWN = 0xAE
        key = {
            'play': VK_MEDIA_PLAY_PAUSE,
            'pause': VK_MEDIA_PLAY_PAUSE,
            'next': VK_MEDIA_NEXT_TRACK,
            'previous': VK_MEDIA_PREV_TRACK,
            'volume_up': VK_VOLUME_UP,
            'volume_down': VK_VOLUME_DOWN,
        }[action]
        user32 = ctypes.windll.user32
        user32.keybd_event(key, 0, 0, 0)
        user32.keybd_event(key, 0, 2, 0)
        return {'ok': True, 'action': action, 'note': 'Sent system media key (works with Spotify if active).'}
    except Exception as e:
        return {'ok': False, 'action': action, 'error': str(e)}


def register_web_media_tools(registry: ToolRegistry, settings: Settings) -> None:
    registry.register(Tool(name='web_search', description='Search the web for information.', parameters={'type':'object','properties':{'query':{'type':'string'},'max_results':{'type':'integer','default':5}},'required':['query'],'additionalProperties':False}, handler=lambda query, max_results=5: web_search(query, max_results, settings), tier=1))
    registry.register(Tool(name='fetch_webpage', description='Fetch and extract text from a webpage URL.', parameters={'type':'object','properties':{'url':{'type':'string'},'max_chars':{'type':'integer','default':6000}},'required':['url'],'additionalProperties':False}, handler=fetch_webpage, tier=1))
    registry.register(Tool(name='play_youtube', description='Open/play a YouTube search or URL.', parameters={'type':'object','properties':{'query_or_url':{'type':'string'}},'required':['query_or_url'],'additionalProperties':False}, handler=play_youtube, tier=1))
    registry.register(Tool(name='spotify_control', description='Control Spotify/media playback (play/pause/next/previous/volume_up/volume_down).', parameters={'type':'object','properties':{'action':{'type':'string','enum':['play','pause','next','previous','volume_up','volume_down']}},'required':['action'],'additionalProperties':False}, handler=lambda action: spotify_control(action, settings), tier=1))
