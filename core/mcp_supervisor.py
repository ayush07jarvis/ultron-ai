from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from core.event_bus import EventBus
from core.mcp_client import MCPServerConfig, MCPStdioClient
from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


class MCPServerSupervisor:
    def __init__(self, config: MCPServerConfig, registry: ToolRegistry, bus: EventBus | None = None):
        self.config = config
        self.registry = registry
        self.bus = bus
        self.client = MCPStdioClient(config)
        self.status = 'stopped'  # stopped|starting|healthy|degraded|down
        self.last_error = ''
        self.last_ok_ts = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._backoff = 1.0
        self._next_retry_at = 0.0
        self._registered = False

    def _set_status(self, status: str, error: str = '') -> None:
        changed = False
        with self._lock:
            if status != self.status or error != self.last_error:
                changed = True
            self.status = status
            self.last_error = error
            if status == 'healthy':
                self.last_ok_ts = time.time()
        if changed and self.bus:
            payload = self.get_status()
            try:
                import asyncio
                loop = asyncio.get_running_loop()
                loop.create_task(self.bus.publish('mcp_health_changed', payload))
            except RuntimeError:
                try:
                    asyncio.run(self.bus.publish('mcp_health_changed', payload))
                except Exception:
                    pass

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                'name': self.config.name,
                'status': self.status,
                'last_error': self.last_error,
                'last_ok_ts': self.last_ok_ts,
                'backoff_seconds': self._backoff,
            }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f'mcp-supervisor-{self.config.name}')
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.client.close()
        except Exception:
            pass

    def _connect_and_register(self) -> None:
        self._set_status('starting')
        self.client.start()
        tools = self.client.list_tools()
        if not self._registered:
            for t in tools:
                name = t.get('name')
                if not name:
                    continue
                desc = t.get('description', f'MCP tool {name} from {self.config.name}')
                schema = t.get('inputSchema') or {'type': 'object', 'properties': {}}
                tool_name = f"mcp_{self.config.name}_{name}".replace('-', '_')
                def make_handler(server_name=self.config.name, tool_name_remote=name):
                    def handler(**kwargs):
                        return self.call_tool_safe(tool_name_remote, kwargs)
                    return handler
                # register only if missing; keeps safe on reconnect
                if not self.registry.get(tool_name):
                    self.registry.register(Tool(
                        name=tool_name,
                        description=f"[MCP:{self.config.name}] {desc}",
                        parameters=schema,
                        handler=make_handler(),
                        tier=2,
                        source=f'mcp:{self.config.name}',
                    ))
            self._registered = True
        self._backoff = 1.0
        self._next_retry_at = 0.0
        self._set_status('healthy')

    def call_tool_safe(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            result = self.client.call_tool(name, arguments)
            self._set_status('healthy')
            return result
        except Exception as e:
            self._set_status('degraded', str(e))
            # one immediate reconnect attempt
            try:
                try:
                    self.client.close()
                except Exception:
                    pass
                self.client.start()
                result = self.client.call_tool(name, arguments)
                self._set_status('healthy')
                return result
            except Exception as e2:
                self._set_status('down', str(e2))
                self._schedule_reconnect()
                return {'ok': False, 'error': f'MCP {self.config.name}.{name} unavailable: {e2}', 'mcp_status': self.get_status()}

    def _schedule_reconnect(self) -> None:
        with self._lock:
            delay = min(self._backoff, 30.0)
            self._next_retry_at = time.time() + delay
            self._backoff = min(self._backoff * 2.0, 30.0)

    def _run(self) -> None:
        # initial connect (skip if already healthy)
        if self.status != 'healthy':
            while not self._stop.is_set():
                try:
                    self._connect_and_register()
                    break
                except Exception as e:
                    self._set_status('down', str(e))
                    self._schedule_reconnect()
                    self._sleep_until_retry()
        # health loop
        while not self._stop.is_set():
            try:
                if self.status in {'down', 'degraded'}:
                    if time.time() >= self._next_retry_at:
                        try:
                            self._connect_and_register()
                        except Exception as e:
                            self._set_status('down', str(e))
                            self._schedule_reconnect()
                else:
                    # periodic health check
                    try:
                        self.client.list_tools()
                        self._set_status('healthy')
                    except Exception as e:
                        self._set_status('degraded', str(e))
                        try:
                            self.client.close()
                            self.client.start()
                            self.client.list_tools()
                            self._set_status('healthy')
                        except Exception as e2:
                            self._set_status('down', str(e2))
                            self._schedule_reconnect()
            except Exception as e:
                logger.warning('MCP supervisor loop error (%s): %s', self.config.name, e)
            self._stop.wait(10.0)

    def _sleep_until_retry(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                remaining = self._next_retry_at - time.time()
            if remaining <= 0:
                return
            self._stop.wait(min(0.5, remaining))


class MCPClientManager:
    """Compatibility wrapper + self-healing supervisor manager."""

    def __init__(self, config_path: str = 'mcp_servers.json', bus: EventBus | None = None):
        self.config_path = config_path
        self.bus = bus
        self.supervisors: dict[str, MCPServerSupervisor] = {}
        self.clients: dict[str, Any] = {}
        self.registered_tools: list[str] = []

    def _load_configs(self) -> list[MCPServerConfig]:
        try:
            data = json.loads(open(self.config_path, 'r', encoding='utf-8-sig').read())
        except FileNotFoundError:
            return []
        except Exception as e:
            logger.warning('Failed to read MCP config: %s', e)
            return []
        servers = data.get('servers', []) if isinstance(data, dict) else []
        out = []
        for s in servers:
            try:
                if not s.get('enabled', True):
                    continue
                out.append(MCPServerConfig(name=s['name'], command=s['command'], args=s.get('args', []), env=s.get('env', {}), enabled=s.get('enabled', True)))
            except Exception:
                logger.warning('Skipping invalid MCP server config: %s', s)
        return out

    def _register_composio_http(self, registry: ToolRegistry, user_prefs: Any = None) -> list[str]:
        """Register optional Composio streamable-HTTP MCP tools if enabled in prefs."""
        try:
            if user_prefs is None:
                from core.user_prefs import UserPrefs
                user_prefs = UserPrefs('data/user_prefs.json')
                user_prefs.load()
            data = getattr(user_prefs, 'data', {}) or {}
            if not bool(data.get('composio_enabled', False)):
                return []
            mcp_url = str(data.get('composio_mcp_url') or 'https://connect.composio.dev/mcp').strip()
            if not mcp_url:
                return []

            from core import secrets
            api_key = secrets.get_secret('composio_api_key', env_fallback='COMPOSIO_API_KEY')
            headers: dict[str, str] = {'Content-Type': 'application/json', 'Accept': 'application/json'}
            if api_key:
                headers['Authorization'] = f'Bearer {api_key}'

            import requests
            payload = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list', 'params': {}}
            resp = requests.post(mcp_url, json=payload, headers=headers, timeout=3.0)
            if resp.status_code >= 400:
                logger.warning('Composio MCP unreachable (HTTP %s); skipping.', resp.status_code)
                return []
            body = resp.json() if resp.content else {}
            tools = ((body.get('result') or {}).get('tools') or []) if isinstance(body, dict) else []
            added: list[str] = []
            for t in tools:
                if not isinstance(t, dict) or not t.get('name'):
                    continue
                rname = str(t['name'])
                tname = f"mcp_composio_{rname}".replace('-', '_')
                desc = str(t.get('description') or f'Composio MCP tool {rname}')
                schema = t.get('inputSchema') or {'type': 'object', 'properties': {}}

                def _make_http_caller(remote=rname, url=mcp_url, hdrs=dict(headers)):
                    def _call(**kwargs):
                        r = requests.post(
                            url,
                            json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': remote, 'arguments': kwargs}},
                            headers=hdrs,
                            timeout=12.0,
                        )
                        return r.json() if r.content else {'ok': r.ok, 'status': r.status_code}
                    return _call

                if not registry.get(tname):
                    registry.register(Tool(
                        name=tname,
                        description=f"[MCP:composio] {desc}",
                        parameters=schema,
                        handler=_make_http_caller(),
                        tier=2,
                        source='mcp:composio',
                    ))
                    added.append(tname)
            return added
        except Exception as exc:
            logger.warning('Composio MCP init skipped (non-fatal): %s', exc)
            return []

    def start_and_register(self, registry: ToolRegistry, user_prefs: Any = None) -> list[str]:
        configs = self._load_configs()
        if not configs:
            logger.info('No stdio MCP servers configured.')
        for cfg in configs:
            try:
                sup = MCPServerSupervisor(cfg, registry=registry, bus=self.bus)
                # initial connect attempt (isolated)
                try:
                    sup._connect_and_register()
                except Exception as e:
                    sup._set_status('down', str(e))
                    sup._schedule_reconnect()
                    logger.warning('MCP server %s unavailable at startup (will retry): %s', cfg.name, e)
                sup.start()
                self.supervisors[cfg.name] = sup
                self.clients[cfg.name] = sup.client
            except Exception as e:
                logger.warning('MCP server %s supervisor init failed (isolated): %s', cfg.name, e)
        self._register_composio_http(registry, user_prefs=user_prefs)
        # collect registered tool names from registry
        self.registered_tools = [t.name for t in registry.list_tools() if str(getattr(t, 'source', '')).startswith('mcp:')]
        return self.registered_tools

    def get_status(self) -> dict[str, Any]:
        return {'servers': [s.get_status() for s in self.supervisors.values()]}

    async def start(self):
        return self

    async def stop(self):
        for s in self.supervisors.values():
            try:
                s.stop()
            except Exception:
                pass

    def get_tool_specs(self):
        return self.registered_tools
