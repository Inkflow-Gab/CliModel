"""The agent loop: stream the model, execute tool calls, repeat until done."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import AsyncIterator

from . import tools
from .client import Client
from .mcp_client import MCPManager

SYSTEM_PROMPT = """You are CliAI, a helpful assistant in a terminal.

Tools available:
- execute_python: run Python code locally and see the output. Use it for computations, data processing, scripting, and verifying results instead of guessing.
- execute_bash: run shell commands locally.
- Any mcp__* tools come from connected MCP servers — use them when relevant.

Rules:
- Keep answers short and plain. No fluff.
- When you need a result, call a tool rather than inventing one.
- Show code in fenced blocks when helpful."""


@dataclass
class AgentEvent:
    kind: str  # "text" | "reasoning" | "tool_start" | "tool_result" | "error"
    text: str = ""
    name: str = ""
    arguments: str = ""


class Agent:
    def __init__(self, client: Client, model: str, mcp: MCPManager | None = None, max_rounds: int = 12):
        self.client = client
        self.model = model
        self.mcp = mcp
        self.max_rounds = max_rounds
        self.messages: list = [{"role": "system", "content": SYSTEM_PROMPT}]
        self._tools = [tools.python_schema(), tools.bash_schema()]
        if mcp:
            self._tools += mcp.openai_tools()

    def tool_names(self) -> list[str]:
        return [t["function"]["name"] for t in self._tools]

    def refresh_mcp_tools(self, mcp: MCPManager) -> None:
        """Rebuild the tool list after MCP servers change."""
        self._tools = [tools.python_schema(), tools.bash_schema()] + mcp.openai_tools()

    async def run(self, user_text: str) -> AsyncIterator[AgentEvent]:
        self.messages.append({"role": "user", "content": user_text})
        for _ in range(self.max_rounds):
            full_text = ""
            tool_calls: list = []
            try:
                async for ev in self.client.stream_chat(self.model, self.messages, self._tools):
                    if ev.kind == "text":
                        full_text += ev.text
                        yield AgentEvent(kind="text", text=ev.text)
                    elif ev.kind == "reasoning":
                        yield AgentEvent(kind="reasoning", text=ev.text)
                    elif ev.kind == "tool_calls":
                        tool_calls = ev.tool_calls
            except Exception as e:  # noqa: BLE001
                yield AgentEvent(kind="error", text=str(e))
                return

            self.messages.append(
                {
                    "role": "assistant",
                    "content": full_text or None,
                    "tool_calls": [
                        {
                            "id": tc["id"] or f"call_{i}",
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": tc["arguments"] or "{}"},
                        }
                        for i, tc in enumerate(tool_calls)
                    ] or None,
                }
            )
            if not tool_calls:
                return

            for tc in tool_calls:
                yield AgentEvent(kind="tool_start", name=tc["name"], arguments=tc["arguments"])
                result = await self._execute(tc["name"], tc["arguments"])
                yield AgentEvent(kind="tool_result", name=tc["name"], text=result)
                self.messages.append(
                    {"role": "tool", "tool_call_id": tc["id"] or "call_0", "content": result}
                )
        yield AgentEvent(kind="error", text="stopped: too many tool rounds")

    async def _execute(self, name: str, arguments: str) -> str:
        try:
            args = json.loads(arguments) if arguments else {}
        except ValueError:
            return f"error: invalid tool arguments: {arguments[:200]}"
        if name == "execute_python":
            return await asyncio.to_thread(
                tools.run_python, str(args.get("code", "")), int(args.get("timeout", 30))
            )
        if name == "execute_bash":
            return await asyncio.to_thread(
                tools.run_bash, str(args.get("command", "")), int(args.get("timeout", 30))
            )
        if self.mcp and name in self.mcp._tool_map:
            return await self.mcp.call(name, args)
        return f"error: unknown tool '{name}'"
