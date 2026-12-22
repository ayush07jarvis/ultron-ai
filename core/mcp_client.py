from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from tools.registry import Tool, ToolRegistry

logger = logging.getLogger(__name__)


@dataclass
class MCPServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    enabled: bool = True


class MCPStdioClient:
    def __init__(self, config: MCPServerConfig):
        self.config = config
        self.proc: subprocess.Popen | None = None
        self._id = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        cmd = self.config.command
        if os.name == 'nt' and cmd.lower() in {'npx', 'npm'}:
            cmd = cmd + '.cmd'
        self.proc = subprocess.Popen(
            [cmd, *self.config.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            env={**dict(__import__('os').environ), **self.config.env},
        )
        self._initialize()

    def _next_id(self) -> int:
        self._id += 1
        return self._id

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(msg) + '\n')
        self.proc.stdin.flush()

    def _recv(self, expected_id: int, timeout: float = 10.0) -> dict[str, Any]:
        assert self.proc and self.proc.stdout
        start = time.time()
        while time.time() - start < timeout:
            line = self.proc.stdout.readline()
            if not line:
                time.sleep(0.05)
                continue
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get('id') == expected_id:
                return msg
        raise TimeoutError(f'MCP response timeout for id {expected_id}')

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                self.start()
            req_id = self._next_id()
            self._send({'jsonrpc': '2.0', 'id': req_id, 'method': method, 'params': params or {}})
            resp = self._recv(req_id)
            if 'error' in resp:
                raise RuntimeError(resp['error'])
            return resp.get('result', {})

    def _initialize(self) -> None:
        _ = self.request('initialize', {
            'protocolVersion': '2024-11-05',
            'capabilities': {},
            'clientInfo': {'name': 'ultron', 'version': '0.1.0'},
        })
        # send initialized notification
        with self._lock:
            if self.proc and self.proc.stdin:
                self._send({'jsonrpc': '2.0', 'method': 'notifications/initialized', 'params': {}})

    def list_tools(self) -> list[dict[str, Any]]:
        result = self.request('tools/list', {})
        tools = result.get('tools', [])
        return tools if isinstance(tools, list) else []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        result = self.request('tools/call', {'name': name, 'arguments': arguments})
        return result

    def close(self) -> None:
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass


class MCPClientManager:
    def __init__(self, config_path: str = 'mcp_servers.json'):
        self.config_path = config_path
        self.clients: dict[str, MCPStdioClient] = {}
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

    def start_and_register(self, registry: ToolRegistry) -> list[str]:
        configs = self._load_configs()
        if not configs:
            logger.info('No MCP servers configured.')
            return []
        for cfg in configs:
            try:
                client = MCPStdioClient(cfg)
                client.start()
                self.clients[cfg.name] = client
                tools = client.list_tools()
                for t in tools:
                    name = t.get('name')
                    if not name:
                        continue
                    desc = t.get('description', f'MCP tool {name} from {cfg.name}')
                    schema = t.get('inputSchema') or {'type': 'object', 'properties': {}}
                    tool_name = f"mcp_{cfg.name}_{name}".replace('-', '_')
                    def make_handler(c=client, n=name, server=cfg.name):
                        def handler(**kwargs):
                            try:
                                return c.call_tool(n, kwargs)
                            except Exception as e:
                                # one reconnect attempt
                                try:
                                    c.close(); c.start()
                                    return c.call_tool(n, kwargs)
                                except Exception as e2:
                                    return {'ok': False, 'error': f'MCP {server}.{n} failed: {e2}'}
                        return handler
                    registry.register(Tool(name=tool_name, description=f"[MCP:{cfg.name}] {desc}", parameters=schema, handler=make_handler(), tier=2, source=f'mcp:{cfg.name}'))
                    self.registered_tools.append(tool_name)
                logger.info('MCP server %s registered %d tools', cfg.name, len(tools))
            except Exception as e:
                logger.warning('MCP server %s unavailable (isolated): %s', cfg.name, e)
        return self.registered_tools

    async def start(self):
        # Compatibility with earlier stub
        return self

    async def stop(self):
        for c in self.clients.values():
            try:
                c.close()
            except Exception:
                pass

    def get_tool_specs(self):
        return self.registered_tools
