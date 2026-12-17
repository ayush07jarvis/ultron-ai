from __future__ import annotations

import logging
import platform
import subprocess
from datetime import datetime

import psutil

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


def get_current_time() -> dict[str, str]:
    now = datetime.now()
    return {
        'iso': now.isoformat(timespec='seconds'),
        'date': now.strftime('%Y-%m-%d'),
        'time': now.strftime('%H:%M:%S'),
        'day': now.strftime('%A'),
    }


def get_system_stats() -> dict[str, object]:
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage('/')
    return {
        'cpu_percent': cpu,
        'ram_percent': mem.percent,
        'ram_used_gb': round(mem.used / (1024**3), 2),
        'ram_total_gb': round(mem.total / (1024**3), 2),
        'disk_percent': disk.percent,
        'disk_used_gb': round(disk.used / (1024**3), 2),
        'disk_total_gb': round(disk.total / (1024**3), 2),
        'platform': platform.platform(),
    }


def set_volume(level: int) -> dict[str, object]:
    level = max(0, min(100, int(level)))
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        endpoint = cast(interface, POINTER(IAudioEndpointVolume))
        endpoint.SetMasterVolumeLevelScalar(level / 100.0, None)
        return {'ok': True, 'level': level}
    except Exception as e:
        return {'ok': False, 'level': level, 'error': str(e)}


def set_brightness(level: int) -> dict[str, object]:
    level = max(0, min(100, int(level)))
    try:
        # Windows WMI via powershell
        cmd = f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})"
        subprocess.run(['powershell', '-Command', cmd], capture_output=True, text=True, timeout=10)
        return {'ok': True, 'level': level}
    except Exception as e:
        return {'ok': False, 'level': level, 'error': str(e)}


def read_clipboard() -> dict[str, object]:
    try:
        import tkinter as tk
        r = tk.Tk(); r.withdraw()
        try:
            text = r.clipboard_get()
        except Exception:
            text = ''
        r.destroy()
        return {'ok': True, 'text': text}
    except Exception as e:
        return {'ok': False, 'error': str(e), 'text': ''}


def write_clipboard(text: str) -> dict[str, object]:
    try:
        import tkinter as tk
        r = tk.Tk(); r.withdraw()
        r.clipboard_clear(); r.clipboard_append(text); r.update()
        r.destroy()
        return {'ok': True}
    except Exception as e:
        return {'ok': False, 'error': str(e)}


def register_system_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(name='get_current_time', description='Get the current local date and time.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=get_current_time, tier=1))
    registry.register(Tool(name='get_system_stats', description='Get current system stats including CPU, RAM, and disk usage.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=get_system_stats, tier=1))
    registry.register(Tool(name='set_volume', description='Set system master volume (0-100).', parameters={'type':'object','properties':{'level':{'type':'integer','minimum':0,'maximum':100}},'required':['level'],'additionalProperties':False}, handler=set_volume, tier=1))
    registry.register(Tool(name='set_brightness', description='Set screen brightness (0-100).', parameters={'type':'object','properties':{'level':{'type':'integer','minimum':0,'maximum':100}},'required':['level'],'additionalProperties':False}, handler=set_brightness, tier=1))
    registry.register(Tool(name='read_clipboard', description='Read current clipboard text.', parameters={'type':'object','properties':{},'additionalProperties':False}, handler=read_clipboard, tier=1))
    registry.register(Tool(name='write_clipboard', description='Write text to clipboard.', parameters={'type':'object','properties':{'text':{'type':'string'}},'required':['text'],'additionalProperties':False}, handler=write_clipboard, tier=1))
