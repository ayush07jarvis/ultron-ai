from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

from config import Settings
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


def _active_window_info() -> dict[str, Any]:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        length = user32.GetWindowTextLengthW(hwnd)
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ''
        try:
            import psutil
            proc_name = psutil.Process(pid.value).name()
        except Exception:
            pass
        return {'title': title, 'pid': pid.value, 'process': proc_name}
    except Exception as e:
        return {'title': '', 'pid': None, 'process': '', 'error': str(e)}


def take_screenshot(path: str = 'data/last_screenshot.jpg', max_width: int = 1280) -> dict[str, Any]:
    try:
        import mss
        from PIL import Image
    except Exception as e:
        return {'ok': False, 'error': f'screenshot dependencies missing: {e}'}
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        shot = sct.grab(monitor)
        img = Image.frombytes('RGB', shot.size, shot.rgb)
    if img.width > max_width:
        h = int(img.height * (max_width / img.width))
        img = img.resize((max_width, h), Image.LANCZOS)
    img.save(out, format='JPEG', quality=82, optimize=True)
    info = _active_window_info()
    return {'ok': True, 'path': str(out), 'width': img.width, 'height': img.height, 'window': info}


def see_screen(prompt: str = 'Describe what is on screen and any important details.', settings: Settings | None = None, privacy=None) -> dict[str, Any]:
    if privacy is not None and getattr(privacy, 'is_private', None) and privacy.is_private():
        return {'ok': False, 'blocked_by_privacy': True, 'description': 'Screen capture blocked: Privacy Mode is ON.'}
    shot = take_screenshot()
    result: dict[str, Any] = {'screenshot': shot, 'description': None}
    if not shot.get('ok'):
        result['description'] = f"Screenshot failed: {shot.get('error')}"
        return result
    if not settings or not settings.llm_api_key:
        result['description'] = 'Screenshot captured, but LLM vision is not configured (set LLM_API_KEY).'
        return result
    try:
        from openai import OpenAI
        kwargs = {'api_key': settings.llm_api_key}
        if settings.llm_base_url:
            kwargs['base_url'] = settings.llm_base_url
        client = OpenAI(**kwargs)
        img_bytes = Path(shot['path']).read_bytes()
        b64 = base64.b64encode(img_bytes).decode('utf-8')
        resp = client.chat.completions.create(
            model=settings.llm_model,
            messages=[{
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': prompt},
                    {'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{b64}'}},
                ],
            }],
            temperature=0.2,
        )
        result['description'] = (resp.choices[0].message.content or '').strip()
        return result
    except Exception as e:
        result['description'] = f'Vision query failed: {e}'
        return result


def register_vision_tools(registry: ToolRegistry, settings: Settings, privacy=None) -> None:
    def _take_screenshot(path: str = 'data/last_screenshot.jpg', max_width: int = 1280) -> dict[str, Any]:
        if privacy is not None and getattr(privacy, 'is_private', None) and privacy.is_private():
            return {'ok': False, 'blocked_by_privacy': True, 'error': 'Screenshot blocked: Privacy Mode is ON.'}
        return take_screenshot(path=path, max_width=max_width)
    registry.register(Tool(name='take_screenshot', description='Take a screenshot of the active monitor and save it.', parameters={'type':'object','properties':{'path':{'type':'string','default':'data/last_screenshot.jpg'},'max_width':{'type':'integer','default':1280}},'additionalProperties':False}, handler=_take_screenshot, tier=1))
    registry.register(Tool(name='see_screen', description='Take a screenshot and ask the vision model to describe what is on screen.', parameters={'type':'object','properties':{'prompt':{'type':'string','default':'Describe what is on screen and any important details.'}},'additionalProperties':False}, handler=lambda prompt='Describe what is on screen and any important details.': see_screen(prompt, settings, privacy=privacy), tier=1))
