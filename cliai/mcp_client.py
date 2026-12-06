"""MCP (Model Context Protocol) client manager.

Connects to MCP servers over stdio, SSE, or streamable HTTP, lists their
tools, and exposes them to the model as OpenAI-style function calls.
"""

from __future__ import annotations

import asyncio
import re
from contextlib import AsyncExitStack

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.sse import sse_client
    from mcp.client.stdio import stdio_client

    try:  # mcp >= 2.0
        from mcp.client.streamable_http import streamable_http_client
    except ImportError:  # mcp 1.x
        from mcp.client.streamable_http import streamablehttp_client as streamable_http_client

    _MCP_AVAILABLE = True
except ImportError:  # pragma: no cover
    _MCP_AVAILABLE = False


def _sanitize(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", name)


class MCPManager:
    def __init__(self, servers: dict):
        self.servers = servers or {}
        self._stack = AsyncExitStack()
        self._sessions: dict[str, ClientSession] = {}
        self._tool_map: dict[str, tuple[str, str]] = {}  # openai name -> (server, tool)
        self._openai_tools: list = []
        self.errors: dict[str, str] = {}

    @property
    def connected(self) -> list[str]:
        return list(self._sessions)

    async def connect(self) -> None:
        if not self.servers:
            return
        if not _MCP_AVAILABLE:
            self.errors["mcp"] = "the 'mcp' package is not installed — run: pip install mcp"
            return
        for name, cfg in self.servers.items():
            try:
                await self._connect_one(name, cfg or {})
            except Exception as e:  # noqa: BLE001
                self.errors[name] = str(e)

    async def _connect_one(self, name: str, cfg: dict) -> None:
        headers = cfg.get("headers") or None
        if cfg.get("command"):
            env = None
            if cfg.get("env"):
                try:
                    from mcp.client.stdio import get_default_environment

                    env = {**get_default_environment(), **cfg["env"]}
                except ImportError:
                    env = {**dict(__import__("os").environ), **cfg["env"]}
            params = StdioServerParameters(
                command=cfg["command"], args=list(cfg.get("args") or []), env=env
            )
            read, write = await self._stack.enter_async_context(stdio_client(params))
        elif cfg.get("url") and cfg.get("transport") == "sse":
            read, write = await self._stack.enter_async_context(
                sse_client(cfg["url"], headers=headers)
            )
        elif cfg.get("url"):
            res = await self._stack.enter_async_context(
                streamable_http_client(cfg["url"], headers=headers)
            )
            read, write = res[0], res[1]
        else:
            raise ValueError("server needs either 'command' (stdio) or 'url' (http/sse)")

        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._sessions[name] = session

        listed = await session.list_tools()
        for tool in listed.tools:
            openai_name = _sanitize(f"mcp__{name}__{tool.name}")[:64]
            self._tool_map[openai_name] = (name, tool.name)
            schema = getattr(tool, "inputSchema", None) or {"type": "object", "properties": {}}
            self._openai_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": openai_name,
                        "description": f"[{name}] {tool.description or tool.name}",
                        "parameters": schema,
                    },
                }
            )

    async def add_server(self, name: str, cfg: dict) -> bool:
        """Connect one more server at runtime. Returns True on success."""
        self.servers[name] = cfg
        if not _MCP_AVAILABLE:
            self.errors[name] = "the 'mcp' package is not installed — run: pip install mcp"
            return False
        try:
            await self._connect_one(name, cfg)
            return True
        except Exception as e:  # noqa: BLE001
            self.errors[name] = str(e)
            return False

    def openai_tools(self) -> list:
        return list(self._openai_tools)

    async def call(self, openai_name: str, arguments: dict) -> str:
        target = self._tool_map.get(openai_name)
        if not target:
            return f"error: unknown MCP tool '{openai_name}'"
        server, tool = target
        session = self._sessions.get(server)
        if session is None:
            return f"error: MCP server '{server}' is not connected"
        try:
            result = await asyncio.wait_for(
                session.call_tool(tool, arguments or {}), timeout=120
            )
        except Exception as e:  # noqa: BLE001
            return f"error: MCP tool call failed: {e}"
        parts = []
        for item in getattr(result, "content", []) or []:
            text = getattr(item, "text", None)
            parts.append(text if text is not None else str(item))
        out = "\n".join(parts) or "(no output)"
        if getattr(result, "isError", False):
            out = f"error: {out}"
        return out[:8000]

    async def close(self) -> None:
        await self._stack.aclose()
