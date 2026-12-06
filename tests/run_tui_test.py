"""TUI test: drive the Textual app with a pilot against the mock API.

Run: python tests/run_tui_test.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
from http.server import HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_smoke import Handler, PORT  # noqa: E402


async def main() -> int:
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    home = tempfile.mkdtemp(prefix="cliai-tui-test-")
    os.environ["CLIAI_HOME"] = home
    Path(home, "config.json").write_text(json.dumps({
        "base_url": f"http://127.0.0.1:{PORT}/v1",
        "api_key": "test-key",
        "model": "mock-1",
        "mcp_servers": {},
    }))

    from cliai.agent import Agent
    from cliai.client import Client
    from cliai.config import Config
    from cliai.mcp_client import MCPManager
    from cliai.session import Session
    from textual.widgets import Input

    from cliai.tui import ChatInput, CliAIApp, ReasoningBlock, ToolBlock

    cfg = Config.load()
    agent = Agent(Client(cfg.base_url, cfg.api_key), cfg.model, None)
    session = Session.new(cfg.model)
    session.messages = agent.messages
    app = CliAIApp(cfg, agent, session, MCPManager({}))

    async with app.run_test() as pilot:
        await pilot.pause(0.5)
        ta = app.query_one("#input", ChatInput)

        # 1. send a message -> model calls execute_python -> answer contains 4
        ta.insert("what is 2+2?")
        await pilot.press("enter")
        await pilot.pause(3)
        texts = [str(m.get("content") or "") for m in agent.messages]
        assert any("4" in t for t in texts), f"no tool result in messages: {texts}"
        assert len(app.query("#messages Static")) > 0, "no message blocks rendered"
        print("✓ TUI: message sent, tool ran, answer rendered")

        # reasoning streamed into a thinking block
        blocks = app.query(ReasoningBlock)
        assert blocks and "let me compute" in blocks[0]._text, "reasoning not shown"
        print("✓ TUI: reasoning shown in thinking block")

        # tool block finished (not still spinning) and shows the code
        tools = app.query(ToolBlock)
        assert tools and not tools[0]._running, "tool block still running"
        assert "print(2+2)" in tools[0]._detail, "tool code not shown"
        print("✓ TUI: tool block shows code and result")

        # 2. model picker menu: /model -> down -> enter picks mock-2
        ta.insert("/model")
        await pilot.press("enter")
        await pilot.pause(1.5)
        await pilot.press("down", "enter")
        await pilot.pause(0.5)
        assert agent.model == "mock-2", f"model not switched: {agent.model}"
        print("✓ TUI: /model picker menu switched model")

        # 3. MCP add wizard: name -> url -> transport -> auth -> header -> token
        ta.insert("/mcp add")
        await pilot.press("enter")
        await pilot.pause(0.5)
        inp = app.screen.query_one("#mcp-input", Input)
        inp.value = "testserver"
        await pilot.press("enter")
        await pilot.pause(0.3)
        inp.value = f"http://127.0.0.1:{PORT}/v1"
        await pilot.press("enter")
        await pilot.pause(0.3)
        await pilot.press("enter")  # transport: streamable HTTP (default)
        await pilot.pause(0.3)
        await pilot.press("down", "enter")  # auth: yes
        await pilot.pause(0.3)
        await pilot.press("enter")  # header: Authorization (default)
        await pilot.pause(0.3)
        inp.value = "abc123"
        await pilot.press("enter")
        await pilot.pause(2)  # connect attempt (fails vs mock) but saved
        saved = json.loads((Path(home) / "mcp.json").read_text())
        srv = saved["mcpServers"]["testserver"]
        assert srv["url"] == f"http://127.0.0.1:{PORT}/v1", srv
        assert srv["headers"] == {"Authorization": "Bearer abc123"}, srv
        assert "testserver" in app.mcp.servers
        print("✓ TUI: /mcp add wizard saved URL + Bearer header")

        # 4. slash command
        ta.insert("/help")
        await pilot.press("enter")
        await pilot.pause(0.5)
        print("✓ TUI: /help handled")

        # 5. session saved
        assert session.path().exists(), "session file not saved"
        print("✓ TUI: session saved")

        await pilot.press("ctrl+q")

    server.shutdown()
    print("\n✓ all TUI tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
