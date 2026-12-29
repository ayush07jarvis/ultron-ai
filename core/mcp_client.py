from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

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


def __getattr__(name: str):
    """Backwards-compatible lazy re-export of the supervised MCP manager.

    The canonical manager lives in ``core.mcp_supervisor`` (self-healing
    supervisors + Composio HTTP tools). Importing lazily avoids a circular
    import because the supervisor module imports this module's primitives.
    """
    if name == 'MCPClientManager':
        from core.mcp_supervisor import MCPClientManager
        return MCPClientManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
