from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import psutil

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)

APP_MAP = {
    'vscode': ['code'],
    'vs code': ['code'],
    'code': ['code'],
    'chrome': [r'C:\Program Files\Google\Chrome\Application\chrome.exe', r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe', 'chrome'],
    'terminal': ['wt'],
    'windows terminal': ['wt'],
    'powershell': ['powershell'],
    'notepad': ['notepad'],
    'discord': [os.path.expandvars(r'%LOCALAPPDATA%\Discord\Update.exe'), '--processStart', 'Discord.exe'],
    'spotify': [os.path.expandvars(r'%APPDATA%\Spotify\Spotify.exe')],
    'explorer': ['explorer'],
}


def _launch(cmd: list[str]) -> bool:
    try:
        subprocess.Popen(cmd, shell=False)
        return True
    except Exception:
        return False


def open_application(name: str) -> dict:
    from tools.windows_launcher import open_app
    res = open_app(name)
    if res.get('opened'):
        return {'ok': True, 'opened': True, 'app': res.get('matched_name', name), 'method': res.get('method')}
    # Legacy APP_MAP fallback only if explicitly matched to an existing executable
    key = name.strip().lower()
    candidates = APP_MAP.get(key)
    if candidates:
        if key == 'discord' and os.path.exists(candidates[0]):
            return {'ok': _launch(candidates), 'app': name, 'method': 'legacy_map'}
        for c in candidates:
            if isinstance(c, str) and (os.path.sep in c or c.endswith('.exe')) and os.path.exists(c):
                return {'ok': _launch([c]), 'app': name, 'method': 'legacy_map'}
    return res


def open_folder(path: str) -> dict:
    from tools.windows_launcher import open_file_or_folder
    res = open_file_or_folder(path)
    if res.get('opened'):
        return {'ok': True, 'opened': True, 'path': res.get('matched_name', path)}
    return {'ok': False, 'opened': False, 'error': res.get('error', f'Path not found: {path}')}


def launch_steam_game(game_name_or_id: str) -> dict:
    # if numeric id use steam://rungameid/<id>, else try steam://run/<name> (best effort)
    target = str(game_name_or_id).strip()
    if target.isdigit():
        uri = f'steam://rungameid/{target}'
    else:
        uri = f'steam://rungameid/{target}' if target else 'steam://open/games'
    try:
        subprocess.Popen(['cmd', '/c', 'start', '', uri], shell=False)
        return {'ok': True, 'target': target, 'uri': uri}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


def list_running_apps() -> list[dict]:
    apps = []
    for p in psutil.process_iter(['pid', 'name', 'username']):
        try:
            apps.append(p.info)
        except Exception:
            pass
    # unique by name, sorted
    seen = {}
    for a in apps:
        name = (a.get('name') or '').lower()
        if name and name not in seen:
            seen[name] = a
    return sorted(seen.values(), key=lambda x: (x.get('name') or '').lower())[:100]


def close_process(name: str) -> dict:
    killed = []
    for p in psutil.process_iter(['pid', 'name']):
        try:
            if (p.info.get('name') or '').lower() == name.lower() or (p.info.get('name') or '').lower() == f"{name.lower()}.exe":
                p.terminate()
                killed.append(p.info['pid'])
        except Exception:
            pass
    return {'ok': bool(killed), 'name': name, 'killed_pids': killed}


def focus_window(title_contains: str) -> dict:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        needle = title_contains.lower()
        result = {'ok': False, 'matched': None}

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            buff = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buff, length + 1)
            title = buff.value
            if needle in title.lower():
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
                result['ok'] = True
                result['matched'] = title
                return False
            return True
        user32.EnumWindows(enum_cb, 0)
        return result
    except Exception as e:
        return {'ok': False, 'error': str(e)}


def minimize_window(title_contains: str) -> dict:
    try:
        import ctypes
        user32 = ctypes.windll.user32
        needle = title_contains.lower()
        result = {'ok': False, 'matched': None}

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def enum_cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            buff = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buff, length + 1)
            title = buff.value
            if needle in title.lower():
                user32.ShowWindow(hwnd, 6)
                result['ok'] = True
                result['matched'] = title
                return False
            return True
        user32.EnumWindows(enum_cb, 0)
        return result
    except Exception as e:
        return {'ok': False, 'error': str(e)}


def register_app_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(name='open_application', description='Open/launch an application by name.', parameters={'type':'object','properties':{'name':{'type':'string'}},'required':['name'],'additionalProperties':False}, handler=open_application, tier=1))
    registry.register(Tool(name='open_folder', description='Open a folder in file explorer.', parameters={'type':'object','properties':{'path':{'type':'string'}},'required':['path'],'additionalProperties':False}, handler=open_folder, tier=1))
    registry.register(Tool(name='launch_steam_game', description='Launch a Steam game by id or URI target.', parameters={'type':'object','properties':{'game_name_or_id':{'type':'string'}},'required':['game_name_or_id'],'additionalProperties':False}, handler=launch_steam_game, tier=1))
    registry.register(Tool(name='list_running_apps', description='List running applications/processes.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=list_running_apps, tier=1))
    registry.register(Tool(name='close_process', description='Close/terminate a running process by name.', parameters={'type':'object','properties':{'name':{'type':'string'}},'required':['name'],'additionalProperties':False}, handler=close_process, tier=2))
    registry.register(Tool(name='focus_window', description='Focus a window by title substring.', parameters={'type':'object','properties':{'title_contains':{'type':'string'}},'required':['title_contains'],'additionalProperties':False}, handler=focus_window, tier=1))
    registry.register(Tool(name='minimize_window', description='Minimize a window by title substring.', parameters={'type':'object','properties':{'title_contains':{'type':'string'}},'required':['title_contains'],'additionalProperties':False}, handler=minimize_window, tier=1))
